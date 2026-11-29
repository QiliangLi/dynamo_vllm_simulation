"""Stage 0 of docs/新策略自动调优任务说明-20261128.md: baselines, the factory arms, the stress suite,
the noise bands. Replays are faked; nothing here needs WSL."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from tuning import config, daemon as core  # noqa: E402
from tuning import wsl  # noqa: E402
from tuning.store import read_json, write_json  # noqa: E402

W = list(config.WORKLOADS)
SUMMARY = dict(requests=408, workers=4, heavy=0, makespan_s=12.0, worker_finish_s=[12.0] * 4,
               mean_worker_finish_s=12.0, mean_ttft_s=2.0, median_ttft_s=2.0, p95_ttft_s=3.0,
               p99_ttft_s=3.5, max_ttft_s=4.0)


class Stage0Harness(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.daemon = core.Daemon(self.root)
        self.daemon.state = core.initial_state("x")
        self.queued = []
        self.daemon.new_run = self.fake_new_run
        self.available = False
        wsl.heavy_spread_available = lambda: self.available

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def fake_new_run(self, workload, arm, tag, **kwargs):
        self.queued.append((workload, arm, tag, kwargs))
        self.daemon.state["run_seq"] += 1
        run_id = "r%04d" % self.daemon.state["run_seq"]
        # Like the real one: a folder with a spec, and a place in the queue.
        folder = self.root / "runs" / run_id
        folder.mkdir(parents=True)
        strategy = kwargs.get("strategy")
        spec = dict(run_id=run_id, workload=workload, arm=arm, tag=tag, stress=kwargs.get("stress"),
                    remote=dict(workers=kwargs.get("workers", 4), policy=kwargs.get("policy"),
                                strategy=bool(strategy if strategy is not None else (arm == "candidate" or tag == "factory")),
                                timeout_s=kwargs.get("timeout_s", 1500)))
        write_json(folder / "spec.json", spec)
        self.daemon.state["queue"].append(run_id)
        return run_id

    def finish_all(self):
        """Every queued replay finishes well; results are put where collect() looks for them, and the
        queue is empty afterwards as it is once pump_runs has launched and collected everything."""
        for run_id in list(self.daemon.state["queue"]):
            self.daemon.state["queue"].remove(run_id)
            write_json(self.root / "runs" / run_id / "result.json", dict(status="done", summary=dict(SUMMARY), digest={}))
            self.daemon.collect(run_id, read_json(self.root / "runs" / run_id / "result.json"))


class Baseline(Stage0Harness):
    def test_rounds_of_every_workload_follow_each_other_light_and_plain_tfs(self):
        self.daemon.stage0()
        self.assertEqual(len(self.queued), len(W) * (config.BASELINE_LIGHT_RUNS + config.BASELINE_TFS_RUNS))
        self.assertEqual([(q[0], q[1]) for q in self.queued[:4]], [(W[0], "light"), (W[0], "tfs"), (W[1], "light"), (W[1], "tfs")])
        self.assertTrue(all(q[2] == "baseline" for q in self.queued))
        # Asked for once.
        self.daemon.stage0()
        self.assertEqual(len(self.queued), len(W) * (config.BASELINE_LIGHT_RUNS + config.BASELINE_TFS_RUNS))
        self.finish_all()
        self.daemon.stage0()
        self.assertEqual(self.daemon.state["stage0"]["step"], "factory")
        for workload in W:
            self.assertEqual(len(self.daemon.state["baseline"][workload]["light"]["ttft"]), config.BASELINE_LIGHT_RUNS)
            self.assertEqual(len(self.daemon.state["baseline"][workload]["tfs"]["ttft"]), config.BASELINE_TFS_RUNS)

    def test_a_failing_plain_tfs_reference_is_dropped_after_two_failures(self):
        """Plain TFS cannot finish on a workload with more ledger events than the ingress keeps (p625_720
        measured 12264 against 10000). It is a reference only: stop asking for it on that workload."""
        self.daemon.stage0()
        self.assertEqual(len(self.queued), 60)
        def spec_of(run_id):
            return read_json(self.root / "runs" / run_id / "spec.json")
        workload = "synthetic720"
        tfs_runs = [rid for rid in self.daemon.state["queue"] if spec_of(rid)["arm"] == "tfs" and spec_of(rid)["workload"] == workload]
        self.assertEqual(len(tfs_runs), config.BASELINE_TFS_RUNS)
        failed = dict(status="failed", error="RunError: replay exited with 1", summary=None,
                      log_tail="KeyError: 'bef8469b5b014f72997c3a59c56e1148'")
        for run_id in tfs_runs[:2]:
            self.daemon.state["queue"].remove(run_id)
            self.daemon.collect(run_id, failed)
        self.assertIn(workload, self.daemon.state["tfs_unavailable"])
        self.assertIn("KeyError", self.daemon.state["tfs_unavailable"][workload])
        # One replacement after the first failure, none after the second; the other queued rounds of
        # that workload's plain TFS are gone, everything else stays.
        left = [spec_of(rid) for rid in self.daemon.state["queue"]]
        self.assertFalse([s for s in left if s["arm"] == "tfs" and s["workload"] == workload])
        self.assertEqual(len([s for s in left if s["arm"] == "tfs"]), len(W) * config.BASELINE_TFS_RUNS - config.BASELINE_TFS_RUNS)
        self.assertEqual(len([s for s in left if s["arm"] == "light"]), len(W) * config.BASELINE_LIGHT_RUNS)
        # It is not the default arm that failed, so no person is asked for and the streak stays at zero.
        self.assertEqual(self.daemon.state["phase"], "stage0")
        self.assertEqual(self.daemon.state["light_failed_streak"], 0)
        # And the next pass does not queue it again.
        self.daemon.state["stage0"]["queued"] = False
        before = len(self.queued)
        self.daemon.stage0()
        self.assertFalse([q for q in self.queued[before:] if q[1] == "tfs" and q[0] == workload])
        self.assertTrue([q for q in self.queued[before:] if q[1] == "tfs" and q[0] == "408"])


class Factory(Stage0Harness):
    def test_every_factory_arm_is_queued_with_its_own_policy(self):
        self.available = True
        self.daemon.state["stage0"]["step"] = "factory"
        self.daemon.stage0()
        self.assertEqual(sorted(self.daemon.state["capabilities"]), ["bandwidth", "heavy_spread", "snapshot"])
        self.assertEqual(len(self.queued), len(config.FACTORY_ARMS) * config.FACTORY_RUNS * len(W))
        policies = {arm: kwargs["policy"] for workload, arm, tag, kwargs in self.queued}
        self.assertEqual(policies["snapshot-light"], dict(admission=dict(prefill_bandwidth_selection=True, force_light=True)))
        self.assertEqual(policies["spread10"]["launch"], dict(heavy_spread="10"))
        self.assertNotIn("launch", policies["bandwidth"])
        self.assertTrue(all(read_json(self.root / "runs" / rid / "spec.json")["remote"]["strategy"]
                            for rid in self.daemon.state["queue"]))
        # The runs carry the spread as the launch flag of their policy.
        run_id = self.daemon.state["queue"][0]
        self.assertEqual(core.launch_of(read_json(self.root / "runs" / run_id / "spec.json")["remote"]["policy"]), None)
        self.finish_all()
        self.daemon.stage0()
        self.assertEqual(self.daemon.state["factory_missing"], [])
        self.assertEqual(self.daemon.state["stage0"]["step"], "stress")
        self.assertEqual(len(self.daemon.state["factory"]["spread10"]["408"]["ttft"]), config.FACTORY_RUNS)

    def test_arms_the_machine_cannot_run_are_left_out_and_named(self):
        self.daemon.state["stage0"]["step"] = "factory"
        self.daemon.stage0()
        self.assertEqual(len(self.queued), 3 * config.FACTORY_RUNS * len(W))
        self.assertEqual({arm for _, arm, _, _ in self.queued}, {"bandwidth", "snapshot-light", "snapshot-tfs"})
        # bandwidth loses all three of its rounds on 540: each lost one is replaced, twice at most.
        failed = dict(status="failed", error="RunError: replay exited with 1")
        queue = self.daemon.state["queue"]
        lost = [rid for rid in queue if (lambda s: s["arm"] == "bandwidth" and s["workload"] == "540")(
            read_json(self.root / "runs" / rid / "spec.json"))]
        self.assertEqual(len(lost), config.FACTORY_RUNS)
        for run_id in lost:
            queue.remove(run_id)
            self.daemon.collect(run_id, failed)
        self.assertEqual(len(queue), 3 * config.FACTORY_RUNS * len(W) - config.FACTORY_RUNS + 2)   # two replacements, not a third
        self.assertEqual(self.daemon.state["infra_retry"]["factory|bandwidth|540|None"], 3)
        queue[:] = [rid for rid in queue if read_json(self.root / "runs" / rid / "spec.json")["workload"] != "540"
                    or read_json(self.root / "runs" / rid / "spec.json")["arm"] != "bandwidth"]
        self.finish_all()
        self.daemon.stage0()
        missing = {row["arm"]: row["why"] for row in self.daemon.state["factory_missing"]}
        self.assertEqual(sorted(missing), ["bandwidth", "spread10", "spread100", "spread5"])
        self.assertIn("ABC540", missing["bandwidth"])
        self.assertIn("重读分散", missing["spread5"])


class WholeOfStage0(Stage0Harness):
    def run_stage0(self):
        """Call stage0() as the daemon does, finishing every replay it asks for, until phase is run."""
        self.daemon.build_stress = lambda: (True, "STRESS_OK")
        for _ in range(200):
            self.daemon.stage0()
            self.finish_all()
            if self.daemon.state["phase"] == "run":
                return
        self.fail("stage 0 did not finish")

    def test_the_whole_of_stage0_runs_in_order_from_the_initial_state(self):
        """The first real run (2026-11-30) lost its factory reference: the factory step read the baseline
        step's ``queued`` flag, found it set, queued nothing and went on. A test that starts inside a step
        cannot see that; this one walks stage 0 the way the daemon does."""
        self.available = True
        tags = [(q[1], q[2]) for q in self.queued]
        self.run_stage0()
        queued = [(arm, tag) for _, arm, tag, _ in self.queued]
        self.assertEqual(queued[:4], [("light", "baseline"), ("tfs", "baseline"), ("light", "baseline"), ("tfs", "baseline")])
        self.assertEqual(len([x for x in queued if x[1] == "factory"]), len(config.FACTORY_ARMS) * config.FACTORY_RUNS * len(W))
        # Every factory round comes after the last baseline round and before the stress rounds.
        last_baseline = max(i for i, x in enumerate(queued) if x[1] == "baseline")
        first_factory = min(i for i, x in enumerate(queued) if x[1] == "factory")
        last_factory = max(i for i, x in enumerate(queued) if x[1] == "factory")
        first_stress = min(i for i, x in enumerate(queued) if x[1] == "stress_baseline")
        self.assertLess(last_baseline, first_factory)
        self.assertLess(last_factory, first_stress)
        state = self.daemon.state
        self.assertEqual(state["factory_missing"], [])
        for arm in config.FACTORY_ARMS:
            for workload in W:
                self.assertEqual(len(state["factory"][arm][workload]["ttft"]), config.FACTORY_RUNS)
        self.assertEqual(state["gen"], dict(n=0, step="open"))
        self.assertEqual(state["stage0"]["step"], "bounds")
        self.assertTrue(state["noise_bands"])

    def test_stage0_re_entered_returns_to_the_generation_in_progress(self):
        """The factory reference measured late (after a false start): the search goes back to the
        generation it was in, it does not start over."""
        self.queued = []
        state = self.daemon.state
        for workload in W:
            state["baseline"][workload] = dict(light=dict(ttft=[2.0, 2.1], makespan=[10.0, 10.2], runs=[]))
        # The stress suite was measured in the first pass through stage 0.
        state["stress"] = dict(built=True)
        state["stress_asked"] = {name: core.STRESS_BASELINE_RUNS for name in config.STRESS_SPECS}
        for name in config.STRESS_SPECS:
            state["stress_baseline"][name] = dict(light=dict(ttft=[2.0, 2.1, 1.9], makespan=[10.0, 10.1, 9.9], runs=[]))
        state.update(gen=dict(n=1, step="pipeline", llm=["c0002"], param=[], opened=True),
                     candidates={"c0002": dict(id="c0002", kind="llm", status="confirm", gen=1, runs={})})
        state["stage0"] = dict(step="factory", capabilities_checked=True, built=True, ok=True)
        self.run_stage0()
        self.assertEqual(self.daemon.state["phase"], "run")
        self.assertEqual(self.daemon.state["gen"], dict(n=1, step="pipeline", llm=["c0002"], param=[], opened=True))
        self.assertEqual(self.daemon.state["stage0"]["step"], "bounds")
        self.assertEqual({tag for _, _, tag, _ in self.queued}, {"factory"})
        # The new reference is in place: the noise bands now include the factory arms.
        self.assertIn("bandwidth", self.daemon.state["factory"])
        self.assertTrue(any("回到第 1 代" in row["text"] for row in self.daemon.state["alerts"]))


class StressAndBounds(Stage0Harness):
    def test_the_stress_suite_gets_three_light_rounds_then_stage0_closes_with_noise_bands(self):
        calls = []
        self.daemon.build_stress = lambda: (calls.append(1) or True, "STRESS_OK")
        self.daemon.state["stage0"]["step"] = "stress"
        self.daemon.state["stress"] = {}
        for workload in W:
            self.daemon.state["baseline"][workload] = dict(light=dict(ttft=[2.0, 2.1, 1.9], makespan=[10.0, 10.2, 9.8], runs=[]))
        self.daemon.state["factory"]["bandwidth"] = {workload: dict(ttft=[1.8, 1.9, 1.95], makespan=[9.5, 9.6, 9.7], runs=[])
                                                     for workload in W}
        self.daemon.stage0()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(self.queued), len(config.STRESS_SPECS) * core.STRESS_BASELINE_RUNS)
        self.assertEqual({(q[1], q[2]) for q in self.queued}, {("light", "stress_baseline")})
        self.assertEqual(self.queued[0][3]["workers"], 4)
        self.assertEqual([q[3]["workers"] for q in self.queued if q[0] == "workers8_540"], [8] * core.STRESS_BASELINE_RUNS)
        self.finish_all()
        self.daemon.stage0()
        self.assertEqual(self.daemon.state["stage0"]["step"], "bounds")
        self.daemon.stage0()
        self.assertEqual(self.daemon.state["phase"], "run")
        self.assertEqual(self.daemon.state["gen"], dict(n=0, step="open"))
        band = self.daemon.state["noise_bands"]["408"]
        self.assertAlmostEqual(band["ttft"], 0.05)     # light: sd 0.1 over mean 2.0
        self.assertAlmostEqual(band["makespan"], 0.02)  # light: sd 0.2 over mean 10.0
        for name in config.STRESS_SPECS:
            self.assertEqual(len(self.daemon.state["stress_baseline"][name]["light"]["ttft"]), core.STRESS_BASELINE_RUNS)
        self.assertTrue((self.root / "digest" / "params.md").exists())
        self.assertTrue((self.root / "digest" / "factory.md").exists())
        self.assertIn("ABC408", (self.root / "digest" / "baseline.md").read_text(encoding="utf-8"))


class CandidateCollection(unittest.TestCase):
    def collect(self, state_phase, cand):
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            daemon.state["phase"] = state_phase
            daemon.state["candidates"][cand["id"]] = cand
            return daemon, root
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise

    def test_collecting_a_candidate_replay_keeps_the_state_writable(self):
        """The first real candidate replay crashed the daemon: a counter was keyed by a tuple."""
        daemon, root = self.collect("run", dict(id="c0001", kind="llm", gen=1, status="smoke", runs={}, queued={}, fail={}))
        try:
            run_id = daemon.new_run("408", "candidate", "smoke", cand="c0001", gen=1)
            daemon.state["queue"].remove(run_id)
            write_json(root / "runs" / run_id / "result.json", dict(status="done", summary=dict(SUMMARY), digest={}))
            daemon.collect(run_id, read_json(root / "runs" / run_id / "result.json"))
            text = json.dumps(daemon.state)
            self.assertIn('"smoke|408"', text)
            self.assertEqual(len(daemon.state["candidates"]["c0001"]["runs"]["408"]["smoke"]), 1)
            self.assertEqual(daemon.state["runs_by_kind"], dict(llm=1, param=0))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_a_stopped_candidate_says_what_broke(self):
        """The runner only says ``replay exited with 1``; the exception is the last line of its log."""
        daemon, root = self.collect("run", dict(id="c0002", kind="llm", gen=1, status="screen", runs={}, queued={}, fail={}))
        try:
            failed = dict(status="failed", error="RunError: replay exited with 1", summary=None,
                          log_tail="replayed 540: ok=540\nTraceback (most recent call last):\n  File \"/root/tuning-1128/runs/r00066/harness/sim/stack/load_observation.py\", line 85, in with_local_observations\n    rid = aliases[uuid.UUID(match.group()).hex]\nKeyError: '9ee0acf28ccf4bae9dfc651ecb15bc94'\n")
            for _ in range(2):
                run_id = daemon.new_run("540", "candidate", "screen", cand="c0002", gen=1)
                daemon.state["queue"].remove(run_id)
                daemon.collect(run_id, failed)
            # The replacement asked for by the first failure is still queued.
            self.assertEqual(len(daemon.state["queue"]), 1)
            cand = daemon.state["candidates"]["c0002"]
            self.assertIn("540 screen：RunError: replay exited with 1 | load_observation.py:85 with_local_observations: "
                          "KeyError: '9ee0acf28ccf4bae9dfc651ecb15bc94'", cand["run_failed"])
            json.dumps(daemon.state)
        finally:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
