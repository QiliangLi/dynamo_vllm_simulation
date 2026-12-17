"""CPU checks using the A2 ledger and event container contract."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
GUARD = HERE / "_a2_customer/adapter"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


kv_events = ModuleType("vllm.distributed.kv_events")
exec((HERE / "fixtures/kv_events.py.txt").read_text(encoding="utf-8"), vars(kv_events))
kv_events.BlockStored = SimpleNamespace
with patch.dict(sys.modules, {kv_events.__name__: kv_events}):
    guard = load("od.od_tp_event_guard", GUARD / "od_tp_event_guard.py")
    bridge = load("od.od_event_bridge", GUARD / "od_event_bridge.py")


def prefix(save_id="a" * 32):
    # One local block, one OD hit and two newly stored blocks.
    hashes = [str((1 << 90) + i) for i in (11, 12, 13, 14)]
    return SimpleNamespace(
        event_save_id=save_id,
        storage_hit_block_ids=(hashes[1:2], [102]),
        persistent_block_ids=(hashes[2:], [103, 104]),
        full_block_ids=(hashes, [101, 102, 103, 104]),
        read_event_start=1,
        read_event_tokens=[[3, 4]],
        dump_start_idx=2,
        dump_token_ids_list=[[5, 6], [7, 8]],
    )


class TestEventBridge(unittest.TestCase):
    def setUp(self):
        self.ledger = guard.RankEventLedger(2)
        self.ranks = [bridge.OdEventBridge(rank, 2, 2) for rank in (0, 1)]
        self.meta = prefix()
        self.begin(first=self.meta)

    def begin(self, **requests):
        metadata = SimpleNamespace(request_meta=requests)
        for rank in self.ranks:
            rank.begin(metadata, 4, 3)

    def collect(self):
        a, b = self.ranks
        packets = a.take_events().merge(b.take_events()).get_all_events()
        self.ledger.ingest(packets)
        return self.ledger.take_events()

    def test_split_confirmations_and_global_parent_chain(self):
        first, second = self.ranks
        first.finish_read(True)
        first.finish_read(True)
        for layer in (6, 4, 4, 5, 5):
            first.finish_save_layer(layer, [])
        packets = first.take_events().get_all_events()
        self.assertEqual([r[2] for r in packets[0][3]], [1, 2, 3])
        self.assertEqual(packets[0][3][0][3], (1 << 90) + 12)
        self.ledger.ingest(packets * 2)
        self.assertEqual(self.ledger.take_events(), [])
        second.finish_read(True)
        second.finish_save_layer(4, [])
        second.finish_save_layer(6, [])
        second.finish_save_layer(6, [])
        hit, = self.collect()
        self.assertEqual((hit.medium, hit.block_hashes, hit.parent_block_hash, hit.token_ids),
                         ("DISK", [12], 11, [3, 4]))
        second.finish_save_layer(5, [])
        self.assertEqual([(e.block_hashes, e.parent_block_hash) for e in self.collect()],
                         [([13], 12), ([14], 13)])
        self.assertEqual(first.take_events().get_all_events(), [(guard.VERSION, 0, 2, ())])
        self.assertEqual(self.collect(), [])

    def test_failed_prefix_cannot_publish_a_dependent_suffix(self):
        for i, rank in enumerate(self.ranks):
            rank.finish_read(i == 0)
            for layer in (4, 5, 6):
                rank.finish_save_layer(layer, [])
        self.assertEqual(self.collect(), [])

    def test_failed_write_fragment(self):
        for i, rank in enumerate(self.ranks):
            rank.finish_read(True)
            rank.finish_save_layer(4, [])
            rank.finish_save_layer(5, [104] if i == 1 else [])
            rank.finish_save_layer(6, [])
        self.assertEqual([e.block_hashes for e in self.collect()], [[12], [13]])

    def test_equal_low_64_bits_do_not_mask_conflicting_storage_hashes(self):
        other = prefix()
        other.full_block_ids[0][1] = other.storage_hit_block_ids[0][0] = str((1 << 91) + 12)
        self.ranks[1].begin(SimpleNamespace(request_meta={"first": other}), 4, 3)
        for rank in self.ranks:
            rank.finish_read(True)
        with self.assertLogs(guard.LOG, level="ERROR"):
            self.assertEqual(self.collect(), [])

    def test_replay_without_reindex_or_put(self):
        self.meta.read_event_start = -1
        self.meta.persistent_block_ids = ([], [])
        self.begin(first=self.meta)
        for rank in self.ranks:
            rank.finish_read(True)
            for layer in (4, 5, 6):
                rank.finish_save_layer(layer, [])
        self.assertEqual(self.collect(), [])

    def test_incomplete_batch_does_not_leak_into_next_save(self):
        for rank in self.ranks:
            rank.finish_read(True)
            for layer in (4, 5):
                rank.finish_save_layer(layer, [])
        self.begin(first=prefix("b" * 32))
        for rank in self.ranks:
            rank.finish_save_layer(6, [])
        self.assertEqual([e.block_hashes for e in self.collect()], [[12]])

    def test_mixed_batch_skips_disabled_put_and_partial_pd_tail(self):
        self.meta.persistent_block_ids = ([], [])
        self.meta.read_event_start = -1
        second = prefix("b" * 32)
        second.read_event_start = 0
        second.storage_hit_block_ids = (second.full_block_ids[0][:1], [101])
        second.dump_token_ids_list[-1] = [7]
        self.begin(first=self.meta, second=second)
        for rank in self.ranks:
            rank.finish_read(True)
            for layer in (4, 5, 6):
                rank.finish_save_layer(layer, [])
        events = self.collect()
        self.assertEqual([(e.block_hashes, e.parent_block_hash) for e in events],
                         [([11], None), ([13], 12)])


if __name__ == "__main__":
    unittest.main()
