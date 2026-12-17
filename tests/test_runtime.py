"""Exercise the real control path and the pinned Scheduler without an NPU."""
import ast
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
sys.path.insert(0, str(RUNTIME))

from sim.stack.admission_service import AdmissionState
from sim.stack.scheduler_admission import ReadGate, patch_schedule
from sim.stack.storage_hint import hint_from_request
from tfs_runtime.config import validate
from tfs_runtime.ingress_control import IngressControl, ProtocolError
from tfs_runtime.scheduler_compat import prepare_schedule_patch


class Queue(list):
    def peek_request(self):
        return self[0]

    def pop_request(self):
        return self.pop(0)

    remove_request = list.remove


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, DYN_TFS_WORKER_INDEX="0",
                                     SIM_STACK_ROUTING_SCORE_READY="unused"))
        cfg = validate(json.loads((RUNTIME / "configs/tfs12.example.json").read_text()))
        self.state = AdmissionState(cfg)
        self.api = IngressControl(self.state, "test-clock")
        self.run = "run_" + uuid.uuid4().hex

    def register(self, prompt, blocks, *, force_light=True, policy="tfs"):
        uid = str(uuid.uuid4())
        self.api.begin(dict(request_id=uid, epoch=self.api.epoch, attempt_id=str(uuid.uuid4()),
                            arrival_mono=time.monotonic(), model="minimax", clock_id="test-clock",
                            run_id=self.run, policy=policy, force_light=force_light))
        profile = self.api.profile(dict(request_id=uid, epoch=self.api.epoch, snapshot=dict(
            version=1, request_id=uid, prompt_tokens=prompt, block_size=128, disk_blocks=blocks)))
        hint = hint_from_request(profile)
        return NS(request_id=uid, sampling_params=NS(extra_args={"storage_hint": hint}),
                  num_prompt_tokens=prompt, num_tokens=prompt, num_computed_tokens=0,
                  num_output_tokens=0, num_preemptions=0, has_encoder_inputs=False,
                  status="WAITING", prefill_stats=None, kv_transfer_params={},
                  arrival_time=time.monotonic())

    def test_force_light_keeps_hit_profile_and_lifecycle(self):
        req = self.register(61696, 480)
        gate = ReadGate(Mock())
        hint = gate.hint(req)
        self.assertEqual(hint["estimated_remote_read_bytes"], 61440 * 65536)
        self.assertEqual(hint["run_id"], self.run)
        self.assertFalse(hint["is_heavy_read"])
        self.assertTrue(gate.allow(req))
        gate.client.control.assert_not_called()
        for seq, kind, evidence in [(1, "first_token", "nonempty_text"),
                                    (2, "request_finished", "finish_reason")]:
            self.api.event(dict(request_id=req.request_id, epoch=self.api.epoch,
                                sequence=seq, occurred_mono=time.monotonic(),
                                kind=kind, evidence=evidence))
        self.assertTrue(self.api.registrations[req.request_id].terminal)
        self.assertEqual(self.state.controller.held, 0)

    def test_reject_other_control_policy(self):
        with self.assertRaises(ProtocolError):
            self.register(128, 0, policy="unsupported")

    def test_native_control_rollback(self):
        req = self.register(16512, 128, force_light=False)
        self.state.routing_score = None
        client = Mock()
        client.control.side_effect = lambda op, rid, **payload: self.state.control(
            dict(op=op, worker_id=0, request_id=rid, **payload))
        gate = ReadGate(client)
        self.assertTrue(gate.allow(req))
        self.assertEqual(self.state.controller.held, 1)
        gate.rollback(req)
        self.assertEqual(self.state.controller.held, 0)
        self.assertTrue(gate.allow(req))
        self.assertEqual(self.state.controller.held, 1)

    def test_native_schedule_uses_real_lookup_and_allocation_for_both_modes(self):
        path = Path(os.environ.get("VLLM_ROOT", "/vllm-workspace/vllm"))
        path /= "vllm/v1/core/sched/scheduler.py"
        if not path.is_file():
            self.skipTest("Set VLLM_ROOT to the pinned vLLM source checkout")
        # Compile only the method. Avoid importing the model and NPU libraries.
        module = ast.parse(path.read_text(encoding="utf-8"))
        cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "Scheduler")
        method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "schedule")
        ns = dict(time=time, SchedulerOutput=NS, record_function_or_nullcontext=nullcontext,
                  PauseState=NS(PAUSED_ALL=1, UNPAUSED=0), create_request_queue=lambda p: Queue(),
                  RequestStatus=NS(WAITING="WAITING", RUNNING="RUNNING"),
                  NewRequestData=NS(from_request=lambda req, blocks: req.request_id))
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), ns)
        scheduler = type("Scheduler", (), {"schedule": ns["schedule"]})
        if os.name == "nt":
            self.enterContext(patch.dict(sys.modules, fcntl=NS()))
        schedule = prepare_schedule_patch(scheduler, patch_schedule).method

        for paired in (False, True):
            with self.subTest(paired=paired):
                light = self.register(8192, 0)
                heavy = self.register(16512, 128)
                if paired:
                    for req in (light, heavy):
                        req.kv_transfer_params.update(prefill_pairing=True,
                                                      prefill_pairing_version="v2.5.0")
                self.check_step(schedule, light, heavy, paired)

    def check_step(self, schedule, light, heavy, paired):
        gate = ReadGate(Mock(), tier_kv_bytes_per_token=65536)
        cache, connector = Mock(), Mock()
        cache.get_computed_blocks.return_value = ([], 0)
        # Real lookup returns fewer tokens than the hint. The latter must
        # never override allocation or the execution-time bandwidth metadata.
        connector.get_num_new_matched_tokens.side_effect = (
            lambda req, local: (16256 if req is heavy else 0, False))
        meta = NS(request_meta={"read": NS(storage_hit_block_ids=[[1]])})
        queue = Queue([light, heavy])
        step = NS(_read_gate=gate, running=[], waiting=queue, skipped_waiting=Queue(),
                  _pause_state=0, policy="fcfs", max_num_scheduled_tokens=49152,
                  max_num_running_reqs=8, max_num_encoder_input_tokens=0,
                  kv_cache_manager=cache, connector=connector, ec_connector=None,
                  encoder_cache_manager=Mock(), connector_prefix_cache_stats=None,
                  is_encoder_decoder=False, use_v2_model_runner=False, log_stats=False,
                  lora_config=None, need_mamba_block_aligned_split=False,
                  scheduler_reserve_full_isl=False, needs_kv_cache_zeroing=False,
                  kv_cache_config=NS(kv_cache_groups=[None]), prev_step_scheduled_req_ids=set(),
                  finished_req_ids=set(), _select_waiting_queue_for_scheduling=lambda: queue,
                  _is_blocked_waiting_status=lambda status: False,
                  _build_kv_connector_meta=lambda *args: meta, _update_after_schedule=Mock(),
                  _make_cached_request_data=Mock(), scheduler_config=NS(
                      long_prefill_token_threshold=0, enable_chunked_prefill=True, max_num_seqs=8))
        with patch("sim.stack.pairing_bandwidth.cached", return_value=6.25e9):
            output = schedule(step)
        expected = [heavy, light] if paired else [light, heavy]
        self.assertEqual(step.running, expected)
        for op in (connector.get_num_new_matched_tokens, cache.allocate_slots,
                   connector.update_state_after_alloc):
            self.assertEqual([c.args[0] for c in op.call_args_list], expected)
        self.assertEqual(output.num_scheduled_tokens, {light.request_id: 8192, heavy.request_id: 256})
        self.assertEqual(hasattr(meta, "pairing_start"), paired)
        if paired:
            self.assertEqual(meta.pairing_tag, (self.run, 0, 1))
            self.assertEqual(meta.pairing_start[0], meta.pairing_tag)
        gate.client.control.assert_not_called()
