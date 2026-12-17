"""Optional metadata for A2 experiments, computed after the customer decisions."""

from uuid import uuid4

from ._a2_customer.upstream.scheduler import OdKvStorageConnectorScheduler as CustomerScheduler
from .od_tp_event_guard import RankEventLedger


class OdKvStorageConnectorScheduler(CustomerScheduler):
    def build_connector_meta(self, scheduler_output):
        meta = super().build_connector_meta(scheduler_output)
        # Must match the customer's per-batch _layer_update_listener condition.
        meta.a2_pd_listener = any(
            prefix.is_last_chunk and self._requests_meta[rid].is_pd_prefill
            for rid, prefix in meta.request_meta.items()
        )
        return meta

    def get_num_new_matched_tokens(self, request, num_computed_tokens):
        matched = super().get_num_new_matched_tokens(request, num_computed_tokens)
        meta = self._requests_meta.get(request.request_id)
        if meta is not None:
            params = request.kv_transfer_params or {}
            # PD handoff requires the original PUT, even if a caller passes replay flags.
            pd = params.get("do_remote_prefill") or params.get("do_remote_decode")
            meta.a2_skip_dump = not pd and params.get("enable_phase2_dump") is False
            meta.a2_reindex = params.get("reindex_od_hits") is True
        return matched

    def _generate_dispatch_meta(self, req_meta, new_tokens, vllm_block_ids, need_load=True):
        start = (req_meta.token_processed - req_meta.spec_decode_accepted_token_num) // self._block_size
        meta = super()._generate_dispatch_meta(req_meta, new_tokens, vllm_block_ids, need_load)
        if getattr(req_meta, "a2_skip_dump", False) and not req_meta.is_pd_prefill:
            meta.persistent_block_ids = ([], [])

        def tokens(index, length):
            b = self._block_size
            return [list(req_meta.all_token_ids[i*b:(i+1)*b]) for i in range(index, index + length)]

        meta.read_event_start = -1
        if getattr(req_meta, "a2_reindex", False) and meta.storage_hit_block_ids[0]:
            meta.read_event_start = req_meta.hbm_hit_block_num
            meta.read_event_tokens = tokens(meta.read_event_start, len(meta.storage_hit_block_ids[0]))
        if meta.persistent_block_ids[0]:
            meta.dump_start_idx = start
            meta.dump_token_ids_list = tokens(start, len(meta.persistent_block_ids[0]))
        if meta.read_event_start >= 0 or meta.persistent_block_ids[0]:
            meta.event_save_id = uuid4().hex
        return meta

    def update_connector_output(self, connector_output):
        result = super().update_connector_output(connector_output)
        events = connector_output.kv_cache_events
        if events is not None:
            if not hasattr(self, "_a2_ledger"):
                self._a2_ledger = RankEventLedger(self._vllm_config.parallel_config.tensor_parallel_size)
            self._a2_ledger.ingest(events.get_all_events())
        return result

    def take_events(self):
        if hasattr(self, "_a2_ledger"):
            yield from self._a2_ledger.take_events()
