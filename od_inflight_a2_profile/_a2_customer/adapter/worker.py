"""Observe prefix transfers for A2 without changing the customer I/O protocol."""

import os

from ._a2_customer.upstream.worker import (
    OdKvStorageConnectorWorker as InflightWorker,
    logger,
)
from .od_event_bridge import OdEventBridge, OdKvStorageKVEvents


class OdKvStorageConnectorWorker(InflightWorker):
    def __init__(self, vllm_config, engine_id):
        super().__init__(vllm_config, engine_id)
        self._od_events = OdEventBridge(
            self._tp_rank, self._tp_size, vllm_config.cache_config.block_size
        )
        self._pairing_tag = None
        self._next_metadata = None
        self._prefix_ok = True
        self._reported_run = None
        logger.info("[OD_INFLIGHT] active rank=%d tp=%d pd_notify=listener_only", self._tp_rank, self._tp_size)
        if os.environ.get("OD_INFLIGHT_PROFILE") == "1" and self._kv_role != "kv_consumer":
            from .od_timeline import install

            install(self)

    def get_kv_connector_kv_cache_events(self) -> OdKvStorageKVEvents:
        return self._od_events.take_events()

    def start_load_kv(self, forward_context, connector_metadata):
        if self._kv_role == "kv_consumer":
            return super().start_load_kv(forward_context, connector_metadata)
        # The parent drains its previous submission before enqueueing a new GET.
        # Keep the old rank tag and event state until that drain has finished.
        self._next_metadata = connector_metadata
        try:
            result = super().start_load_kv(forward_context, connector_metadata)
            if self._next_metadata is not None:
                self._begin_batch(has_load=False)
            return result
        finally:
            self._next_metadata = None

    def _begin_batch(self, *, has_load):
        meta, self._next_metadata = self._next_metadata, None
        self._od_events.begin(meta, self._start_layer, self._kv_cache_layer_num)
        self._pairing_tag = getattr(meta, "pairing_tag", None) if has_load else None
        self._prefix_ok = True
        start = getattr(meta, "pairing_start", None)
        if start and ((has_load and start[1]) or (not start[1] and self._tp_rank == 0)):
            from sim.stack.pairing_bandwidth import begin

            begin(*start)

    def _enqueue_prefix_load(self, batch):
        # Only the first packet starts the charge. begin() deduplicates TP by step.
        if self._next_metadata is not None:
            self._begin_batch(has_load=True)
        return super()._enqueue_prefix_load(batch)

    def _wait_xds(self, io, stream_id, *, record_event=None):
        result = super()._wait_xds(io, stream_id, record_event=record_event)
        if self._pairing_tag is None and not self._od_events.active:
            return result
        ret, statuses = result
        # A positive fragment status can veto an A2 acknowledgement. The parent
        # still receives its original result and alone determines OD/PD failures.
        if "_prefix_load_" in io.batch_io_name:
            if ret != 0 or (statuses is not None and any(v > 0 for v in statuses)):
                self._prefix_ok = False
        elif "_prefix_save_" in io.batch_io_name and ret == 0:
            if statuses is not None and any(v > 0 for v in statuses):
                self._od_events.fail_writes(self._failed_io_blocks(io, statuses))
        return result

    def _finish_prefix(self, ok):
        tag, self._pairing_tag = self._pairing_tag, None
        if tag:
            from sim.stack.pairing_bandwidth import finish_rank

            finish_rank(tag, self._tp_rank, ok)
            if ok and self._reported_run != tag[0]:
                self._reported_run = tag[0]
                logger.info("[OD_INFLIGHT] GET_OK run=%s worker=%d rank=%d", tag[0], tag[1], self._tp_rank)
        self._od_events.finish_read(ok)

    def _wait_for_prefix_packet(self, batch):
        try:
            super()._wait_for_prefix_packet(batch)
        except Exception:
            self._finish_prefix(False)
            raise
        # The last packet may cover several layers. Later layer waits return early.
        if not batch.reads:
            self._finish_prefix(self._prefix_ok)

    def _drain_prefetched_loads(self, batch):
        super()._drain_prefetched_loads(batch)
        # A cancelled forward can leave unsubmitted layers in the batch.
        if batch.reads:
            self._finish_prefix(False)

    def _handle_store_failure(self, layer_idx, failed_block_ids, connector_metadata):
        super()._handle_store_failure(layer_idx, failed_block_ids, connector_metadata)
        self._od_events.fail_writes(failed_block_ids)

    def _send_save_complete_layer_to_scheduler(self, req_ids, layer_idx, connector_metadata):
        # An empty list still advances the shared layer index. No DEALER is
        # opened unless the scheduler has a PD listener for this batch.
        notify = req_ids if getattr(connector_metadata, "a2_pd_listener", True) else []
        super()._send_save_complete_layer_to_scheduler(notify, layer_idx, connector_metadata)
        self._od_events.finish_save_layer(layer_idx)
