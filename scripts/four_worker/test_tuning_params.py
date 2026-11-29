"""The strategy knobs the automatic tuning moves (docs/新策略自动调优任务说明-20261128.md, 3.1).

Run against a harness with all four strategy patches applied and the pinned vLLM source on
PYTHONPATH. The defaults reproduce the behaviour the other four test files describe; every test
here moves at least one knob and checks that the ledger, the worker gate and the offline checker
follow it.
"""
from dataclasses import asdict
import json
from pathlib import Path
from types import MethodType, SimpleNamespace
import unittest
from unittest.mock import Mock

from check_read_admission import check_bandwidth_ledger
from sim.control_events import ControlEvent
from sim.engine import Engine, make_request
from sim.request_profile import RequestProfile, normalize_config
from sim.stack.read_admission import FrozenAdmission
from sim.stack.scheduler_admission import ReadGate, patch_schedule

GB = 10**9


def demo_config():
    import sim.engine
    root = Path(sim.engine.__file__).resolve().parents[1]
    return json.loads((root / "configs/demo.json").read_text())


class ClassificationAndLedgerKnobs(unittest.TestCase):
    def setUp(self):
        self.config = dict(mode="tfs", quantile=.75, release_on="first_token",
                           reference_bandwidth_Bps=25*GB, worker_count=4,
                           placement="scheduler", bandwidth_permits=True)

    def make(self, **knobs):
        """A new ledger on the accumulated config; it is also kept in ``self.ledger``."""
        self.config.update(knobs)
        self.ledger = FrozenAdmission(self.config)
        return self.ledger

    def arrive(self, rid, demand):
        p = RequestProfile(rid, 0., "test", 256, 128 if demand else 0,
                           1024 if demand else 0, .1, demand*GB, .1, .4)
        self.ledger.on_arrivals([p], 0.)
        self.ledger.dispatch_unreserved(rid, 0.)
        return self.ledger.hints[rid]

    def acquire(self, rid, key="key"):
        return self.ledger.acquire(rid, 0, key, 1, self.ledger.hints[rid], .1)

    def release(self, rid):
        self.ledger.on_event(ControlEvent(rid+"-first", "first_token", rid, 0, .2, .2), .2)

    def audit(self):
        return check_bandwidth_ledger(
            self.ledger.logs,
            {rid: asdict(rec) for rid, rec in self.ledger.records.items()},
            self.ledger.hints, self.ledger.permits,
            dict(admission=self.config, workers=4))

    def test_fair_share_factor_moves_the_heavy_line(self):
        # A doubled factor halves the share (3.125 GB/s): 5 GB/s is heavy, where 6.25 kept it light.
        self.make(fair_share_factor=2.0)
        self.assertTrue(self.arrive("five", 5)["is_heavy_read"])
        self.make(fair_share_factor=1.0)
        self.assertFalse(self.arrive("five", 5)["is_heavy_read"])
        # A halved factor doubles the share (12.5 GB/s): 10 GB/s is light.
        self.make(fair_share_factor=.5)
        self.assertFalse(self.arrive("ten", 10)["is_heavy_read"])

    def test_heavy_needs_quantile_false_classifies_by_share_alone(self):
        # Share = 25 / (4 * 4) = 1.56 GB/s; the P75 threshold sits at 20 GB/s once four such requests arrived.
        self.make(fair_share_factor=4.0)
        for rid in ("a", "b", "c", "d"):
            self.arrive(rid, 20)
        self.assertFalse(self.arrive("five", 5)["is_heavy_read"])   # Over the share, but under the threshold.
        self.make(fair_share_factor=4.0, heavy_needs_quantile=False)
        for rid in ("a", "b", "c", "d"):
            self.arrive(rid, 20)
        self.assertTrue(self.arrive("five", 5)["is_heavy_read"])

    def test_permit_budget_factor_scales_the_ledger(self):
        self.make(permit_budget_factor=.5)
        self.arrive("ten", 10)
        self.arrive("five", 5)
        self.assertTrue(self.acquire("ten")["granted"])
        denied = self.acquire("five")
        self.assertFalse(denied["granted"])
        self.assertEqual((denied["held_Bps"], denied["remaining_Bps"]), (10*GB, 2.5*GB))
        self.release("ten")
        self.assertTrue(self.acquire("five")["granted"])
        self.release("five")
        results = self.audit()
        self.assertEqual((results["bandwidth_budget_Bps"], results["fair_share_Bps"]), (12.5*GB, 3.125*GB))

    def test_max_heavy_permits_caps_concurrency(self):
        self.make(max_heavy_permits=1)
        self.arrive("ten", 10)
        self.arrive("eight", 8)
        self.assertTrue(self.acquire("ten")["granted"])
        denied = self.acquire("eight")      # Fits the budget, but one heavy already runs.
        self.assertFalse(denied["granted"])
        self.assertEqual(denied["remaining_Bps"], 15*GB)
        self.release("ten")
        self.assertTrue(self.acquire("eight")["granted"])
        self.release("eight")
        self.audit()

    def test_ledger_and_checker_agree_with_every_knob_moved(self):
        self.make(fair_share_factor=1.5, permit_budget_factor=.8, heavy_needs_quantile=False,
                  max_heavy_permits=2)
        for rid, demand in (("a", 1), ("b", 5), ("c", 30), ("d", 7), ("e", 25)):
            self.arrive(rid, demand)
        heavy = [rid for rid in "abcde" if self.ledger.hints[rid]["is_heavy_read"]]
        # Share = 20 / (1.5 * 4) = 3.33 GB/s; the budget is 20 GB/s.
        self.assertEqual(heavy, ["b", "c", "d", "e"])
        self.assertTrue(self.acquire("b")["granted"])
        self.assertFalse(self.acquire("c")["granted"])   # 5 + 30 exceeds 20.
        self.assertTrue(self.acquire("d")["granted"])
        self.assertFalse(self.acquire("e")["granted"])   # 12 + 25 exceeds 20, and two heavies already run.
        self.release("b")
        self.release("d")
        self.assertTrue(self.acquire("e")["granted"])   # Alone, the oversized request runs.
        self.release("e")
        self.assertTrue(self.acquire("c")["granted"])
        self.release("c")
        results = self.audit()
        self.assertEqual((results["oversized_alone_grants"], results["final_held_Bps"]), (2, 0.))
        self.assertEqual(results["peak_held_Bps"], 30*GB)


class NormalizedDefaults(unittest.TestCase):
    def test_defaults_reproduce_the_original_constants_and_values_are_validated(self):
        admission = normalize_config(demo_config())["admission"]
        self.assertEqual(admission["fair_share_factor"], 1.0)
        self.assertEqual(admission["heavy_needs_quantile"], True)
        self.assertEqual(admission["permit_budget_factor"], 1.0)
        self.assertEqual(admission["max_heavy_permits"], 0)
        self.assertEqual(admission["light_limit_factor"], 1.0)
        self.assertEqual(admission["light_pick"], "largest_fit")
        self.assertEqual(admission["headroom_factor"], 1.0)
        self.assertEqual(admission["headroom_reserve_fraction"], 0.0)
        self.assertEqual(admission["all_over_pick"], "first_heavy")
        self.assertEqual(admission["snapshot_order"], "queue")
        for key, value in (("light_pick", "bogus"), ("all_over_pick", "bogus"), ("snapshot_order", "bogus"),
                           ("fair_share_factor", 0), ("permit_budget_factor", -1), ("headroom_factor", 0),
                           ("light_limit_factor", -.5), ("headroom_reserve_fraction", 1),
                           ("max_heavy_permits", -1), ("max_heavy_permits", True), ("heavy_needs_quantile", 1),
                           ("fair_share_factor", "2")):
            config = demo_config()
            config["admission"] = dict(config.get("admission") or {}, **{key: value})
            with self.assertRaises(ValueError, msg="%s=%r" % (key, value)):
                normalize_config(config)


class SchedulerHarness(unittest.TestCase):
    """A real scheduler whose ReadGate talks to a mock ledger."""

    def setUp(self):
        cfg = demo_config()
        cfg.update(scheduler="upstream", enable_prefix_caching=False, max_num_seqs=1)
        self.engine = Engine(0, cfg, SimpleNamespace(present=set()))
        self.scheduler = self.engine.scheduler
        self.client = Mock()
        self.client.prefill_started_async.return_value = (None, None, None)
        self.scheduler.schedule = MethodType(patch_schedule(type(self.scheduler).schedule), self.scheduler)

    def gate(self, **knobs):
        gate = ReadGate(self.client, 0, bandwidth_share_Bps=6.25e9, tuning=knobs, **self.gate_options)
        self.scheduler._read_gate = gate
        return gate

    gate_options = {}

    def add(self, rid, pressure, *, heavy=False, arrival=0, skipped=False):
        req = make_request(dict(id=rid, prompt_token_ids=[100]*64, output_tokens=1, arrival_s=arrival), 16, "fcfs")
        req.sampling_params.extra_args = dict(storage_hint=dict(
            version=1, is_heavy_read=heavy, threshold_version=1,
            estimated_remote_read_bytes=32*131072, pressure_Bps=int(pressure*1e9)))
        self.scheduler.add_request(req)
        if skipped:
            self.scheduler.waiting.remove_request(req)
            self.scheduler.skipped_waiting.add_request(req)
        return req

    def selected(self):
        return set(self.scheduler.schedule().num_scheduled_tokens)

    def refuse(self, remaining):
        self.client.control.return_value = dict(granted=False, reason="full", remaining_Bps=remaining*1e9)


class LightLimitKnobs(SchedulerHarness):
    def test_light_limit_factor_halves_the_limit(self):
        gate = self.gate(light_limit_factor=.5)
        self.add("heavy", 15, heavy=True)
        self.add("small", 3)
        self.add("six", 6)
        self.refuse(10)
        self.assertEqual(self.selected(), {"small"})
        self.assertEqual(gate.light_limit_Bps, 3.125e9)

    def test_light_limit_factor_above_one_is_capped_by_the_remaining_budget(self):
        gate = self.gate(light_limit_factor=2.0)
        self.add("heavy", 15, heavy=True)
        self.add("six", 6)
        self.add("eight", 8)
        self.refuse(10)
        self.assertEqual(self.selected(), {"eight"})
        self.assertEqual(gate.light_limit_Bps, 10e9)

    def test_light_pick_smallest_and_earliest(self):
        self.gate(light_pick="smallest")
        self.add("heavy", 15, heavy=True)
        self.add("six", 6)
        self.add("small", 3)
        self.refuse(10)
        self.assertEqual(self.selected(), {"small"})
        self.setUp()
        self.gate(light_pick="earliest")
        self.add("heavy", 15, heavy=True)
        self.add("eight", 8, arrival=1)
        self.add("six", 6, arrival=2)
        self.refuse(10)
        # Arrival order wins even though 8 GB/s does not fit the limit.
        self.assertEqual(self.selected(), {"eight"})


class SnapshotKnobs(SchedulerHarness):
    gate_options = dict(prefill_bandwidth_Bps=25e9)

    @staticmethod
    def reply(version, other):
        return dict(snapshot=dict(version=version, other_active_Bps=int(other*1e9)))

    def test_reserve_and_headroom_factor_shrink_or_extend_the_headroom(self):
        # 7 GB/s remains by the original rule.
        self.gate(headroom_reserve_fraction=.2).update_snapshot(self.reply(1, 18))
        self.add("seven", 7, skipped=True)
        self.add("three", 3)
        self.assertEqual(self.selected(), {"three"})
        self.setUp()
        self.gate(headroom_factor=.5).update_snapshot(self.reply(1, 18))
        self.add("four", 4)
        self.add("three", 3)
        self.assertEqual(self.selected(), {"three"})
        self.setUp()
        self.gate(headroom_factor=1.5).update_snapshot(self.reply(1, 20))
        self.add("seven", 7)
        self.add("three", 3)
        self.assertEqual(self.selected(), {"seven"})

    def test_all_over_pick(self):
        # Nothing fits: the default takes the smallest light request.
        self.gate().update_snapshot(self.reply(1, 24))
        self.add("big", 8, skipped=True)
        self.add("small", 3, arrival=2)
        self.assertEqual(self.selected(), {"small"})
        self.setUp()
        # "native" leaves the order to vLLM: the earlier skipped request stays first.
        self.gate(all_over_pick="native").update_snapshot(self.reply(1, 24))
        self.add("big", 8, skipped=True)
        self.add("small", 3, arrival=2)
        self.assertEqual(self.selected(), {"big"})
        self.setUp()
        # An earlier heavy request is taken before a later smaller light one, unless told otherwise.
        self.gate().update_snapshot(self.reply(1, 24))
        self.add("skipped-heavy", 20, skipped=True, heavy=True)
        self.add("later", 3)
        self.client.control.return_value = dict(granted=False, reason="full", remaining_Bps=1e9, **self.reply(2, 24))
        self.assertEqual(self.selected(), {"later"})   # The heavy is refused, then the light is taken.
        self.assertEqual(self.client.control.call_args.args, ("acquire", "skipped-heavy"))
        self.setUp()
        self.gate(all_over_pick="smallest").update_snapshot(self.reply(1, 24))
        self.add("skipped-heavy", 20, skipped=True, heavy=True)
        self.add("later", 3)
        self.assertEqual(self.selected(), {"later"})
        self.client.control.assert_not_called()

    def test_snapshot_order_pressure_scans_the_lightest_first(self):
        self.gate().update_snapshot(self.reply(1, 19))   # 6 GB/s remains.
        self.add("big", 8)
        self.add("mid", 5)
        self.add("small", 2)
        self.assertEqual(self.selected(), {"mid"})   # Queue order: the first that fits.
        self.setUp()
        self.gate(snapshot_order="pressure").update_snapshot(self.reply(1, 19))
        self.add("big", 8)
        self.add("mid", 5)
        self.add("small", 2)
        self.assertEqual(self.selected(), {"small"})   # Lightest first.


if __name__ == "__main__":
    unittest.main()
