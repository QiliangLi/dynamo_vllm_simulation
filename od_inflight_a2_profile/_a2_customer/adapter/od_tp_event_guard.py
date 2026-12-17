"""OD-only rank acknowledgements. No vLLM imports; safe to unit test on CPU."""
import logging
import os

VERSION = "od-tp-ack-v1"
LOG = logging.getLogger(__name__)


def make_record(req_id, save_id, global_idx, od_hash, event):
    if not isinstance(req_id, str) or not req_id:
        raise ValueError("OD TP event: missing request ID")
    if not isinstance(save_id, str) or len(save_id) != 32:
        raise ValueError("OD TP event: missing scheduler save ID")
    if any(c not in "0123456789abcdef" for c in save_id):
        raise ValueError("OD TP event: invalid save ID")
    if type(global_idx) is not int or global_idx < 0:
        raise ValueError("OD TP event: invalid global block index")
    if type(od_hash) is not int or not 0 <= od_hash < 2**128:
        raise ValueError("OD TP event: invalid storage hash")
    if (event.medium != "DISK" or event.block_hashes != [od_hash & (2**64 - 1)]
            or type(event.block_size) is not int or event.block_size <= 0
            or len(event.token_ids) != event.block_size):
        raise ValueError("OD TP event: incomplete or inconsistent BlockStored")
    return (req_id, save_id, global_idx, od_hash, event)


def make_packet(rank, tp, records):
    if type(tp) is not int or tp < 1 or type(rank) is not int or not 0 <= rank < tp:
        raise ValueError("OD TP event: invalid rank/TP")
    return (VERSION, rank, tp, tuple(records))


def validate_packet(packet):
    if not isinstance(packet, (tuple, list)) or len(packet) != 4 or packet[0] != VERSION:
        raise ValueError("OD TP event: incompatible packet; restart all workers")
    _, rank, tp, records = packet
    make_packet(rank, tp, records)
    if not isinstance(records, (tuple, list)):
        raise ValueError("OD TP event: invalid records")
    for record in records:
        if not isinstance(record, (tuple, list)) or len(record) != 5:
            raise ValueError("OD TP event: invalid record")
        make_record(*record)
    return rank, tp, records


def suppress_for_test(rank, records):
    """Deliberately omit successful acknowledgements, never corrupt stored KV."""
    value = os.environ.get("OD_TP_EVENT_TEST_SUPPRESS_RANK")
    if value is None:
        return records
    if not value.isdigit():
        raise ValueError("OD_TP_EVENT_TEST_SUPPRESS_RANK must be an integer")
    if rank == int(value) and records:
        LOG.warning("[OD_TP_EVENT_TEST] suppress rank=%s records=%s", rank, len(records))
        return []
    return records


class RankEventBuffer:
    """Transport container compatible with the supplied vLLM utils.py loop.

    get_all_events() carries PRIVATE packets, not publishable KV events.
    Empty rank packets are truthy through the containing object.
    Worker-count callbacks are retained for compatibility, never used as proof.
    """
    def __init__(self, num_workers=1):
        self._packets = []
        self._transport_workers = num_workers

    def add_events(self, packets):
        packets = list(packets)
        for packet in packets:
            validate_packet(packet)
        self._packets.extend(packets)

    def get_all_events(self):
        return list(self._packets)

    def increment_workers(self, count=1):
        self._transport_workers += count

    def get_number_of_workers(self):
        return self._transport_workers

    def clear_events(self):
        self._packets.clear()
        self._transport_workers = 1

    def merge(self, other):
        self.add_events(other.get_all_events())
        return self

    def aggregate(self):
        # Only the scheduler ledger knows the required TP configuration.
        raise RuntimeError("OD private packets must pass through RankEventLedger")


class RankEventLedger:
    """Scheduler-only lifetime state; require distinct configured ranks per save.

    No raw packet leaves take_events(). Partial saves survive scheduling steps.
    Exhaustion disables new publication with an error; it never lowers quorum.
    """
    def __init__(self, expected_tp, max_keys=1_000_000):
        if type(expected_tp) is not int or expected_tp < 1:
            raise ValueError("Invalid configured TP")
        self.expected_tp = expected_tp
        self.max_keys = max_keys
        self._pending = {}
        self._retired = set()
        self.disabled = False

    def ingest(self, packets):
        if self.disabled:
            return
        packets = list(packets)
        try:
            for packet in packets:
                _, tp, _ = validate_packet(packet)
                if tp != self.expected_tp:
                    raise ValueError("OD event TP differs from scheduler configuration")
        except (ValueError, TypeError, AttributeError) as exc:
            self.disabled = True
            self._pending.clear()
            LOG.error("[OD_TP_EVENT_GUARD] disabled publication: %s", exc)
            return
        # Merge all reports before deciding readiness, so conflicts in this batch veto.
        for _, rank, _, records in packets:
            for req, save, index, full_hash, event in records:
                key = (req, save, index)
                if key in self._retired:
                    continue
                if key not in self._pending:
                    if len(self._pending) + len(self._retired) >= self.max_keys:
                        self.disabled = True
                        self._pending.clear()
                        LOG.error("[OD_TP_EVENT_GUARD] disabled: save-key capacity reached")
                        return
                    self._pending[key] = (full_hash, event, set())
                old_hash, old_event, ranks = self._pending[key]
                if old_hash != full_hash or old_event != event:
                    self._pending.pop(key)
                    self._retired.add(key)
                    LOG.error("[OD_TP_EVENT_GUARD] rejected conflicting save req=%s block=%s", req, index)
                    continue
                ranks.add(rank)

    def take_events(self):
        if self.disabled:
            return []
        ready = []
        for key, (_, event, ranks) in list(self._pending.items()):
            if ranks == set(range(self.expected_tp)):
                ready.append(event)
                del self._pending[key]
                self._retired.add(key)
        if ready:
            LOG.info("[OD_TP_EVENT_GUARD] publish=%s verified_tp=%s pending=%s",
                     len(ready), self.expected_tp, len(self._pending))
        return ready

    def stats(self):
        return dict(expected_tp=self.expected_tp, pending=len(self._pending),
                    retired=len(self._retired), disabled=self.disabled)
