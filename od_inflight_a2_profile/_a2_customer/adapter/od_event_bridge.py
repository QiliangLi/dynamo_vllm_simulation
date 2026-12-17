"""Send A2's per-rank DISK confirmations through the existing OD TP ledger."""

import logging
from collections import deque

from vllm.distributed.kv_events import BlockStored, KVConnectorKVEvents

from .od_tp_event_guard import (
    RankEventBuffer,
    make_packet,
    make_record,
    suppress_for_test,
)

logger = logging.getLogger(__name__)
_MASK64 = (1 << 64) - 1


class OdKvStorageKVEvents(RankEventBuffer, KVConnectorKVEvents):
    """The scheduler's RankEventLedger publishes blocks after TP confirmation."""


class OdEventBridge:
    def __init__(self, tp_rank: int, tp_size: int, block_size: int):
        self._rank = tp_rank
        self._tp_size = tp_size
        self._block_size = block_size
        self._records = deque()
        self._reads = []
        self._writes = []

    @property
    def active(self):
        return bool(self._reads or self._writes)

    def begin(self, connector_metadata, start_layer: int, layer_count: int):
        # wait_for_save joins the previous batch's save queue before its buffers
        # can be reused. Confirmed records may still await collection.
        self._reads = []
        self._writes = []
        self._read_ok = False
        for rid, meta in connector_metadata.request_meta.items():
            # Unextended customer PrefixMeta carries no A2 event identity.
            if not getattr(meta, "event_save_id", None):
                continue
            if getattr(meta, "read_event_start", -1) >= 0 and meta.storage_hit_block_ids[0]:
                self._reads.append((rid, meta))
            if getattr(meta, "dump_start_idx", -1) >= 0 and meta.persistent_block_ids[0]:
                self._writes.append((rid, meta))
        if self._writes:
            self._pending = set(range(start_layer, start_layer + layer_count))
            self._failed = set()

    def finish_read(self, ok: bool):
        """A failed prefix GET cancels reindexing for this rank's entire batch."""
        self._read_ok = ok
        reads, self._reads = self._reads, []
        if ok:
            for rid, meta in reads:
                self._record_blocks(
                    rid, meta, meta.read_event_start, meta.storage_hit_block_ids,
                    meta.read_event_tokens, (),
                )

    def fail_writes(self, failed_blocks):
        """Retain failed physical IDs for event publication only."""
        if self._writes:
            self._failed.update(failed_blocks)

    def finish_save_layer(self, layer_idx: int, failed_blocks=()):
        """The save queue calls this once all slices of a layer have settled."""
        if not self._writes:
            return
        self._failed.update(failed_blocks)
        self._pending.discard(layer_idx)
        if self._pending:
            return
        writes, self._writes = self._writes, []
        for rid, meta in writes:
            # A suffix computed from a missing prefix cannot extend the OD index.
            if meta.storage_hit_block_ids[0] and not self._read_ok:
                continue
            self._record_blocks(
                rid, meta, meta.dump_start_idx, meta.persistent_block_ids,
                meta.dump_token_ids_list, self._failed,
            )

    def _record_blocks(self, rid, meta, start, blocks, token_blocks, failed):
        hashes, physical_ids = blocks
        full = meta.full_block_ids[0]
        if (start < 0 or start + len(hashes) > len(full)
                or not len(hashes) == len(physical_ids) == len(token_blocks)):
            logger.error("Invalid OD event block range for request %s", rid)
            return
        for i, (value, block_id, tokens) in enumerate(zip(hashes, physical_ids, token_blocks)):
            # PD can write a padded tail. Only complete token blocks form a prefix.
            if block_id in failed or len(tokens) != self._block_size:
                continue
            index = start + i
            od_hash = int(value)
            if od_hash != int(full[index]):
                logger.error("OD event hash mismatch for request %s block %d", rid, index)
                continue
            event = BlockStored(
                block_hashes=[od_hash & _MASK64],
                parent_block_hash=int(full[index - 1]) & _MASK64 if index else None,
                token_ids=list(tokens),
                block_size=self._block_size,
                lora_id=None,
                medium="DISK",
                lora_name=None,
            )
            self._records.append(make_record(rid, meta.event_save_id, index, od_hash, event))

    def take_events(self) -> OdKvStorageKVEvents:
        records = []
        while True:
            try:
                records.append(self._records.popleft())
            except IndexError:
                break
        # Empty rank packets are part of the A2 transport contract.
        packet = make_packet(self._rank, self._tp_size, suppress_for_test(self._rank, records))
        events = OdKvStorageKVEvents(num_workers=1)
        events.add_events([packet])
        return events
