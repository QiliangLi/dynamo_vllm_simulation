# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project

from collections import Counter
from concurrent.futures import Future
from contextlib import nullcontext
from functools import partial
from itertools import count
from threading import Event, Lock, Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def od_worker_module():
    pytest.importorskip("acl")
    pytest.importorskip("torch_npu")
    from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage import worker

    return worker


def _mock_worker(module, monkeypatch, layer_count):
    monkeypatch.setattr(
        module, "get_module", lambda: SimpleNamespace(stream=lambda _: nullcontext())
    )
    worker = module.OdKvStorageConnectorWorker.__new__(
        module.OdKvStorageConnectorWorker
    )
    worker._kv_role = "kv_both"
    worker._device_type = "npu"
    worker._use_mla = False
    worker._tp_rank = 1
    worker._start_layer = 5
    worker._end_layer = worker._start_layer + layer_count
    worker._kv_cache_layer_num = layer_count
    worker._physical_key_block_size = module.G_STORAGE_ACCEPTABLE_LENGTH + 17
    worker._physical_val_block_size = 37
    worker._block_one_layer_len = (
        worker._physical_key_block_size + worker._physical_val_block_size
    )
    worker._storage_block_one_layer_len = 2 * worker._block_one_layer_len
    worker._prefix_io_stream = object()
    worker._prefix_io_stream_id = 13
    worker._load_wait_stream_id = 14
    worker._io_seq = 0
    worker._load_batch = None
    worker._save_batch = None
    worker._load_failure_block_ids = set()
    worker._xds_budget = module._XdsDescriptorBudget(
        module.G_BATCH_IO_ACCEPTABLE_LENGTH
    )
    io_ids = count()
    storage = worker._storage_interface = Mock()
    storage._str_to_int_id.side_effect = lambda _: next(io_ids)
    storage.batch_get_block_key.side_effect = lambda hashes: [
        f"key:{block_hash}" for block_hash in hashes
    ]
    worker._init_xds_layout()
    return worker


def _run_in_background(func, *args):
    future = Future()

    def run():
        try:
            future.set_result(func(*args))
        except Exception as exc:
            future.set_exception(exc)

    Thread(target=run, daemon=True).start()
    return future


def _wait_for_all_layers(worker):
    for layer_idx in range(worker._start_layer, worker._end_layer):
        worker.wait_for_layer_load(f"model.layers.{layer_idx}.self_attn")


@pytest.mark.parametrize(
    ("block_count", "second_submission_failure"),
    [
        pytest.param(1, None, id="merged"),
        pytest.param(342, None, id="split"),
        pytest.param(342, "exception", id="submit-exception"),
        pytest.param(342, "rejected", id="submit-rejected"),
    ],
)
def test_grouped_prefix_gets_reclaim_full_budget_and_continue(
    od_worker_module, monkeypatch, block_count, second_submission_failure
):
    from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage.common import (
        OdKvStorageConnectorMetadata,
        PrefixMeta,
    )

    module = od_worker_module
    worker = _mock_worker(module, monkeypatch, layer_count=5)
    storage = worker._storage_interface

    worker._async_layer_load_task_queue = SimpleNamespace(enqueue=_run_in_background)

    events = []
    transfers = Counter()
    pending = {}
    first_get = Event()
    capacity = module.G_BATCH_IO_ACCEPTABLE_LENGTH

    def descriptors(get_field):
        fields = (
            "mr_id_list",
            "block_hash_list",
            "hbm_addr_list",
            "storage_offset_list",
            "length_list",
            "block_key_list",
        )
        return list(zip(*(get_field(field) for field in fields), strict=True))

    def submit(**kwargs):
        if second_submission_failure and events == [
            ("get", capacity),
            ("wait", capacity),
        ]:
            if second_submission_failure == "exception":
                raise RuntimeError("second GET submission failed")
            return 17
        req_id = kwargs["req_id"]
        submitted = descriptors(kwargs.__getitem__)
        assert 0 < len(submitted) <= capacity
        assert req_id not in pending
        events.append(("get", len(submitted)))
        pending[req_id] = len(submitted)
        assert sum(pending.values()) <= capacity
        transfers.update(submitted)
        first_get.set()
        return 0

    def wait(req_id, output_len, *_args, **_kwargs):
        assert pending.pop(req_id) == output_len
        events.append(("wait", output_len))
        return 0, [0] * output_len

    storage.xds_get.side_effect = submit
    storage.xds_wait.side_effect = wait

    first_layer = worker._start_layer
    hashes = list(range(1000, 1000 + block_count))
    block_ids = list(range(1, 1 + block_count))
    blocks = (hashes, block_ids)
    metadata = OdKvStorageConnectorMetadata(
        request_meta={"r": PrefixMeta(blocks, ([], []), blocks, is_last_chunk=False)}
    )

    key_size = worker._physical_key_block_size
    value_size = worker._physical_val_block_size
    max_fragment = module.G_STORAGE_ACCEPTABLE_LENGTH
    fragments = (
        (0, key_size, 0, 0, max_fragment),
        (0, key_size, max_fragment, max_fragment, key_size - max_fragment),
        (1, value_size, 0, key_size, value_size),
    )
    expected = Counter(
        (
            2 * (layer_idx - first_layer) + region,
            block_hash,
            block_id * size + hbm_offset,
            layer_idx * worker._storage_block_one_layer_len
            + worker._tp_rank * worker._block_one_layer_len
            + storage_offset,
            length,
            f"key:{block_hash}",
        )
        for layer_idx in range(first_layer, worker._end_layer)
        for region, size, hbm_offset, storage_offset, length in fragments
        for block_hash, block_id in zip(hashes, block_ids, strict=True)
    )

    worker.start_load_kv(None, metadata)
    assert first_get.wait(5)
    assert events[0] == ("get", min(capacity, expected.total()))
    completion = _run_in_background(_wait_for_all_layers, worker)
    if second_submission_failure:
        with pytest.raises(RuntimeError, match="GET submission failed|xds_get failed"):
            completion.result(timeout=5)
        assert events == [("get", capacity), ("wait", capacity)]
        assert not pending
        # A rejected submission must return its reservation to the next forward.
        second_submission_failure = None
        events.clear()
        transfers.clear()
        worker.start_load_kv(None, metadata)
        completion = _run_in_background(_wait_for_all_layers, worker)

    completion.result(timeout=5)
    assert events[:2] == [
        ("get", min(capacity, expected.total())),
        ("wait", min(capacity, expected.total())),
    ]
    assert transfers == expected
    assert not pending


@pytest.mark.parametrize(
    ("put_size", "expected_get_sizes"),
    [
        pytest.param(256, [768, 768, 264], id="partial-window"),
        pytest.param(1024, [1024, 776], id="full-window"),
    ],
)
def test_prefix_gets_share_budget_with_inflight_layer_put(
    od_worker_module, monkeypatch, put_size, expected_get_sizes
):
    from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage.common import (
        OdKvStorageConnectorMetadata,
        PrefixMeta,
    )

    module = od_worker_module
    worker = _mock_worker(module, monkeypatch, layer_count=3)
    worker._physical_key_block_size = 32
    worker._physical_val_block_size = 16
    worker._block_one_layer_len = worker._storage_block_one_layer_len = 48
    worker._init_xds_layout()
    worker._prefix_io_stream = SimpleNamespace(npu_stream=13)
    worker._enable_failure_escape = False
    worker._send_save_complete_layer_to_scheduler = Mock()
    monkeypatch.setattr(
        module,
        "get_module",
        lambda: SimpleNamespace(
            stream=lambda _: nullcontext(),
            current_stream=lambda: SimpleNamespace(npu_stream=23),
        ),
    )
    runtime = Mock()
    runtime.create_event.return_value = (17, 0)
    for name in ("record_event", "stream_wait_event", "destroy_event"):
        getattr(runtime, name).return_value = 0
    monkeypatch.setattr(module, "acl", SimpleNamespace(rt=runtime))

    put_started = Event()
    release_put = Event()
    reader_waiting = Event()
    put_tasks = []
    condition = worker._xds_budget._condition
    wait_for_slots = condition.wait
    full_window = put_size == module.G_BATCH_IO_ACCEPTABLE_LENGTH

    def observe_slot_wait(*args, **kwargs):
        reader_waiting.set()
        return wait_for_slots(*args, **kwargs)

    monkeypatch.setattr(condition, "wait", observe_slot_wait)

    def enqueue_put(func, *args):
        put_tasks.append(_run_in_background(func, *args))

    def enqueue_get(func, *args):
        def submit_after_put():
            assert put_started.wait(5)
            func(*args)

        _run_in_background(submit_after_put)

    worker._save_queue = SimpleNamespace(enqueue=enqueue_put)
    worker._async_layer_load_task_queue = SimpleNamespace(enqueue=enqueue_get)
    storage = worker._storage_interface
    lock = Lock()
    pending = {}
    get_sizes = []

    def submit(operation, **kwargs):
        descriptor_count = len(kwargs["mr_id_list"])
        with lock:
            req_id = kwargs["req_id"]
            assert req_id not in pending
            pending[req_id] = (operation, descriptor_count)
            assert sum(size for _, size in pending.values()) <= (
                module.G_BATCH_IO_ACCEPTABLE_LENGTH
            )
            if operation == "get":
                assert any(kind == "put" for kind, _ in pending.values()) != full_window
                get_sizes.append(descriptor_count)
            else:
                assert descriptor_count == put_size
                put_started.set()
        return 0

    def wait(req_id, descriptor_count, *_args, **_kwargs):
        with lock:
            operation, submitted_count = pending[req_id]
            assert submitted_count == descriptor_count
        if operation == "put":
            assert release_put.wait(5)
        with lock:
            del pending[req_id]
        return 0, [0] * descriptor_count

    storage.xds_get.side_effect = partial(submit, "get")
    storage.xds_put.side_effect = partial(submit, "put")
    storage.xds_wait.side_effect = wait
    read_blocks = (list(range(300)), list(range(300)))
    write_ids = list(range(300, 300 + put_size // 2))
    write_blocks = (write_ids, write_ids)
    metadata = OdKvStorageConnectorMetadata(
        request_meta={
            "r": PrefixMeta(read_blocks, write_blocks, read_blocks, is_last_chunk=False)
        }
    )
    worker.start_load_kv(None, metadata)
    worker.save_kv_layer(
        f"model.layers.{worker._start_layer}.self_attn", None, None, metadata
    )
    assert len(put_tasks) == 1
    try:
        read_task = _run_in_background(_wait_for_all_layers, worker)
        if full_window:
            assert reader_waiting.wait(5)
            with lock:
                assert list(pending.values()) == [("put", put_size)]
                assert not get_sizes
            release_put.set()
        read_task.result(timeout=5)
        assert get_sizes == expected_get_sizes
        if not full_window:
            assert list(pending.values()) == [("put", put_size)]
            worker._send_save_complete_layer_to_scheduler.assert_not_called()
    finally:
        release_put.set()
    put_tasks[0].result(timeout=5)
    assert not pending


@pytest.mark.parametrize(
    ("block_count", "mooncake", "failed_put"),
    [
        pytest.param(1, False, False, id="read"),
        pytest.param(100, False, False, id="split"),
        pytest.param(0, False, False, id="already-local"),
        pytest.param(1, True, False, id="mooncake"),
        pytest.param(1, True, True, id="mooncake-failed-put"),
    ],
)
def test_grouped_pd_gets_follow_producer_readiness(
    od_worker_module, monkeypatch, block_count, mooncake, failed_put
):
    from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage.common import (
        PdDisaggReqMeta,
        PdDisaggRequest,
        PdDisaggResponse,
    )

    module = od_worker_module
    worker = _mock_worker(module, monkeypatch, layer_count=6)
    worker._kv_role = "kv_consumer"
    worker._enable_failure_escape = mooncake
    worker._req_send_finish_set = set()
    worker._pd_async_load_stream = [object()]
    worker._pd_async_load_stream_id = [17]
    resources = {}
    worker._recv_pd_resource_tracker = SimpleNamespace(request_resources=resources)
    meta = PdDisaggReqMeta(
        local_block_ids=list(range(4, 4 + block_count)),
        remote_block_hashes=list(range(123, 123 + block_count)),
        remote_engine_id=12,
        remote_host="localhost",
        remote_port=1234,
        remote_complete_layer_num=11,
        transfer_id="p-req",
        remote_bootstrap_addr="",
    )
    events = []
    requests = []
    pending = {}
    ready_layer = worker._start_layer

    def send(payload):
        request = PdDisaggRequest.from_bytes(payload)
        assert not pending
        if request.req_id:
            assert request.req_id == ["d-req"]
            assert request.transfer_id == ["p-req"]
            (cursor,) = request.layer_id
            requests.append(cursor)
            events.append(("query", cursor))
        else:
            assert request.req_id == request.transfer_id == request.layer_id == []
            assert resources["d-req"].local_complete_layer_num == worker._end_layer
            events.append(("query", None))

    def recv():
        nonlocal ready_layer
        if events[-1] == ("query", None):
            return PdDisaggResponse([], [], [], []).to_bytes()
        cursor = requests[-1]
        ready_layer = {5: 7, 7: 11}[cursor]
        failures = [
            [-1] if failed_put and layer == 5 else []
            for layer in range(cursor, ready_layer)
        ]
        return PdDisaggResponse(
            ["d-req"],
            ["p-req"],
            [ready_layer],
            [failures],
        ).to_bytes()

    def open_socket(socket_type, path):
        assert socket_type == module.zmq.REQ
        assert path == "tcp://localhost:1234"
        return nullcontext(SimpleNamespace(send=send, recv=recv))

    zmq_context = Mock(side_effect=open_socket)
    monkeypatch.setattr(module, "zmq_ctx", zmq_context)

    def submit(**kwargs):
        layers = tuple(
            worker._start_layer + mr_id // 2 for mr_id in kwargs["mr_id_list"]
        )
        assert all(layer < ready_layer for layer in layers)
        assert len(layers) == len(kwargs["block_hash_list"])
        assert 0 < len(layers) <= module.G_BATCH_IO_ACCEPTABLE_LENGTH
        assert set(kwargs["block_hash_list"]).issubset(meta.remote_block_hashes)
        events.append(("get", tuple(dict.fromkeys(layers))))
        pending[kwargs["req_id"]] = len(layers)
        assert sum(pending.values()) <= module.G_BATCH_IO_ACCEPTABLE_LENGTH
        return 0

    def wait(req_id, output_len, *_args, **_kwargs):
        assert pending.pop(req_id) == output_len
        events.append(("wait", output_len))
        return 0, [0] * output_len

    def finish_wait(item):
        io_list, future = item
        future.set_result(worker._read_blocks_wait_task(io_list, 0))

    def start_fallback(pulls):
        pull = pulls[meta.remote_engine_id]["d-req"]
        assert pull.local_block_ids == [[4]]
        events.append(("mooncake", tuple(pull.layer_idxs)))

    worker._storage_interface.xds_get.side_effect = submit
    worker._storage_interface.xds_wait.side_effect = wait
    worker._mooncake_plugin = SimpleNamespace(start_load_kv=start_fallback)
    wait_queue = SimpleNamespace(put=finish_wait)
    read = _run_in_background(
        worker._read_blocks,
        "tcp://localhost:1234",
        [("d-req", meta)],
        0,
        wait_queue,
        42,
    )
    read.result(timeout=5)

    assert zmq_context.call_count == 3
    assert requests == [5, 7]
    assert not pending
    assert resources["d-req"].local_complete_layer_num == worker._end_layer
    if mooncake:
        assert events == [
            ("query", 5),
            ("get", (6,) if failed_put else (5, 6)),
            ("wait", 3 if failed_put else 6),
            ("mooncake", (5, 6)),
            ("query", 7),
            ("get", (7, 8, 9, 10)),
            ("wait", 12),
            ("mooncake", (7, 8, 9, 10)),
            ("query", None),
        ]
    elif block_count == 1:
        assert events == [
            ("query", 5),
            ("get", (5, 6)),
            ("wait", 6),
            ("query", 7),
            ("get", (7, 8, 9, 10)),
            ("wait", 12),
            ("query", None),
        ]
    elif block_count:
        # Four ready layers with three fragments per block split 1200
        # descriptors across two GETs in the same round.
        assert events == [
            ("query", 5),
            ("get", (5, 6)),
            ("wait", 600),
            ("query", 7),
            ("get", (7, 8, 9, 10)),
            ("wait", 1024),
            ("get", (10,)),
            ("wait", 176),
            ("query", None),
        ]
    else:
        assert events == [("query", 5), ("query", 7), ("query", None)]

    assert worker.get_finished(set()) == (set(), {"d-req"})
    assert worker.get_finished(set()) == (set(), set())
    assert not worker.get_block_ids_with_load_errors()
