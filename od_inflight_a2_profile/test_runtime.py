"""Exercise the packaged modules and real queues without importing a device driver."""
import contextlib
import importlib
import io
import json
import logging
import os
from pathlib import Path
import pickle
import sys
import tempfile
from time import perf_counter_ns
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from test_event_bridge import kv_events, load, prefix

OD = "vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage"
BASE = b"class OdKvStorageConnectorWorker: pass\n"


class TestPackage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pkg = Path(__file__).resolve().parent

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = root = Path(directory.name)
        self.od = od = root / OD.replace(".", "/")
        od.mkdir(parents=True)
        (od / "worker.py").write_bytes(BASE)
        self.factory = od.parent.parent / "factory.py"
        self.factory.write_bytes(b"# existing A2\n")
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, "path", [str(root), *sys.path]))
        self.enterContext(patch.object(os, "environ", dict(os.environ, OD_INFLIGHT_ADAPT="1")))
        self.installer = load("installer", self.pkg / "install.py")
        self.install("check")
        self.assertEqual((od / "worker.py").read_bytes(), BASE)
        self.assertFalse((od / "_a2_customer").exists())
        self.install("apply")

    def install(self, action):
        with contextlib.redirect_stdout(io.StringIO()):
            self.installer.install(self.od, action)

    def test_switch_and_rollback(self):
        self.install("apply")
        self.assertEqual(len(self.installer.registrations(self.factory.read_bytes())), 2)
        os.environ["OD_INFLIGHT_ADAPT"] = "0"
        worker = importlib.import_module(OD + ".worker")
        self.assertEqual(worker.OdKvStorageConnectorWorker.__module__, OD + ".worker")
        self.install("rollback")
        self.assertEqual((self.od / "worker.py").read_bytes(), BASE)
        self.assertEqual(self.factory.read_bytes(), b"# existing A2\n")
        self.assertFalse((self.od / "__init__.py").exists())
        # Existing matching factory entries require no change.
        reference = (self.pkg / "reference/factory.py").read_bytes()
        self.factory.write_bytes(reference)
        self.install("apply")
        self.assertEqual(self.factory.read_bytes(), reference)

    def test_replay_evidence_for_this_run(self):
        verify = load("check_replay", self.pkg / "verify.py").verify
        log = self.root / "dynamo-logs"
        log.mkdir()
        replay = self.root / "replay"
        replay.mkdir()
        summary = dict(status="complete", run_id="run_123", trace_id="trace_abc",
                       groups={"ALL": {"succeeded": 4}}, original_planned_count=4)
        (replay / "summary.json").write_text(json.dumps(summary))
        row = dict(event="prefill_pairing_step", pairing_version="v2.5.0",
                   run_id=summary["run_id"], demand_Bps=1e9, read_bytes=10**8)
        for w in range(4):
            (self.root / f"tfs_read_{w}.log").write_text(json.dumps(row))
            (log / f"worker{w}.log").write_text("".join(
                f"[OD_INFLIGHT] GET_OK run=run_123 worker={w} rank={r}\n" for r in (0, 1)
            ))
        with contextlib.redirect_stdout(io.StringIO()):
            verify(self.root, "v2.5.0", self.root)
            (log / "worker2.log").write_text(
                "[OD_INFLIGHT] GET_OK run=run_123 worker=2 rank=0\n"
                "[OD_INFLIGHT] GET_OK run=run_122 worker=2 rank=1\n")
            with self.assertRaisesRegex(SystemExit, "w2 missing"):
                verify(self.root, "v2.5.0", self.root)
            verify(self.root, "v2.5.0", self.root, "original")
            with self.assertRaisesRegex(SystemExit, "unexpected version"):
                verify(self.root, "unsupported", self.root)
            summary["groups"]["ALL"]["succeeded"] = 3
            (replay / "summary.json").write_text(json.dumps(summary))
            with self.assertRaisesRegex(SystemExit, "Incomplete replay"):
                verify(self.root, "fcfs", self.root)

    def bindings(self):
        device = NS(stream=lambda _: contextlib.nullcontext(), current_stream=lambda: NS(npu_stream=12))
        self.feedback = Mock()
        self.acl = Mock()
        self.acl.rt.create_event.return_value = (1, 0)
        self.acl.rt.record_event.return_value = 0
        self.acl.rt.stream_wait_event.return_value = 0
        self.acl.rt.destroy_event.return_value = 0
        logger = logging.getLogger("od_test")
        self.enterContext(patch.object(logger, "disabled", True))
        sys.modules.update({
            "vllm.config.vllm": NS(VllmConfig=object),
            "vllm.distributed.kv_events": kv_events,
            "vllm.distributed.parallel_state": Mock(), "vllm.distributed.utils": Mock(),
            "vllm.utils.network_utils": Mock(), "vllm.logger": NS(init_logger=lambda _: logger),
            "acl": self.acl, "zmq": Mock(), "numpy": Mock(), "xxhash": Mock(),
            "torch": NS(Tensor=object, cuda=NS(is_available=lambda: False), npu=NS(is_available=lambda: True),
                        get_device_module=lambda: device),
            OD + ".mooncake_plugin": Mock(),
            "vllm.distributed.kv_transfer.kv_connector.v1.base": NS(
                KVConnectorMetadata=object, KVConnectorBase_V1=object, KVConnectorRole=Mock()),
            "vllm.utils.math_utils": NS(round_down=lambda n, b: n//b*b),
            "vllm.v1.core.sched.output": Mock(), "vllm.v1.outputs": Mock(), "vllm.v1.request": Mock(),
            "rdma": NS(BlockKey=object),
            "sim.stack.pairing_bandwidth": self.feedback,
        })

    def test_scheduler_parity_and_explicit_replay(self):
        self.bindings()
        adapter = importlib.import_module(OD + ".scheduler").OdKvStorageConnectorScheduler
        customer = importlib.import_module(OD + "._a2_customer.upstream.scheduler").OdKvStorageConnectorScheduler
        common = importlib.import_module(OD + ".common")

        def run(cls, params):
            s = cls.__new__(cls)
            s._requests_meta = {}
            s._block_size = 2
            s._kv_role = "kv_producer"
            s._npu_interface = Mock()
            s._npu_interface.is_kv_exist.return_value = (0, 1)
            s._request_hasher = lambda pair: pair[1][0] + 10
            seq = list(range(8))
            r = NS(kv_transfer_params=params, request_id="r", prompt_token_ids=seq,
                   all_token_ids=seq, num_tokens=len(seq))
            match = s.get_num_new_matched_tokens(r, 0)
            if params.get("do_remote_prefill"):
                return match, None
            meta = s._generate_dispatch_meta(s._requests_meta["r"], 6, [101, 102, 103, 104])
            batch = common.OdKvStorageConnectorMetadata(request_meta={"r": meta})
            batch.pairing_start = (("run_abc", 1, 3), 1e9)
            copy = pickle.loads(pickle.dumps(batch))
            self.assertEqual(copy.pairing_start, batch.pairing_start)
            return match, copy.request_meta["r"]

        for params in ({}, {"enable_phase2_dump": True}, {"reindex_od_hits": True},
                       {"do_remote_decode": True, "enable_phase2_dump": False},
                       {"do_remote_prefill": True, "enable_phase2_dump": False}):
            with self.subTest(params=params):
                # Dataclass equality compares all customer fields, including PUTs and last chunk.
                self.assertEqual(run(adapter, params), run(customer, params))
        original = run(customer, {"enable_phase2_dump": False})[1]
        replay = run(adapter, {"enable_phase2_dump": False})[1]
        self.assertEqual(replay.storage_hit_block_ids, original.storage_hit_block_ids)
        self.assertEqual(replay.persistent_block_ids, ([], []))
        self.assertEqual(len(original.persistent_block_ids[0]), 3)
        prepare = run(adapter, {"reindex_od_hits": True})[1]
        self.assertEqual(prepare.read_event_tokens, [[0, 1]])
        self.assertEqual(prepare.dump_token_ids_list, [[2, 3], [4, 5], [6, 7]])
        self.assertEqual(prepare.dump_start_idx, 1)

    def test_pd_listener_and_worker_notification_match(self):
        self.bindings()
        scheduler = importlib.import_module(OD + ".scheduler").OdKvStorageConnectorScheduler
        worker = importlib.import_module(OD + ".worker").OdKvStorageConnectorWorker
        impl = importlib.import_module(OD + "._a2_customer.upstream.worker")
        s = scheduler.__new__(scheduler)
        s._scheduler_host, s._scheduler_port = "127.0.0.1", 22000
        s.build_pd_disagg_connector_meta = Mock(return_value={})
        s._generate_dispatch_meta = lambda request, *_: NS(is_last_chunk=request.last)
        w = worker.__new__(worker)
        w._kv_role, w._total_num_hidden_layers = "kv_producer", 16
        w._scheduler_host, w._scheduler_port = s._scheduler_host, s._scheduler_port
        w._tp_rank, w._dp_rank = 0, 0
        for pd, last in ((False, True), (True, False), (True, True)):
            with self.subTest(pd=pd, last=last):
                s._requests_meta = {"normal": NS(is_pd_prefill=False, last=True),
                                    "other": NS(is_pd_prefill=pd, last=last)}
                s._layer_update_listener_queue = Mock()
                ids = list(s._requests_meta)
                step = NS(scheduled_new_reqs=[NS(req_id=r, block_ids=([1],)) for r in ids],
                          scheduled_cached_reqs=[], num_scheduled_tokens=dict.fromkeys(ids, 1),
                          finished_req_ids=[])
                meta = pickle.loads(pickle.dumps(s.build_connector_meta(step)))
                self.assertEqual(meta.a2_pd_listener, pd and last)
                self.assertEqual(s._layer_update_listener_queue.enqueue.called, pd and last)
                w._shared_memory, w._req_complete_layer_num, w._od_events = [-1], {}, Mock()
                socket = Mock()
                with patch.object(impl, "zmq_ctx", side_effect=lambda *_: contextlib.nullcontext(socket)):
                    for layer in range(16):
                        w._send_save_complete_layer_to_scheduler(ids, layer, meta)
                self.assertEqual(w._shared_memory[0], 15)
                self.assertEqual(w._od_events.finish_save_layer.call_count, 16)
                if pd and last:
                    socket.send_multipart.assert_called_once_with([b"", b"done"])
                    self.assertEqual(w._req_complete_layer_num["other"], 15)
                else:
                    socket.send_multipart.assert_not_called()

    def test_connector_dispatch_and_customer_callbacks(self):
        self.bindings()
        with patch("faulthandler.register", create=True), patch("signal.SIGUSR1", 10, create=True):
            cls = importlib.import_module(OD + ".od_kv_storage_connector").OdKvStorageConnector
        original = importlib.import_module(OD + "._a2_customer.upstream.od_kv_storage_connector")
        self.assertIs(cls.__base__, original.OdKvStorageConnector)
        self.assertIs(original.OdKvStorageConnectorWorker, importlib.import_module(OD + ".worker").OdKvStorageConnectorWorker)
        self.assertIs(original.OdKvStorageConnectorScheduler, importlib.import_module(OD + ".scheduler").OdKvStorageConnectorScheduler)
        for method in ("start_load_kv", "wait_for_layer_load", "request_finished", "get_finished",
                       "save_kv_layer", "update_state_after_alloc", "build_connector_meta"):
            self.assertIs(getattr(cls, method), getattr(original.OdKvStorageConnector, method))
        worker = original.OdKvStorageConnectorWorker
        obj = worker.__new__(worker)
        obj._kv_role = "kv_consumer"
        with patch.object(worker.__base__, "start_load_kv", return_value=42) as call:
            self.assertEqual(obj.start_load_kv("ctx", "PD"), 42)
            call.assert_called_once_with("ctx", "PD")

    def test_customer_mode_no_a2_hooks(self):
        os.environ["OD_INFLIGHT_ADAPT"] = "customer"
        self.bindings()
        with patch("faulthandler.register", create=True), patch("signal.SIGUSR1", 10, create=True):
            mod = importlib.import_module(OD + ".od_kv_storage_connector")
        self.assertFalse(any(sys.modules.get(OD + "." + n) for n in ("od_event_bridge", "od_tp_event_guard")))
        self.assertEqual(mod.OdKvStorageConnectorWorker.__bases__, (object,))
        self.assertEqual(mod.OdKvStorageConnectorScheduler.__bases__, (object,))
        self.assertTrue(Path(mod.__file__).is_relative_to(self.od / "_a2_customer/upstream"))
        self.assertFalse(self.feedback.mock_calls)

    def worker(self, rank=0):
        self.bindings()
        worker_type = importlib.import_module(OD + ".worker").OdKvStorageConnectorWorker
        impl = importlib.import_module(OD + "._a2_customer.upstream.worker")
        self.assertIs(worker_type.__base__, impl.OdKvStorageConnectorWorker)
        w = worker_type.__new__(worker_type)
        w._tp_rank, w._tp_size = rank, 2
        with patch.object(impl.OdKvStorageConnectorWorker, "__init__", return_value=None):
            worker_type.__init__(w, NS(cache_config=NS(block_size=2)), "test")
        w._kv_role, w._device_type, w._use_mla = "kv_producer", "npu", False
        w._start_layer, w._kv_cache_layer_num = 0, 16
        w._physical_key_block_size = w._physical_val_block_size = 32
        w._block_one_layer_len, w._storage_block_one_layer_len = 64, 128
        w._prefix_io_stream = NS(npu_stream=11)
        w._prefix_io_stream_id, w._load_wait_stream_id = 11, 12
        w._io_seq = 0
        w._load_batch = w._save_batch = None
        w._xds_budget = impl._XdsDescriptorBudget(8)
        w._init_xds_layout()
        w._load_failure_block_ids = set()
        self.failures = self.enterContext(patch.object(impl.OdKvStorageConnectorWorker, "_handle_store_failure"))
        self.send = self.enterContext(patch.object(impl.OdKvStorageConnectorWorker, "_send_save_complete_layer_to_scheduler"))
        w._storage_interface = store = Mock()
        store._str_to_int_id.side_effect = lambda name: name
        store.batch_get_block_key.side_effect = list
        store.xds_get.return_value = store.xds_put.return_value = 0
        store.xds_wait.side_effect = lambda rid, n, stream: (0, [0] * n)
        w._async_layer_load_task_queue = impl.TaskQueue()
        w._save_queue = impl.TaskQueue()
        for q in (w._save_queue, w._async_layer_load_task_queue):
            q._worker_thread.daemon = True
            q.start_worker()
            self.addCleanup(q.stop)
        return w

    def run_layers(self, w, meta):
        w.start_load_kv(None, meta)
        for layer in range(16):
            w.wait_for_layer_load(str(layer))
            w.save_kv_layer(str(layer), None, None, meta)
        w.wait_for_save()
        self.assertEqual(w._xds_budget._available, 8)
        return w.get_kv_connector_kv_cache_events().get_all_events()[0][3]

    def test_prepare_replay_zero_and_feedback(self):
        w = self.worker()
        store = w._storage_interface
        r = prefix()
        meta = NS(request_meta={"r": r}, pairing_tag=None, pairing_start=None)
        records = self.run_layers(w, meta)
        self.assertEqual([row[2] for row in records], [1, 2, 3])
        self.assertEqual(store.xds_put.call_count, 16)
        self.assertFalse(self.feedback.begin.called)
        r.persistent_block_ids, r.read_event_start = ([], []), -1
        tag = ("run_" + "0" * 32, 0, 7)
        meta.pairing_tag, meta.pairing_start = tag, (tag, 10e9)
        self.assertFalse(self.run_layers(w, meta))
        self.assertEqual(store.xds_put.call_count, 16)
        self.feedback.begin.assert_called_once_with(tag, 10e9)
        self.feedback.finish_rank.assert_called_once_with(tag, 0, True)
        self.feedback.reset_mock()
        meta.pairing_tag, meta.pairing_start = None, (tag, 0)
        r.storage_hit_block_ids = ([], [])
        self.assertFalse(self.run_layers(w, meta))
        self.feedback.begin.assert_called_once_with(tag, 0)
        self.feedback.finish_rank.assert_not_called()

    def test_paired_feedback_waits_for_both_tp_ranks(self):
        tp0, tp1 = self.worker(0), self.worker(1)
        common = importlib.import_module(OD + ".common")
        r = prefix()
        r.persistent_block_ids, r.read_event_start = ([], []), -1
        meta = common.OdKvStorageConnectorMetadata(request_meta={"r": r})
        tag = ("run_" + "a" * 32, 0, 7)
        meta.pairing_tag, meta.pairing_start = tag, (tag, 10e9)
        message = pickle.dumps(meta)

        if os.name == "nt":
            sys.modules["fcntl"] = Mock()  # Only the POSIX file lock is unavailable.
        feedback = load("sim.stack.pairing_bandwidth",
                        self.pkg.parent / "runtime/sim/stack/pairing_bandwidth.py")
        feedback.ROOT = self.root
        file, memory = feedback.ledger(tag[0], os.getpid())
        self.addCleanup(file.close)
        self.addCleanup(memory.close)
        self.run_layers(tp0, pickle.loads(message))
        self.assertEqual(feedback.SLOT.unpack_from(memory)[:3], (7, 10e9, 1))
        self.run_layers(tp1, pickle.loads(message))
        self.assertEqual(feedback.SLOT.unpack_from(memory)[:3], (7, 0, 3))

    def test_timeline_observer_failures_do_not_cancel_forward(self):
        self.worker()
        mod = importlib.import_module(OD + ".od_timeline")
        log = mod.Log.__new__(mod.Log)
        log.file, log.failed = Mock(), False
        log.file.write.side_effect = OSError("disk full")
        with patch.object(mod.logger, "exception") as warning:
            log.write("step")
            log.write("step_end")
        self.assertTrue(log.failed)
        warning.assert_called_once()
        log.file.write.assert_called_once()
        c = mod.Compute.__new__(mod.Compute)
        c.npu, c.log, c.step, c.layer, c.stream = NS(current_stream=lambda: 2), Mock(), 4, 9, 1
        route = Mock(return_value=7)
        self.assertEqual(c.observe("moe", route, 42), 7)
        route.assert_called_once_with(42)
        c.log.write.assert_called_once_with("error", step=4, layer=9, reason="moe stream changed")

    def test_paired_timeline_with_real_customer_queue(self):
        import timeline
        from profile_stats import summarize

        class Event:
            syncs = 0

            def record(self, stream):
                self.ns = perf_counter_ns()

            def query(self):
                return True

            def elapsed_time(self, other):
                return (other.ns - self.ns) / 1e6

            def synchronize(self):
                Event.syncs += 1

        class Device:
            @staticmethod
            def npu_moe_init_routing(value):
                return value + 1

        class Layer:
            def forward(self, worker, meta):
                worker.wait_for_layer_load(str(self.layer_idx))
                if self.layer_idx > 0:
                    assert Device.npu_moe_init_routing(41) == 42
                worker.save_kv_layer(str(self.layer_idx), None, None, meta)

        folder = self.root / "probe"
        ctrl = self.root / "ctrl"
        ctrl.mkdir()
        read = Path.read_text
        self.enterContext(patch.object(Path, "read_text", lambda p, *a, **kw:
            "fake-boot" if p.name == "boot_id" else read(p, *a, **kw)))
        worker = self.worker()
        time_mod = importlib.import_module(OD + ".od_timeline")
        time_mod.monotonic_ns = perf_counter_ns
        npu = sys.modules["torch"].npu
        npu.Event = lambda enable_timing: Event()
        npu.current_stream = lambda: 7
        npu.current_device = lambda: 0
        npu.device = lambda dev: contextlib.nullcontext()
        worker._storage_interface._str_to_int_id.side_effect = lambda name: 91
        decoder = Layer()
        captured = []

        for rank in (0, 1):
            class Runner:
                def execute_model(self, scheduler_output):
                    meta = scheduler_output.kv_connector_metadata
                    worker.start_load_kv(None, meta)
                    for i in range(16):
                        decoder.layer_idx = i
                        decoder.forward(worker, meta)
                    worker.wait_for_save()
                    return 77

            probe = time_mod.Probe(0, rank, ctrl)
            self.addCleanup(lambda p=probe: p.session and p.session.close())
            if rank == 0:
                probe.hook_compute(Layer, Device)
            probe.hook_worker(worker)
            probe.hook_runner(Runner)
            captured.append((probe, Runner()))

        def output(hit, write=False):
            r = prefix()
            if not write:
                r.persistent_block_ids, r.read_event_start = ([], []), -1
            if not hit:
                r.storage_hit_block_ids = ([], [])
            return NS(total_num_scheduled_tokens=8, num_scheduled_tokens={"r": 8},
                      finished_req_ids=set(), scheduled_new_reqs=[
                          NS(req_id="r", num_computed_tokens=hit, prompt_token_ids=list(range(hit+8)))],
                      scheduled_cached_reqs=NS(req_ids=[], num_computed_tokens=[]),
                      kv_connector_metadata=NS(request_meta={"r": r}, pairing_tag=None, pairing_start=None))

        for i in range(2):
            cap = folder / str(i)
            cap.mkdir(parents=True)
            timeline.signal_workers(ctrl, cap, [0], "start")
            for probe, runner in captured:
                probe.update()
                self.assertEqual(runner.execute_model(output(2, write=i == 1)), 77)
                self.assertEqual(runner.execute_model(output(0, write=i == 1)), 77)
            timeline.signal_workers(ctrl, cap, [0], "stop")
            for probe, runner in captured:
                probe.update()
                self.assertEqual(runner.execute_model(output(0)), 77)
            with contextlib.redirect_stdout(io.StringIO()):
                report = summarize(cap, [0])["total"]
            self.assertEqual(report["read_bytes"], 2 * 16 * 64)
            self.assertEqual((report["steps"], report["read_steps"], report["moe_calls"]), (2, 1, 30))
            self.assertEqual((report["packets"], report["cross_layer_packets"]), (8, 8))
            self.assertEqual(worker._storage_interface.xds_put.call_count, i * 64)
            self.assertEqual(report["put_bytes"], i * 2 * 2 * 16 * 2 * 64)
            self.assertEqual(report["put_steps"], i * 2)
            self.assertGreaterEqual(report["device_join_ms"], report["zero_read_device_join_ms"])
            for rank in report["host_by_rank"]:
                self.assertGreaterEqual(rank["finish_ms"], rank["join_ms"])
                self.assertGreater(rank["get_reserve_ms"], 0)
                for field in ("put_reserve_ms", "put_submit_ms", "put_wait_ms"):
                    self.assertEqual(rank[field] > 0, bool(i))
            self.assertTrue((cap / "writes.csv").is_file())
            self.assertEqual(Event.syncs, (i+1)*2)
        layers, ids = time_mod.packet_layout(3, [32]*6, 2, {"a": 2, "b": 1}, 0)
        self.assertEqual((layers, ids), ({0: 96, 1: 96}, ["a", "b"]))
        self.assertEqual(time_mod.packet_layout(2, [32], 2, {"a": 2, "b": 1}, 0),
                         ({0: 32}, ["b"]))

    def test_early_final_packet_and_interrupted_forward(self):
        w = self.worker()
        r = prefix()
        r.persistent_block_ids = ([], [])
        tag = ("run_" + "1" * 32, 0, 8)
        meta = NS(request_meta={"r": r}, pairing_tag=tag, pairing_start=(tag, 10e9))
        w.start_load_kv(None, meta)
        w.wait_for_layer_load("0")
        w.wait_for_save()
        self.feedback.finish_rank.assert_called_once_with(tag, 0, False)
        self.assertFalse(w.get_kv_connector_kv_cache_events().get_all_events()[0][3])
        self.feedback.reset_mock()
        w.start_load_kv(None, meta)
        w.wait_for_layer_load("12")  # 4 layers per GET, last packet already reaped
        self.feedback.finish_rank.assert_called_once_with(tag, 0, True)
        w.wait_for_layer_load("15")
        w.wait_for_save()
        self.assertEqual(self.feedback.finish_rank.call_count, 1)

    def test_failed_fragment_and_submit(self):
        w = self.worker()
        tag = ("run_" + "2" * 32, 0, 7)
        meta = NS(request_meta={"r": prefix()}, pairing_tag=tag, pairing_start=(tag, 1e9))
        store = w._storage_interface
        store.xds_wait.side_effect = lambda rid, n, stream: (0, [int("prefix_load" in rid)] + [0]*(n-1))
        self.assertFalse(self.run_layers(w, meta))
        self.feedback.finish_rank.assert_called_once_with(tag, 0, False)
        self.assertEqual(w.get_block_ids_with_load_errors(), set())
        store.xds_wait.side_effect = lambda rid, n, stream: (0, [int("prefix_save" in rid)] + [0]*(n-1))
        self.assertEqual([record[2] for record in self.run_layers(w, meta)], [1, 3])
        self.assertTrue(all(call.args[1] == [] for call in self.failures.call_args_list))
        self.assertEqual(self.send.call_count, 32)
        store.xds_wait.side_effect = lambda rid, n, stream: (int("prefix_load" in rid), [1] + [0]*(n-1))
        self.assertFalse(self.run_layers(w, meta))
        self.assertEqual(w.get_block_ids_with_load_errors(), {102})
        self.feedback.reset_mock()
        store.xds_get.return_value = -1
        w.start_load_kv(None, meta)
        with self.assertRaisesRegex(RuntimeError, "xds_get failed"):
            w.wait_for_layer_load("0")
        w.wait_for_save()
        self.feedback.finish_rank.assert_called_once_with(tag, 0, False)
        self.assertEqual(w._xds_budget._available, 8)


if __name__ == "__main__":
    unittest.main()
