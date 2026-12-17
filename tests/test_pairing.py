"""V2.5.0 batch selection and TP feedback without a model or an OD server."""
from contextlib import nullcontext
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
if os.name == "nt" and "fcntl" not in sys.modules:
    # Windows has no flock. Only the in-memory ledger is used below.
    sys.modules["fcntl"] = NS()
    try:
        from sim.stack import pairing_bandwidth as feedback
    finally:
        del sys.modules["fcntl"]
else:
    from sim.stack import pairing_bandwidth as feedback
from sim.stack.prefill_pairing import new_batch, pair_run

RUN = "run_" + "a" * 32


class Queue(list):
    def peek_request(self):
        return self[0]


def request(order, cached, new):
    hint = dict(run_id=RUN, estimated_remote_read_bytes=cached * 65536)
    return NS(request_id=str(order), arrival_time=order, num_prompt_tokens=cached + new,
              num_output_tokens=0, num_computed_tokens=0, num_preemptions=0,
              has_encoder_inputs=False, status="WAITING",
              kv_transfer_params=dict(prefill_pairing=True, prefill_pairing_version="v2.5.0"),
              sampling_params=NS(extra_args=dict(storage_hint=hint)))


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.memory = bytearray(4 * feedback.SLOT.size)
        self.enterContext(patch.object(feedback, "locked", lambda run: nullcontext(self.memory)))
        self.enterContext(patch.dict(os.environ, DYN_TFS_WORKER_INDEX="0"))
        gate = NS(round=1, log=Mock(), metadata=lambda r: r.sampling_params.extra_args["storage_hint"])
        self.scheduler = NS(_read_gate=gate, running=[], max_num_running_reqs=8,
                            scheduler_config=NS(max_num_seqs=8, enable_chunked_prefill=True),
                            max_num_scheduled_tokens=49152, _is_blocked_waiting_status=lambda s: False)

    def test_fcfs_and_unknown_version(self):
        r = request(0, 0, 128)
        r.kv_transfer_params = {}
        self.assertIsNone(pair_run(r))
        r.kv_transfer_params = dict(prefill_pairing=True, prefill_pairing_version="unsupported")
        with self.assertRaises(ValueError):
            new_batch(self.scheduler, [], {}, r)

    def test_heavy_light_heavy(self):
        light, first, second, next_light = (request(0, 0, 8192), request(1, 16384, 128),
                                           request(2, 16384, 128), request(3, 0, 2048))
        q = Queue([light, first, second, next_light])
        batch = new_batch(self.scheduler, [], {}, q[0])
        budget = 49152
        for expected, hit, new in [(first, 16384, 128), (light, 0, 8192), (second, 16384, 128)]:
            self.assertIs(batch.choose(q, budget), expected)
            q.remove(expected)
            batch.admitted(q, expected, hit, new, hit)
            budget -= new
        self.assertEqual(batch.decision_counts["fcfs_light_admitted"], 1)
        self.assertEqual(batch.read_bytes, 2 * 16384 * 65536)

    def test_short_batch_does_not_mix_in_a_heavy_read(self):
        q = Queue([request(0, 16384, 128)] + [request(i, 0, 512) for i in range(1, 4)])
        batch = new_batch(self.scheduler, [], {}, q[0])
        for i in range(1, 4):
            chosen = batch.choose(q, 4096)
            self.assertEqual(chosen.request_id, str(i))
            q.remove(chosen)
            batch.admitted(q, chosen, 0, 512, 0)
        self.assertIsNone(batch.choose(q, 4096))
        self.assertEqual(batch.decision_counts["short_admitted"], 3)

    def test_confirmed_hits_and_both_tp_ranks(self):
        r = request(0, 16384, 128)
        batch = new_batch(self.scheduler, [], {}, r)
        batch.choose(Queue([r]), 49152)
        batch.admitted([], r, 8192, 8320, 8192)
        meta = NS(request_meta={"0": NS(storage_hit_block_ids=[[1]])})
        batch.publish(NS(kv_connector_metadata=meta, num_scheduled_tokens={"0": 8320}))
        self.assertEqual(meta.pairing_tag, (RUN, 0, 1))
        self.assertEqual(meta.pairing_start[1], 8192 * 65536 / batch.compute_s)
        self.assertEqual(feedback.available(self.memory, 1), 25e9)
        feedback.begin(*meta.pairing_start)
        active = feedback.available(self.memory, 1)
        self.assertLess(active, 25e9)
        feedback.finish_rank(meta.pairing_tag, 0, True)
        feedback.begin(*meta.pairing_start)  # A second rank must not clear the mask.
        self.assertEqual(feedback.available(self.memory, 1), active)
        feedback.finish_rank(meta.pairing_tag, 1, True)
        self.assertEqual(feedback.available(self.memory, 1), 25e9)
