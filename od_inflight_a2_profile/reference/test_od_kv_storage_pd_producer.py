# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project

from collections import defaultdict
from concurrent.futures import Future
from contextlib import nullcontext
from itertools import count
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def od_modules():
    pytest.importorskip("acl")
    pytest.importorskip("torch_npu")
    from vllm.distributed.kv_transfer.kv_connector.v1.od_kv_storage import (
        common,
        scheduler,
        worker,
    )

    return common, scheduler, worker


def _make_store_worker(module, start_layer, layer_count):
    worker = module.OdKvStorageConnectorWorker.__new__(
        module.OdKvStorageConnectorWorker
    )
    worker._start_layer = start_layer
    worker._end_layer = start_layer + layer_count
    worker._kv_cache_layer_num = layer_count
    worker._device_type = "npu"
    worker._use_mla = False
    worker._tp_rank = 0
    worker._physical_key_block_size = 32
    worker._physical_val_block_size = 16
    worker._block_one_layer_len = worker._storage_block_one_layer_len = 48
    worker._prefix_io_stream = SimpleNamespace(npu_stream=13)
    worker._prefix_io_stream_id = 13
    worker._load_batch = None
    worker._xds_budget = module._XdsDescriptorBudget(
        module.G_BATCH_IO_ACCEPTABLE_LENGTH
    )
    worker._storage_interface = Mock()
    ids = count()
    worker._storage_interface._str_to_int_id.side_effect = lambda _: next(ids)
    worker._storage_interface.batch_get_block_key.side_effect = list
    worker._init_xds_layout()
    return worker


def _mock_put_worker(
    module, monkeypatch, start_layer, layer_count, block_count=1, *, mock_publish=True
):
    worker = _make_store_worker(module, start_layer, layer_count)
    worker._kv_role = "kv_both"
    worker._enable_failure_escape = False
    blocks = (
        list(range(5, 5 + block_count)),
        list(range(42, 42 + block_count)),
    )
    metadata = SimpleNamespace(
        request_meta={
            "req": SimpleNamespace(persistent_block_ids=blocks, full_block_ids=blocks)
        }
    )
    worker._save_batch = module._PrefixSaveBatch(0, 0, ["req"], metadata, *blocks)
    if mock_publish:
        worker._send_save_complete_layer_to_scheduler = Mock()
    worker._save_queue = Mock()
    worker._save_queue.enqueue.side_effect = lambda fn, *args: fn(*args)

    source_stream = SimpleNamespace(npu_stream=23)
    device = SimpleNamespace(
        current_stream=lambda: source_stream, stream=lambda _: nullcontext()
    )
    monkeypatch.setattr(module, "get_module", lambda: device)
    event_ids = count(17)
    runtime = Mock()
    runtime.create_event.side_effect = lambda: (next(event_ids), 0)
    for name in ("record_event", "stream_wait_event", "destroy_event"):
        getattr(runtime, name).return_value = 0
    monkeypatch.setattr(module, "acl", SimpleNamespace(rt=runtime))

    storage = worker._storage_interface
    storage.xds_put.return_value = 0
    storage.xds_wait.side_effect = lambda _req_id, n, _stream_id: (0, [0] * n)
    return worker, source_stream, runtime, metadata


@pytest.mark.parametrize("submit_put", [False, True], ids=["rejected", "wait-failed"])
def test_pd_failed_put_records_each_layer_before_publication(
    od_modules, monkeypatch, submit_put
):
    _, _, module = od_modules
    worker, _, _, metadata = _mock_put_worker(
        module, monkeypatch, start_layer=3, layer_count=2, block_count=2
    )
    worker._kv_role = "kv_producer"
    worker._store_failure_block_ids = defaultdict(lambda: defaultdict(list))
    published = []

    def publish(req_ids, layer_idx, connector_metadata):
        assert req_ids == ["req"]
        assert connector_metadata is metadata
        failures = worker._store_failure_block_ids["req"].get(layer_idx, [])
        published.append((layer_idx, failures.copy()))

    worker._send_save_complete_layer_to_scheduler.side_effect = publish
    storage = worker._storage_interface
    worker.save_kv_layer("model.layers.3.self_attn", None, None, metadata)

    # Fail only the V descriptor of the second block in the second local layer.
    if submit_put:
        storage.xds_wait.side_effect = None
        storage.xds_wait.return_value = (1, [0, 0, 0, 1])
        worker.save_kv_layer("model.layers.4.self_attn", None, None, metadata)
    else:
        storage.xds_put.return_value = 1
        with pytest.raises(RuntimeError, match="xds_put"):
            worker.save_kv_layer("model.layers.4.self_attn", None, None, metadata)

    assert published == [(3, []), (4, [-1] if submit_put else [-2, -1])]
    assert storage.xds_wait.call_count == (2 if submit_put else 1)


def test_pd_early_response_at_threshold_and_finish_on_last_layer(
    od_modules, monkeypatch
):
    common, _, module = od_modules
    # Layer 10 is the threshold for 13 layers, inside a three-layer group.
    worker, _, _, metadata = _mock_put_worker(
        module, monkeypatch, start_layer=0, layer_count=13, mock_publish=False
    )
    worker._kv_role = "kv_producer"
    worker._total_num_hidden_layers = 13
    worker._shared_memory = [0]
    worker._dp_rank = worker._pp_rank = 0
    worker._tp_size = worker._pp_size = 1
    worker._scheduler_host = worker._pd_listen_host = "localhost"
    worker._scheduler_port = 64127
    worker._pd_listen_port = 42343
    worker._req_complete_layer_num = {}
    worker._req_send_finish_set = set()
    worker._store_failure_block_ids = defaultdict(lambda: defaultdict(list))
    worker._recv_pd_resource_tracker = SimpleNamespace(request_resources={})
    metadata.request_meta["req"].is_last_chunk = True

    notifications = []
    scheduler = Mock()
    scheduler.send_multipart.side_effect = lambda msg: notifications.append(
        (worker._req_complete_layer_num["req"], msg)
    )
    monkeypatch.setattr(module, "zmq_ctx", lambda *_args: nullcontext(scheduler))

    for layer_idx in range(12):
        worker.save_kv_layer(
            f"model.layers.{layer_idx}.self_attn", None, None, metadata
        )
    assert notifications == [(10, [b"", b"done"])]
    assert worker._req_complete_layer_num["req"] == 11

    def query(cursor):
        packet = common.PdDisaggRequest(["decode"], ["req"], [cursor])
        socket = Mock()
        socket.recv_multipart.side_effect = [(b"peer", b"", packet.to_bytes())]
        monkeypatch.setattr(module, "zmq_ctx", lambda *_args: nullcontext(socket))
        # Stop the listener when the single mocked query has been consumed.
        with pytest.raises(StopIteration):
            worker._decode_layer_request_listener(Mock())
        socket.send_multipart.assert_called_once()
        return common.PdDisaggResponse.from_bytes(
            socket.send_multipart.call_args.args[0][2]
        )

    assert query(9).layer_id == [12]
    assert worker.get_finished(set())[0] == set()

    monkeypatch.setattr(module, "zmq_ctx", lambda *_args: nullcontext(scheduler))
    worker.save_kv_layer("model.layers.12.self_attn", None, None, metadata)
    assert notifications == [(10, [b"", b"done"])]
    assert worker._req_complete_layer_num["req"] == 12
    response = query(12)
    assert response.layer_id == [13]
    assert response.store_failed_block_idxs == [[[]]]
    assert worker.get_finished(set())[0] == {"req"}
    assert worker.get_finished(set())[0] == set()


@pytest.mark.parametrize(("start_layer", "layer_count"), [(0, 6), (5, 5)])
def test_prefix_puts_submit_and_wait_each_layer(
    od_modules, monkeypatch, start_layer, layer_count
):
    _, _, module = od_modules
    worker, source_stream, runtime, metadata = _mock_put_worker(
        module, monkeypatch, start_layer, layer_count
    )
    storage = worker._storage_interface
    streams = [23 + local_layer % 2 for local_layer in range(layer_count)]
    for local_layer, stream in enumerate(streams):
        layer_idx = start_layer + local_layer
        source_stream.npu_stream = stream
        worker.save_kv_layer(
            f"model.layers.{layer_idx}.self_attn", None, None, metadata
        )
        assert worker._save_queue.enqueue.call_count == local_layer + 1
        assert (
            storage.xds_put.call_count == storage.xds_wait.call_count == local_layer + 1
        )

    written_layers = [
        {start_layer + mr // 2 for mr in call.kwargs["mr_id_list"]}
        for call in storage.xds_put.call_args_list
    ]
    assert written_layers == [
        {layer} for layer in range(start_layer, worker._end_layer)
    ]
    recorded_streams = [call.args[1] for call in runtime.record_event.call_args_list]
    assert recorded_streams == streams
    assert (
        runtime.stream_wait_event.call_count
        == runtime.destroy_event.call_count
        == layer_count
    )
    worker.wait_for_save()
    assert worker._save_queue.enqueue.call_count == layer_count
    worker._save_queue.join.assert_called_once()


def test_prefix_puts_skip_missing_layer(od_modules, monkeypatch):
    _, _, module = od_modules
    worker, _, _, metadata = _mock_put_worker(
        module, monkeypatch, start_layer=5, layer_count=3
    )
    storage = worker._storage_interface

    for layer_idx in (5, 7):
        worker.save_kv_layer(
            f"model.layers.{layer_idx}.self_attn", None, None, metadata
        )
    worker.wait_for_save()

    written_mrs = [call.kwargs["mr_id_list"] for call in storage.xds_put.call_args_list]
    assert written_mrs == [[0, 1], [4, 5]]
    published = worker._send_save_complete_layer_to_scheduler.call_args_list
    assert [call.args[1] for call in published] == [5, 7]
    worker._save_queue.join.assert_called_once()


def test_prefix_puts_reclaim_full_budget_before_next_slice(od_modules, monkeypatch):
    _, _, module = od_modules
    limit = module.G_BATCH_IO_ACCEPTABLE_LENGTH
    # Two fragments per block produce one full packet and a two-descriptor tail.
    worker, _, _, metadata = _mock_put_worker(
        module, monkeypatch, start_layer=0, layer_count=2, block_count=limit // 2 + 1
    )
    storage = worker._storage_interface
    steps = []

    def submit(**kwargs):
        steps.append(("put", kwargs["req_id"], len(kwargs["mr_id_list"])))
        return 0

    def wait(req_id, descriptor_count, _stream_id):
        steps.append(("wait", req_id, descriptor_count))
        return 0, [0] * descriptor_count

    storage.xds_put.side_effect = submit
    storage.xds_wait.side_effect = wait
    worker._send_save_complete_layer_to_scheduler.side_effect = (
        lambda *_args, **_kwargs: steps.append(("publish",))
    )

    finished = Future()

    def save_layers():
        try:
            for layer_idx in range(2):
                worker.save_kv_layer(
                    f"model.layers.{layer_idx}.self_attn", None, None, metadata
                )
        except Exception as exc:
            finished.set_exception(exc)
        else:
            finished.set_result(None)

    Thread(target=save_layers, daemon=True).start()
    finished.result(timeout=5)

    assert [step[0] for step in steps] == ["put", "wait", "put", "wait", "publish"] * 2
    submitted = [step[1:] for step in steps if step[0] == "put"]
    waited = [step[1:] for step in steps if step[0] == "wait"]
    assert submitted == waited
    assert [descriptor_count for _, descriptor_count in submitted] == [limit, 2] * 2
    published = worker._send_save_complete_layer_to_scheduler.call_args_list
    assert [call.args[:3] for call in published] == [
        (["req"], layer_idx, metadata) for layer_idx in range(2)
    ]
