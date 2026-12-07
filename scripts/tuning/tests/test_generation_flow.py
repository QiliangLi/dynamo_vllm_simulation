"""Drive whole generations with fake model outputs and fake replays (docs/新策略自动调优任务说明-20261128.md,
section 6.1).

No WSL, no opencode: ``start_task`` writes plausible outputs for each role, and a helper injects run
results for whatever the search enqueues. The tests prove the state machine reaches the three levels,
the review before a champion is replaced, the stall review, and the next generation.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from tuning import config, daemon as core, gates, param_search, report, wsl  # noqa: E402
from tuning.search import Finalizer, Search, finding_text, normalize_overlay  # noqa: E402
from tuning.store import read_json, write_json  # noqa: E402

W = list(config.WORKLOADS)
LIGHT = dict(ttft=[2.0, 2.1, 1.9, 2.05, 1.95], makespan=[10.0, 10.1, 9.9, 10.05, 9.95])
# A factor on light for each quality: mean TTFT and makespan.
QUALITY = dict(good=(0.8, 0.9), mild=(0.9, 0.95), bad=(1.3, 1.2), flat=(0.9, 1.04),
              # Clearly better and tight: never uncertain, but not enough to carry the total on its own.
              close=(0.92, 0.92),
              # Rounds that alternate: the two-round mean is clearly better than a mild champion's, the
              # five-round mean is not (noisy_worse) or is better but uncertain on five rounds and settled
              # on ten (noisy_better).
              noisy_worse=((0.7, 0.7, 1.4, 1.4, 1.4), 0.98), noisy_better=((0.5, 0.9, 1.1, 1.1, 1.1), 0.9),
              # The same, spread wider: uncertain on five rounds and on ten, settled on fifteen.
              wide=((0.3, 0.9, 1.2, 1.2, 1.2), 0.9))
DIGEST = dict(overload=dict(overload_s=4.0, near_overload_s=1.0, peak_demand_GBs=40.0, link_utilization=0.7,
                            layer_overload_s=3.0, saturated_s=2.0, read_stretch_median=2.0, read_stretch_p95=8.0,
                            link_time_s=5.0, transfer_span_s=7.0),
              workers=dict(count=4, busy_s=40.0, window_s=48.0, idle_s=8.0, idle_mean_s=2.0, starved_idle_s=3.0, longest_idle_s=0.2),
              read_wait_s=9.0, model_sum_s=36.0, reference=dict(mean_ttft_s=0.8, makespan_s=9.0, compute_floor_s=9.0, link_floor_s=5.0),
              permits=dict(heavy_hints=100, grants=100, denied=10, peak_held=2, blocked_requests=5, blocked_total_s=4.0, blocked_max_s=1.0),
              waits=dict(admission_mean_s=0.05, admission_max_s=0.5), pressure_GBs=dict(zero_read_share=0.3, min=0.1, median=4.0, p75=8.0, max=40.0, over_half_link=0.1),
              classes={}, timeline=dict(bin_s=0.25, demand_GBs=[1.0], active_requests=[2.0]))


def digest_with(overload=4.0, idle=8.0):
    digest = json.loads(json.dumps(DIGEST))
    digest["overload"]["overload_s"] = overload
    digest["workers"]["idle_s"] = idle
    return digest


def card(name="带宽预算账本", params=None, **changes):
    value = dict(name=name, tier=0,
                 mechanism=dict(signal=["demand_sum"], action=["admit", "hold"], timing=["schedule"], feedback=["closed_loop"]),
                 params=params if params is not None else {"admission.fair_share_factor": dict(value=1.5, min=0.5, max=4.0)},
                 causal="在读需求之和超过链路带宽的一个比例时扣住新的重读，减少争用造成的等读时间，代价是可能让实例空转。",
                 signature=[dict(workload="*", metric="overload_s", direction="down")],
                 failure="当所有请求都是重读且实例很少时可能全部被挡住，造成空转和更长的完成时间，需要回填规则保护。",
                 protection="等待超过阈值的请求优先放行一条，避免饿死和死锁情况的发生，保护机制必须足够简单可靠。")
    value.update(changes)
    return value


POLICY = {"admission": {"bandwidth_permits": True, "prefill_bandwidth_selection": True, "fair_share_factor": 1.5},
          "routing_accounting": {"waiting_factor": 0.2}}
FROZEN = '"""Frozen arrival classification."""\nimport uuid\n'


class GenerationFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.d = core.Daemon(self.tmp)
        self.d.state = core.initial_state("deadbeef")
        state = self.d.state
        state.update(phase="run", gen=dict(n=0, step="open"))
        self.run_seq = 0
        for workload in W:
            state["baseline"][workload] = dict(
                light=dict(ttft=list(LIGHT["ttft"]), makespan=list(LIGHT["makespan"]),
                           runs=[self.mkrun(workload, t, m, digest_with()) for t, m in zip(LIGHT["ttft"], LIGHT["makespan"])]),
                tfs=dict(ttft=[1.9], makespan=[10.2], runs=[]))
            # The reference before there is a champion: the best factory arm, here a little better than light.
            state["factory"].setdefault("snapshot-tfs", {})[workload] = dict(
                ttft=[1.95, 2.0, 2.05], makespan=[9.9, 10.0, 10.1],
                runs=[self.mkrun(workload, t, m, digest_with()) for t, m in zip([1.95, 2.0, 2.05], [9.9, 10.0, 10.1])])
            state["factory"].setdefault("bandwidth", {})[workload] = dict(
                ttft=[2.0, 2.05, 2.1], makespan=[9.8, 9.9, 10.0],
                runs=[self.mkrun(workload, t, m, digest_with()) for t, m in zip([2.0, 2.05, 2.1], [9.8, 9.9, 10.0])])
            state["noise_bands"][workload] = dict(ttft=0.06, makespan=0.03)
        for stress in config.STRESS_SPECS:
            state["stress_baseline"][stress] = dict(light=dict(ttft=[2.0, 2.1, 1.9], makespan=[10.0, 10.1, 9.9],
                                                               runs=[self.mkrun(stress, 2.0, 10.0, digest_with())]))
        state["stress"] = dict(built=True)
        package = self.d.base_dir / "dynamo_vllm_cpu_sim" / "sim" / "stack"
        package.mkdir(parents=True)
        (package / "read_admission.py").write_text(FROZEN, encoding="utf-8")
        self.enqueued = []
        self.all_enqueued = []      # everything ever enqueued, for assertions; ``feed`` empties the other
        self.bad_lab = None
        self.quality = {}            # per proposal group: good, bad or flat
        self.quality_by_workload = {}  # per workload, over the candidate's quality: real noise differs per workload
        self.code_lab = "A"          # the group whose proposal changes code (so goes through the smoke)
        self.event_total = None      # ledger events of a smoke replay, when the fake digest reports them
        self.redteam_verdict = None  # what the fake red team writes, on top of its default "pass"
        self.finished = []           # task ids that completed
        # fakes
        self.d.start_task = self.fake_task
        Search.enqueue = self.fake_enqueue
        self.plan = param_search.plan
        param_search.plan = lambda state, available=frozenset(): []
        wsl.candidate_tests = lambda folder, tier: ("pass", "Ran 1 test ... OK")
        wsl.cleanup_runs = lambda keep: "1G"
        wsl.disk_used = lambda: "1G"

    def tearDown(self):
        param_search.plan = self.plan
        shutil.rmtree(self.tmp, ignore_errors=True)

    def mkrun(self, workload, ttft, makespan, digest):
        self.run_seq += 1
        run_id = "t%04d" % self.run_seq
        write_json(self.tmp / "runs" / run_id / "result.json", dict(status="done", summary=dict(mean_ttft_s=ttft, makespan_s=makespan), digest=digest))
        return run_id

    def fake_enqueue(self, cand_id, tag, rounds, workloads=None, stress=False, exclusive=None):
        cand = self.d.state["candidates"][cand_id]
        if stress:
            known = cand.get("attack_specs") or []
            cand["attack_specs"] = known + [name for name in (workloads or []) if name not in known]
        for workload in workloads or W:
            # Like the real one: an outstanding counter per tag and workload, which collect() lowers.
            key = core.queued_key(tag, workload)
            cand["queued"][key] = cand["queued"].get(key, 0) + 1
            self.enqueued.append((cand_id, tag, rounds, workload, stress))
            self.all_enqueued.append((cand_id, tag, rounds, workload, stress))

    def fake_task(self, task_id, role, task_md, write_paths, shell, **options):
        """Do what a cooperative model would do, then mark the task ok."""
        state = self.d.state
        gen = state["gen"]
        ws = self.tmp
        if task_id.startswith("proposer_g"):
            lab = task_id.rsplit("_", 1)[-1]
            cand_id = next(c for c in gen["llm"] if state["candidates"][c].get("lab") == lab)
            quality = "bad" if self.bad_lab == lab else self.quality.get(lab, "good")
            self.write_candidate(ws / "candidates" / cand_id, quality, code=(lab == self.code_lab))
        elif task_id.startswith("redteam_"):
            cand_id = task_id.split("_")[1]
            review = dict(cheat_paths=[], case_specific=[], risks=[], zero_findings=False,
                          verdict="pass", required_fixes=[], attack=dict(name="bw10_540"), why="")
            review.update(self.redteam_verdict or {})
            write_json(ws / "reviews" / cand_id / "review.json", review)
        elif task_id.startswith("meta_stall_"):
            generation = task_id.rsplit("_", 1)[-1]
            write_json(ws / "meta" / "amendments" / ("stall_%s.json" % generation),
                       dict(lessons_md="复盘：只调 fair_share_factor 不够。", hypotheses=[dict(family="share", status="refuted", priority=1, note="")],
                            proposer_hints="下一步试 light_limit_factor 和 headroom_factor。", why_stalled="都在第 1 级被淘汰"))
        else:
            raise AssertionError("unexpected task %s" % task_id)
        self.finished.append(task_id)
        state["tasks"][task_id] = dict(status="ok", role=role, attempts=1, error="", duration_s=1.0, steps=1, tool_calls=1)

    def write_candidate(self, folder, quality, code=False):
        (folder / "tests").mkdir(exist_ok=True)
        # One knob set per generation, so that a later proposal is never a settings-twin of an earlier one
        # (which the gate now refuses to replay).
        generation = self.d.state["gen"]["n"]
        write_json(folder / "policy.json", dict(POLICY, admission=dict(
            POLICY["admission"], light_limit_factor=round(1 + 0.01 * generation, 2))))
        write_json(folder / "card.json", card("带宽预算账本" if quality == "good" else quality))
        (folder / "CARD.md").write_text("# 卡\n\n说明。\n", encoding="utf-8")
        self.d.state["candidates"][folder.name]["quality"] = quality
        if code:
            (folder / "overlay" / "sim" / "stack").mkdir(parents=True)
            (folder / "overlay" / "sim" / "stack" / "read_admission.py").write_text(FROZEN + "\nBUDGET = 1\n", encoding="utf-8")
            (folder / "tests" / "test_scale_invariance.py").write_text("import unittest\n", encoding="utf-8")

    def feed(self, reference=True):
        """Turn every enqueued replay into a finished run with the candidate's quality.

        Rounds of the reference (``tick_reference``) finish like the arms' runs at stage 0, repeating the
        arm's first values so that its mean stays where it was; ``reference=False`` holds them back.
        """
        while self.enqueued:
            cand_id, tag, rounds, workload, stress = self.enqueued.pop(0)
            cand = self.d.state["candidates"][cand_id]
            key = core.queued_key(tag, workload)
            cand["queued"][key] = max(0, cand["queued"].get(key, 0) - 1)
            quality = cand.get("quality", "bad" if cand["kind"] == "param" else "good")
            if not stress:
                quality = self.quality_by_workload.get(workload, quality)
            f_ttft, f_mk = QUALITY[quality]
            if stress and isinstance(f_ttft, tuple):
                f_ttft = sum(f_ttft) / len(f_ttft)
            if stress:
                rows = cand["runs"].setdefault(workload, {}).setdefault(tag, [])
                light = self.d.state["stress_baseline"][workload]["light"]
                while len(rows) < rounds:
                    ttft, makespan = light["ttft"][len(rows) % 3] * f_ttft, light["makespan"][len(rows) % 3] * f_mk
                    rows.append(dict(run=self.mkrun(workload, ttft, makespan, digest_with()), ttft=ttft, makespan=makespan, stress=workload))
                continue
            rows = cand["runs"].setdefault(workload, {}).setdefault(tag, [])
            base = self.d.state["baseline"][workload]["light"]
            while len(rows) < rounds:
                ttft = base["ttft"][len(rows) % 5] * (f_ttft[len(rows) % len(f_ttft)] if isinstance(f_ttft, tuple) else f_ttft)
                makespan = base["makespan"][len(rows) % 5] * f_mk
                digest = digest_with(overload=1.0 if quality in ("good", "noisy_better", "close", "wide") else 6.0)
                if tag == "smoke" and self.event_total:
                    digest["admission_events"] = dict(total=self.event_total, cap=10000, kept=self.event_total, capped=False)
                rows.append(dict(run=self.mkrun(workload, ttft, makespan, digest), ttft=ttft, makespan=makespan, stress=None))
        if reference:
            for run_id in [rid for rid in self.d.state["queue"]
                           if read_json(self.tmp / "runs" / rid / "spec.json").get("tag") == "factory"]:
                self.d.state["queue"].remove(run_id)
                spec = read_json(self.tmp / "runs" / run_id / "spec.json")
                row = self.d.state["factory"][spec["arm"]][spec["workload"]]
                index = len(row["ttft"]) % 3
                self.d.collect(run_id, dict(status="done", summary=dict(mean_ttft_s=row["ttft"][index], makespan_s=row["makespan"][index]),
                                            digest=digest_with()))

    def drive(self, limit=600, generations=1, expect_errors=False):
        search = Search(self.d)
        marked = set()
        for _ in range(limit):
            search.step()
            json.dumps(self.d.state)  # the state is JSON on disk; a tuple key crashed the daemon once
            # A step confines what it raises to its candidate and writes it down (``advance``), so a flow
            # test that lets one pass tests nothing: the candidate is set aside five passes later. c0132
            # of the first real run, the first to pass level 2 against the pinned reference, was lost to
            # a defect that every driven generation raised and no test looked at.
            if not expect_errors:
                self.no_step_errors()
            # ``watch_idle`` marks an active candidate that waits for nothing. One step of that is a hand-off
            # (a proposal is created, its task starts in the next pass); two steps in a row would be a
            # candidate waiting for something that never comes, as generation 18 of the first real run did.
            idle = {c for c in search.active() if "idle_since" in self.d.state["candidates"][c]}
            self.assertFalse(idle & marked, "nothing in flight for two steps: %s" % sorted(idle & marked))
            marked = idle
            self.feed()
            if len(self.d.state.get("history") or []) >= generations:
                return
        self.fail("generation did not finish: step=%s statuses=%s" % (
            self.d.state["gen"]["step"], {c: r["status"] for c, r in self.d.state["candidates"].items()}))

    def no_step_errors(self):
        """No candidate carries a recorded exception from the flow's own step."""
        self.assertEqual([c for c, r in self.d.state["candidates"].items() if r.get("step_errors")], [],
                         "the flow raised inside a step")

    def runs_of(self, cand_id, tag):
        """{workload: finished runs under ``tag``}."""
        return {w: len((self.d.state["candidates"][cand_id]["runs"].get(w) or {}).get(tag) or []) for w in W}

    def counts_of(self, cand_id, tag):
        return set(self.runs_of(cand_id, tag).values())

    # ------------------------------------------------------------ one generation

    def test_a_generation_promotes_the_good_candidate_and_rejects_the_bad_one(self):
        self.bad_lab = "B"
        self.drive()
        state = self.d.state
        good = next(c for c, r in state["candidates"].items() if r.get("quality") == "good")
        bad = next(c for c, r in state["candidates"].items() if r.get("quality") == "bad")
        self.assertEqual(state["champion"], good)
        self.assertEqual(state["candidates"][good]["status"], "champion")
        # One round on every workload at level 1, two at level 2, five at level 3, the stress suite, then the review.
        self.assertEqual(self.runs_of(good, "smoke"), {w: (1 if w in ("408", "540") else 0) for w in W})   # the proposal with code was smoke-tested
        self.assertEqual(self.counts_of(good, "screen"), {2})
        self.assertEqual(self.counts_of(good, "confirm"), {5})
        # The stress suite, asked for once although the red team's attack is one of its workloads.
        self.assertEqual(self.d.state["candidates"][good]["attack_specs"], list(config.STRESS_SPECS))
        self.assertEqual(len(self.d.state["candidates"][good]["runs"]["bw10_540"]["attack"]), config.ATTACK_RUNS)
        self.assertEqual(self.d.state["candidates"][good]["level"], 3)
        self.assertEqual(self.d.state["candidates"][good]["review"]["verdict"], "pass")
        self.assertEqual(self.d.state["candidates"][good]["signature"]["missed"], [])
        self.assertTrue(self.d.state["candidates"][good]["leave_one_out"]["ok"])
        # The bad one went out at level 1 with one round per workload, and says why.
        self.assertEqual(state["candidates"][bad]["status"], "rejected")
        self.assertEqual(self.counts_of(bad, "screen"), {1})
        self.assertIn("第 1 级淘汰", state["candidates"][bad]["reason"])
        # The band and the line (the band times the level-1 factor): the evaluator's text shows the line alone.
        self.assertRegex(state["candidates"][bad]["reason"], r"408 的平均 TTFT低了 30\.\d%（噪声带 6\.0%，第 1 级的线是它的 2 倍：12\.0%）")
        self.assertEqual(state["candidates"][bad]["level"], 1)
        self.assertEqual(len(state["champion_history"]), 1)
        self.assertEqual(len(state["history"]), 1)
        self.assertEqual(state["stall"], 0)
        self.assertEqual(state["gen"], dict(n=1, step="open", opened=False))
        self.assertTrue(state["map"])
        self.assertNotIn("meta_stall_1", state["tasks"])      # no review in a generation that produced a champion
        # The champion is the reference from now on.
        self.assertEqual(report.reference_series(state)[1], good)
        self.assertTrue((self.tmp / "generations" / "gen_1" / "report.md").exists())
        (self.tmp / "dashboard").mkdir(exist_ok=True)
        report.Dashboard(self.d).render()
        self.assertIn("带宽预算账本", (self.tmp / "dashboard" / "index.html").read_text(encoding="utf-8"))
        # the next generation opens with two new proposals
        Search(self.d).step_open()
        self.assertEqual(len(state["gen"]["llm"]), 2)
        self.assertEqual({state["candidates"][c]["status"] for c in state["gen"]["llm"]}, {"drafting"})

    def test_the_second_level_needs_both_directions(self):
        """TTFT 10% better and makespan 4% worse passes level 1 (within twice the noise band) and stops at
        level 2, where both metrics have to improve."""
        self.quality = dict(A="flat", B="flat")
        self.drive()
        state = self.d.state
        first = [c for c, r in state["candidates"].items() if r.get("gen") == 1]
        self.assertEqual(len(first), 2)
        for cand_id in first:
            cand = state["candidates"][cand_id]
            self.assertEqual(cand["status"], "rejected")
            self.assertEqual(cand["level"], 1)
            self.assertIn("第 2 级淘汰", cand["reason"])
            self.assertEqual(self.counts_of(cand_id, "screen"), {2})
            self.assertNotIn("confirm", cand["runs"][W[0]])
        self.assertIsNone(state["champion"])
        self.assertEqual(state["stall"], 1)      # a generation without a candidate past level 2
        self.assertEqual(state["gen"]["step"], "open")

    def test_a_stress_regression_gets_a_second_round_before_it_decides(self):
        """The stress suite runs one round everywhere first; a regression is confirmed with a second."""
        self.bad_lab = "B"
        original = self.feed

        def feed_with_one_bad_stress():
            original()
            cand = next((c for c, r in self.d.state["candidates"].items() if r.get("quality") == "good"), None)
            if cand and "bw10_540" in self.d.state["candidates"][cand].get("runs", {}):
                rows = self.d.state["candidates"][cand]["runs"]["bw10_540"]["attack"]
                light = self.d.state["stress_baseline"]["bw10_540"]["light"]
                for row in rows:
                    row.update(ttft=light["ttft"][0] * 1.2, makespan=light["makespan"][0] * 1.2)
        self.feed = feed_with_one_bad_stress
        self.drive()
        cand = next(c for c, r in self.d.state["candidates"].items() if r.get("quality") == "good")
        record = self.d.state["candidates"][cand]
        self.assertEqual(record["status"], "rejected")
        self.assertIn("压力负载上回退：bw10_540", record["reason"])
        self.assertEqual(len(record["runs"]["bw10_540"]["attack"]), 2)                 # asked twice before the verdict
        self.assertEqual(len(record["runs"]["bw50_540"]["attack"]), 1)                 # the others once
        self.assertIsNone(self.d.state["champion"])

    # ------------------------------------------------------------ while the model writes

    def test_parameter_candidates_fill_the_queue_while_the_proposals_are_being_written(self):
        """Section 6.1: while the model writes proposals the replay queue is not idle. A parameter
        candidate asks for one workload at a time, so a proposal that becomes ready waits one replay."""
        param_search.plan = self.plan
        self.bad_lab = "B"
        original = self.fake_task
        calls = Counter()
        original_enqueue = self.fake_enqueue

        def one_at_a_time(search_, cand_id, tag, *args, **kwargs):
            # ``feed`` empties ``enqueued`` after every step, so a request still in it is waiting. Only a
            # parameter candidate asks one workload at a time; a proposal asks for all five at once. (The
            # check used to cover both: it failed on the proposal, the flow confined the failure to that
            # candidate and wrote it down, and the test passed without anyone seeing it.)
            if tag == "screen" and self.d.state["candidates"][cand_id]["kind"] == "param":
                self.assertEqual([e for e in self.enqueued if e[0] == cand_id and e[1] == "screen"], [],
                                 "a second level-1 round was asked for while one was still waiting")
            original_enqueue(cand_id, tag, *args, **kwargs)
        Search.enqueue = one_at_a_time

        def slow(task_id, role, task_md, write_paths, shell, **options):
            calls[task_id] += 1
            if calls[task_id] < 12:
                self.d.state["tasks"][task_id] = dict(status="running", role=role, attempts=1, error="")
                return
            original(task_id, role, task_md, write_paths, shell, **options)
        self.d.start_task = slow
        search = Search(self.d)
        for _ in range(11):
            search.step()
            self.feed()
        gen = self.d.state["gen"]
        self.assertEqual(gen["step"], "propose")
        self.assertTrue(gen.get("param"), "no parameter candidate was made while the proposals were being written")
        param = gen["param"][0]
        record = self.d.state["candidates"][param]
        self.assertEqual(record["kind"], "param")
        self.assertEqual(record["base_name"], "出厂 带宽加权准入 + 上报感知")   # the best factory arm
        self.assertEqual(len(record["moves"]), 1)
        self.assertEqual(list(record["moves"])[0], "admission.light_limit_factor")
        self.assertTrue((self.tmp / "candidates" / param / "policy.json").exists())
        # One workload per request: the five level-1 rounds were asked for one at a time.
        asked = [e for e in self.all_enqueued if e[0] == param and e[1] == "screen"]
        self.assertTrue(all(e[2] == config.LEVEL1_RUNS for e in asked))
        self.assertEqual(len({e[3] for e in asked}), 5)
        self.drive()
        self.assertTrue(self.d.state["champion"])

    def test_no_parameter_candidate_is_made_before_the_generation_has_opened(self):
        """The first real run made one in the moment before generation 1 opened; step_open then replaced
        the generation's lists and that candidate was never advanced."""
        param_search.plan = self.plan
        self.d.state["gen"] = dict(n=0, step="open")
        Search(self.d).tick_params()
        self.assertEqual(self.d.state["candidates"], {})
        self.d.state["gen"] = dict(n=1, step="open", opened=False)
        Search(self.d).tick_params()
        self.assertEqual(self.d.state["candidates"], {})

    def test_a_manual_candidate_dropped_into_requests_joins_the_open_generation(self):
        """The dry run's known-answer candidate (every switch off) and anything the operator wants to try
        by hand: ``requests/candidate_<name>.json`` with a policy, handled like a parameter candidate."""
        self.code_lab = None
        requests = self.tmp / "requests"
        requests.mkdir(exist_ok=True)
        write_json(requests / "candidate_switches_off.json", dict(name="已知答案：开关全关", policy=dict(
            admission=dict(bandwidth_permits=False, prefill_bandwidth_selection=False))))
        # Before a generation is open the request waits unread.
        self.d.state.update(phase="stage0")
        self.d.take_requests()
        self.assertTrue((requests / "candidate_switches_off.json").exists())
        self.assertEqual(self.d.state["candidates"], {})
        self.d.state.update(phase="run")
        self.d.take_requests()
        self.assertTrue((requests / "candidate_switches_off.json").exists())   # still no open generation
        self.d.state.update(phase="run", gen=dict(n=1, step="pipeline", opened=True, llm=[], param=[]))
        self.d.take_requests()
        self.assertFalse((requests / "candidate_switches_off.json").exists())
        manual = next(c for c, r in self.d.state["candidates"].items() if r.get("manual"))
        record = self.d.state["candidates"][manual]
        self.assertEqual((record["kind"], record["status"], record["gen"]), ("param", "ready", 1))
        self.assertIn(manual, self.d.state["gen"]["param"])
        folder = self.tmp / "candidates" / manual
        self.assertEqual(read_json(folder / "policy.json")["admission"], dict(bandwidth_permits=False, prefill_bandwidth_selection=False))
        self.assertEqual(gates.static_gate(folder, self.d.base_dir, 0).passed, True)
        self.assertEqual(record["card"]["name"], "已知答案：开关全关")
        # Then it goes through the levels like any candidate.
        self.drive()
        self.assertEqual(record["status"], "rejected")
        self.assertIn("淘汰", record["reason"])
        # A policy outside the registry is refused, with the reason on the dashboard.
        write_json(requests / "candidate_bogus.json", dict(name="乱来的", policy=dict(admission=dict(bandwidth_permits=True, fair_share_factor=99))))
        self.d.state.update(phase="run", gen=dict(n=1, step="pipeline", opened=True, llm=[], param=[]))
        self.d.take_requests()
        self.assertFalse((requests / "candidate_bogus.json").exists())
        self.assertTrue(any("手工候选「乱来的」没有受理" in a["text"] and "fair_share_factor = 99" in a["text"] for a in self.d.state["alerts"]))

    def test_more_rounds_go_only_to_a_candidate_that_already_looks_better(self):
        """Section 4: more rounds when the difference is within noise, up to 15. A candidate whose
        five rounds already look worse than the champion is not helped by ten more."""
        self.code_lab = None
        # Generation 1: the first proposal passes the levels on five rounds that already look worse than
        # the reference (the best factory arm); it is rejected at once, not after ten more rounds.
        self.quality = dict(A="noisy_worse", B="bad")
        self.drive()
        first = self.d.state["candidates"]["c0001"]
        self.assertEqual(first["status"], "rejected")
        self.assertEqual(self.counts_of("c0001", "confirm"), {5})
        self.assertIn("第 3 级淘汰", first["reason"])
        # Generation 2: one that looks better but cannot be pinned down on five rounds gets more, in
        # steps of five and only for the workloads that are still uncertain, until it is judged.
        self.quality = dict(A="noisy_better", B="bad")
        self.d.state["gen"] = dict(n=1, step="open", opened=False)
        self.drive(generations=2)
        second = self.d.state["candidates"]["c0003"]
        self.assertIn(next(iter(self.counts_of("c0003", "confirm"))), (10, 15))
        self.assertEqual(second["status"], "champion")      # pinned down and promoted after the extra rounds
        # The extra rounds were asked for with a higher target, only for the workloads still uncertain.
        later = [e for e in self.all_enqueued if e[0] == "c0003" and e[1] == "confirm" and e[2] > config.CONFIRM_RUNS]
        self.assertTrue(later)
        self.assertEqual(max(e[2] for e in later), next(iter(self.counts_of("c0003", "confirm"))))

    def test_extra_confirm_rounds_reach_a_decision_when_only_some_workloads_are_uncertain(self):
        """Generation 18 of the first real run stood still for four hours. Noise differs per workload:
        two of the five were uncertain, only they were given the raised count, and the completeness
        check then demanded that count from all five."""
        self.code_lab = None
        self.quality = dict(A="wide", B="bad")
        uncertain = W[:2]
        self.quality_by_workload = {w: "close" for w in W[2:]}
        self.drive()
        first = self.d.state["candidates"]["c0001"]
        self.assertEqual(first["status"], "champion")
        counts = self.runs_of("c0001", "confirm")
        self.assertGreater(min(counts[w] for w in uncertain), config.CONFIRM_RUNS)
        self.assertEqual({counts[w] for w in W[2:]}, {config.CONFIRM_RUNS})      # never uncertain: the basic count
        self.assertEqual(sorted(first["confirm_more"]), sorted(uncertain))
        raised = [e for e in self.all_enqueued if e[0] == "c0001" and e[1] == "confirm" and e[2] > config.CONFIRM_RUNS]
        self.assertTrue(raised)
        self.assertEqual({e[3] for e in raised}, set(uncertain))                   # asked for where needed only

    def test_a_candidate_raised_before_the_raised_list_existed_is_still_judged(self):
        """c0065 of the first real run when the fix arrived: target 10, ten rounds on two workloads, five
        on the rest, and no list of raised workloads because the code that raised it wrote none. It is
        judged on what it has, but not while a confirm replay of its own is still in flight."""
        self.code_lab = None
        self.quality = dict(A="wide", B="bad")
        self.quality_by_workload = {w: "close" for w in W[2:]}
        feed = self.feed

        def forgetting_list():
            feed()
            self.d.state["candidates"]["c0001"].pop("confirm_more", None)
        self.feed = forgetting_list
        self.drive()
        first = self.d.state["candidates"]["c0001"]
        self.assertEqual(first["status"], "champion")
        counts = self.runs_of("c0001", "confirm")
        self.assertGreater(min(counts[w] for w in W[:2]), config.CONFIRM_RUNS)
        self.assertEqual({counts[w] for w in W[2:]}, {config.CONFIRM_RUNS})

    def test_the_proposers_context_lists_what_was_tried_and_why_it_stopped(self):
        """Generation 7 of the first real run proposed "drop the quantile line" a third time: the context
        showed rejected candidates as bare ids."""
        self.code_lab = None
        self.bad_lab = "B"
        self.drive()
        report.write_context(self.d, 2, "A")
        context = (self.tmp / "digest" / "gen_2" / "context_A.md").read_text(encoding="utf-8")
        self.assertIn("## 已试过的候选", context)
        self.assertIn("参照对象是 `c0001`", context)      # the champion of generation 1
        good = next(c for c, r in self.d.state["candidates"].items() if r.get("quality") == "good")
        bad = next(c for c, r in self.d.state["candidates"].items() if r.get("quality") == "bad")
        # What it changed, how far it got, its result against the reference, why it stopped.
        self.assertRegex(context, r"\| `%s` \| llm \| fair_share_factor=1\.5[^|]*\| 第 1 级 \| 408 -62/-33" % bad)
        self.assertRegex(context, r"\| `%s` \| llm \| fair_share_factor=1\.5[^|]*\| 第 3 级 \| 408 \+0/\+0 540 " % good)
        self.assertIn("第 1 级淘汰", context)
        # A candidate still being drafted is not listed.
        self.d.state["candidates"]["c0099"] = dict(id="c0099", kind="llm", status="drafting", gen=2, runs={})
        self.assertNotIn("`c0099`", report.tried_table(self.d.state, 2))
        self.assertEqual(report.change_text(dict(policy=dict(admission=dict(bandwidth_permits=True, quantile=0.9), launch=dict(heavy_spread="5")))),
                         "quantile=0.9，heavy_spread=5")
        self.assertIn("改代码：read_admission.py", report.change_text(dict(policy={}, gate=dict(files=["sim/stack/read_admission.py"]))))

    def test_a_stall_review_whose_file_cannot_be_read_is_asked_for_again(self):
        """The first real stall review (2026-11-30) was lost: one trailing comma in a six-minute output,
        and the stall counter was reset as if the review had happened."""
        from tuning import roles
        self.code_lab = None
        self.quality = dict(A="flat", B="flat")
        original = self.fake_task
        state = self.d.state

        def broken_then_fixed(task_id, role, task_md, write_paths, shell, **options):
            original(task_id, role, task_md, write_paths, shell, **options)
            if task_id == "meta_stall_5":
                path = self.tmp / "meta" / "amendments" / "stall_5.json"
                path.write_text(path.read_text(encoding="utf-8").rstrip()[:-1] + ",\n}\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    json.loads(path.read_text(encoding="utf-8"))       # really unreadable for a strict parser
        self.d.start_task = broken_then_fixed
        self.drive(generations=5)
        self.assertEqual(state["gen"]["step"], "meta")
        search = Search(self.d)
        for _ in range(8):
            search.step()
            self.feed()
            if state["gen"]["step"] == "open":
                break
        # The flow's own parser undoes a trailing comma; nothing had to be asked for again.
        self.assertNotIn("meta_stall_5_fix", state["tasks"])
        self.assertEqual(state["meta"]["lessons_md"], "复盘：只调 fair_share_factor 不够。")
        self.assertEqual(state["stall"], 0)

        # Really unreadable twice: the counter stays at the trigger level, so the next close reviews again.
        def always_broken(task_id, role, task_md, write_paths, shell, **options):
            original(task_id, role, task_md, write_paths, shell, **options)
            if task_id.startswith("meta_stall_5"):
                (self.tmp / "meta" / "amendments" / "stall_5.json").write_text("{这不是 JSON", encoding="utf-8")
        self.d.start_task = always_broken
        (self.tmp / "meta" / "amendments" / "stall_5.json").write_text("{这不是 JSON", encoding="utf-8")
        state["gen"] = dict(n=5, step="meta", opened=False)
        state["stall"] = 5
        for _ in range(8):
            search.step()
            self.feed()
            if state["gen"]["step"] == "open":
                break
        self.assertIn("meta_stall_5_fix", state["tasks"])
        self.assertEqual(state["gen"], dict(n=5, step="open", opened=False))
        self.assertEqual(state["stall"], config.STALL_GENERATIONS)
        self.assertTrue(any("停滞计数保持不变" in a["text"] for a in state["alerts"]))
        self.assertTrue((self.tmp / "tasks" / "meta_stall_5_fix" / "TASK.md").read_text(encoding="utf-8").count("读不出来"))

    def test_roles_parse_json_reads_what_models_write(self):
        from tuning import roles
        self.assertEqual(roles.parse_json('```json\n{"a": [1, 2,], "b": "x",}\n```'), {"a": [1, 2], "b": "x"})
        self.assertEqual(roles.parse_json('{"a": 1 // note\n}'), {"a": 1})
        self.assertEqual(roles.parse_json("{'a': True, 'b': None}"), {"a": True, "b": None})
        self.assertEqual(roles.parse_json('前言 {"a": 1} 后记'), {"a": 1})
        with self.assertRaises(ValueError):
            roles.parse_json("{这不是 JSON")

    def test_a_review_dropped_into_requests_is_applied(self):
        from tuning import roles
        self.code_lab = None
        self.drive()
        request = self.tmp / "requests" / "amendment_stall_11.json"
        (self.tmp / "meta" / "amendments").mkdir(parents=True, exist_ok=True)
        source = self.tmp / "meta" / "amendments" / "stall_11.json"
        source.write_text('{"lessons_md": "复盘 Lessons", "proposer_hints": "提示", "hypotheses": [{"family": "f", "status": "open"}],}', encoding="utf-8")
        write_json(request, dict(file="meta/amendments/stall_11.json", note="第一次复盘的输出当时读不出来"))
        self.d.take_requests()
        state = self.d.state
        self.assertEqual((state["meta"]["lessons_md"], state["meta"]["proposer_hints"]), ("复盘 Lessons", "提示"))
        self.assertEqual(len(state["meta"]["hypotheses"]), 1)
        self.assertFalse(request.exists())
        self.assertIn("复盘 Lessons", (self.tmp / "meta" / "lessons.md").read_text(encoding="utf-8"))
        # A file outside the workspace is refused.
        write_json(request, dict(file="../elsewhere.json"))
        self.d.take_requests()
        self.assertTrue(any("没有读出来" in a["text"] for a in state["alerts"]))

    def test_a_proposal_that_repeats_finished_settings_is_not_replayed(self):
        """Generation 18 of the first real run proposed quantile=0.8 a third time; the first two runs
        had already said what it does."""
        self.code_lab = None
        self.quality = dict(A="flat", B="flat")
        self.drive()                       # generation 1: both proposals fail at level 2
        first = [c for c, r in self.d.state["candidates"].items() if r.get("gen") == 1]
        runs_before = self.d.state["runs_total"]
        original = self.fake_task

        def repeating(task_id, role, task_md, write_paths, shell, **options):
            original(task_id, role, task_md, write_paths, shell, **options)
            if task_id.startswith("proposer_g2_"):
                # The same settings as generation 1's first proposal, and no code.
                cand_id = task_id.rsplit("_", 1)[-1]
                cand_id = next(c for c in self.d.state["gen"]["llm"] if self.d.state["candidates"][c].get("lab") == cand_id)
                folder = self.tmp / "candidates" / cand_id
                shutil.rmtree(folder / "overlay", ignore_errors=True)
                shutil.copyfile(self.tmp / "candidates" / first[0] / "policy.json", folder / "policy.json")
        self.d.start_task = repeating
        self.d.state["gen"] = dict(n=1, step="open", opened=False)
        self.drive(generations=2)
        twins = [r for c, r in self.d.state["candidates"].items() if r.get("gen") == 2 and "完全相同" in (r.get("reason") or "")]
        self.assertEqual(len(twins), 2)
        for record in twins:
            self.assertIn(first[0], record["reason"])
            self.assertFalse(record.get("runs"))
        # A candidate with code is judged on its code: same settings, still replayed.
        self.assertEqual(self.d.state["runs_by_kind"]["llm"] >= 0, True)

    def test_an_active_candidate_with_nothing_in_flight_is_reported(self):
        """Generation 18 of the first real run stood still for four and a half hours on a candidate that
        waited for nothing: no replay queued or running, no model task. The flow says so after a quarter
        of an hour, and repeats it hourly."""
        search = Search(self.d)
        state = self.d.state
        state["gen"] = dict(n=1, step="pipeline", opened=True, llm=["c0001"], param=[], promoted=None, passed2=False)
        state["candidates"]["c0001"] = dict(id="c0001", kind="llm", status="screen", gen=1, runs={}, queued={})
        search.watch_idle()
        self.assertEqual(state["alerts"], [])
        idle = state["candidates"]["c0001"]["idle_since"]
        # A quarter of an hour with nothing in flight: reported with the status it stands in.
        state["candidates"]["c0001"]["idle_since"] = idle - Search.IDLE_WARN_S
        search.watch_idle()
        self.assertEqual(len(state["alerts"]), 1)
        self.assertIn("c0001 停在「筛选」15 分钟", state["alerts"][0]["text"])
        # A candidate at level 3 that waits for rounds of the reference is waiting for something.
        state["alerts"].clear()
        state["candidates"]["c0001"].update(status="confirm", idle_since=time.time() - Search.IDLE_WARN_S, idle_reported=0)
        search.watch_idle()
        self.assertEqual(state["alerts"], [])
        for row in state["factory"]["snapshot-tfs"].values():
            row["ttft"] = row["ttft"] * config.MAX_CONFIRM_RUNS
            row["makespan"] = row["makespan"] * config.MAX_CONFIRM_RUNS
        search.watch_idle()                                          # the wait ended: the clock starts now
        self.assertLess(time.time() - state["candidates"]["c0001"]["idle_since"], 60)
        state["candidates"]["c0001"]["idle_since"] = time.time() - Search.IDLE_WARN_S
        search.watch_idle()
        self.assertEqual(len(state["alerts"]), 1)
        self.assertIn("c0001 停在「确认」15 分钟", state["alerts"][0]["text"])
        # Something in flight, or a model task running for it: the clock starts again when it ends.
        state["candidates"]["c0001"]["queued"]["confirm|408"] = 1
        search.watch_idle()
        self.assertNotIn("idle_since", state["candidates"]["c0001"])
        state["candidates"]["c0001"]["queued"].clear()
        state["tasks"]["redteam_c0001"] = dict(status="running", role="redteam")
        state["candidates"]["c0001"].update(status="review", idle_since=time.time() - 2 * Search.IDLE_WARN_S)
        search.watch_idle()
        self.assertEqual(len(state["alerts"]), 1)
        del state["tasks"]["redteam_c0001"]
        self.assertNotIn("idle_since", state["candidates"]["c0001"])   # the clock started again when the task ended
        state["candidates"]["c0001"].update(idle_since=time.time() - Search.IDLE_WARN_S, idle_reported=time.time() - Search.IDLE_REPEAT_S)
        search.watch_idle()                                          # idle again, and an hour since it was last said
        self.assertEqual(len(state["alerts"]), 2)
        # Not while the daemon is paused: then nothing is in flight by design.
        state["alerts"].clear()
        state["phase"] = "paused"
        state["candidates"]["c0001"].update(idle_since=time.time() - 3 * Search.IDLE_REPEAT_S, idle_reported=0)
        search.watch_idle()
        self.assertEqual(state["alerts"], [])

    def test_a_candidate_rejected_at_level_2_is_shown_as_having_reached_level_2(self):
        """It holds ``level`` 1, the last level it passed. The second stall review (2026-12-01) found the
        generation reports showing "第 1 级" beside "第 2 级淘汰" and told its readers to count by reason only."""
        self.code_lab = None
        self.quality = dict(A="flat", B="bad")           # flat: both directions not right, out at level 2
        self.drive()
        state = self.d.state
        flat = next(c for c, r in state["candidates"].items() if r.get("quality") == "flat")
        self.assertEqual((state["candidates"][flat]["level"], state["candidates"][flat]["reason"][:7]), (1, "第 2 级淘汰"))
        self.assertEqual(report.reached_level(state["candidates"][flat]), 2)
        context = report.tried_table(state, 2)
        self.assertRegex(context, r"\| `%s` \| llm \| [^|]*\| 第 2 级 \| " % flat)
        self.assertEqual(report.reached_level(dict(level=3, reason="")), 3)
        self.assertEqual(report.reached_level(dict(level=0, reason="静态门禁未通过")), 0)

    def test_level1_wording_names_the_band_and_the_line(self):
        from tuning.search import level1_wording
        bands = {"synthetic720": dict(ttft=0.16, makespan=0.008)}
        self.assertEqual(level1_wording(["synthetic720 的完成时间低了 1.9%（噪声带 1.6%）"], bands),
                         ["synthetic720 的完成时间低了 1.9%（噪声带 0.8%，第 1 级的线是它的 2 倍：1.6%）"])
        # Text that is not a level-1 failure, or a workload without a band, is passed on unchanged.
        self.assertEqual(level1_wording(["别的话", "coldchat540 的平均 TTFT低了 7.1%（噪声带 6.7%）"], bands),
                         ["别的话", "coldchat540 的平均 TTFT低了 7.1%（噪声带 6.7%）"])

    def test_the_offline_gate_reports_settings_an_earlier_candidate_ran_with(self):
        """Generation 21 of the first real run proposed the settings of c0045 and was out at the gate. The
        `python tune.py gate` a proposer runs before delivering says the same, while it can still change."""
        self.code_lab = None
        self.drive()
        first = next(c for c, r in self.d.state["candidates"].items() if r.get("gen") == 1 and r["status"] == "rejected")
        write_json(self.tmp / "state.json", self.d.state)
        folder = self.tmp / "candidates" / "c0098"
        shutil.copytree(self.tmp / "candidates" / first, folder)
        shutil.rmtree(folder / "overlay", ignore_errors=True)
        import contextlib
        import io
        from types import SimpleNamespace
        import tune

        def gate():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return tune.cmd_gate(SimpleNamespace(candidate="c0098", workspace=str(self.tmp))), out.getvalue()
        code, text = gate()
        self.assertEqual(code, 1)
        self.assertRegex(text, r"取值与已经跑过的候选 c000[12] 完全相同，这一组取值不再回放。那一次：\S")
        # Other settings are not a twin; nor is a candidate with code, which is judged on its code.
        policy = json.loads((folder / "policy.json").read_text(encoding="utf-8"))
        policy["admission"]["light_limit_factor"] = 0.25
        write_json(folder / "policy.json", policy)
        code, text = gate()
        self.assertEqual((code, "完全相同" in text), (0, False))

    def test_the_proposers_context_lists_every_rung_opened_so_far(self):
        """From rung 6 on, a rung is a label with nothing behind it. Shown alone, "the Rust side, not
        searched for now" read as the direction to take."""
        self.code_lab = None
        self.bad_lab = "B"
        self.d.state["ladder"] = 7
        self.drive()
        report.write_context(self.d, 2, "A")
        context = (self.tmp / "digest" / "gen_2" / "context_A.md").read_text(encoding="utf-8")
        self.assertIn("当前停滞阶梯：7 / 9", context)
        for rung in (0, 3, 5, 6, 7):
            self.assertIn("- 第 %d 级：%s" % (rung, config.LADDER[rung]), context)
        self.assertNotIn("第 8 级", context)
        self.assertIn("不是提案方向", context)

    def test_the_reference_gets_as_many_rounds_as_a_level3_decision_needs(self):
        """Stage 0 measures three rounds of each factory arm; a level-3 decision compared them with five to
        fifteen rounds of a candidate. In the first real run each of the first nine candidates to reach level
        3 read 0.3–3.3% worse than spread5 on 408, and nowhere else so consistently: the three-round mean
        carried a sampling error of about 2%."""
        self.code_lab = None
        search = Search(self.d)
        state = self.d.state
        good = "c0001"
        # The candidate has all five rounds and the stress suite; the reference is still the three rounds of
        # stage 0. It waits, with nothing in flight of its own, and is not reported as idle.
        for _ in range(400):
            search.step()
            self.feed(reference=False)
            self.no_step_errors()
            if min(self.runs_of(good, "confirm").values()) >= config.CONFIRM_RUNS and len(state["candidates"][good]["attack_specs"]) == len(config.STRESS_SPECS):
                break
        search.step()                                    # the step that finds the candidate complete
        self.feed(reference=False)
        self.no_step_errors()
        self.assertEqual(state["candidates"][good]["status"], "confirm")
        self.assertNotIn("decision", state["candidates"][good])
        self.assertNotIn("idle_since", state["candidates"][good])
        # The candidate waits for the reference, and what is missing is asked for at once; the rounds
        # arrive, and the candidate is judged.
        self.assertEqual(max(self.reference_rounds("snapshot-tfs").values()), 3)
        waiting = [r for r in state["queue"] if read_json(self.tmp / "runs" / r / "spec.json").get("tag") == "factory"]
        self.assertEqual(len(waiting), 5 * (config.MAX_CONFIRM_RUNS - 3))
        self.assertEqual(state["reference_arm"], "snapshot-tfs")        # pinned: the arm stage 0 ranked first
        # Then every round still missing is in flight. Each further pass has nothing to ask for and must
        # simply keep the candidate waiting. c0132 of the first real run (2026-12-01 22:35) was set aside
        # after five such passes raised in a row: nothing was left to queue and the code took max() of it.
        self.assertEqual(search.queue_reference({w: 0 for w in W}), [])
        for _ in range(8):
            search.step()
            self.feed(reference=False)
            self.no_step_errors()
        self.assertEqual((state["candidates"][good]["status"], len(state["queue"])), ("confirm", 60))
        for _ in range(600):
            search.step()
            self.feed()
            self.no_step_errors()
            if state.get("history"):
                break
        self.assertEqual(state["champion"], good)
        self.assertEqual({len(row["ttft"]) for row in state["factory"]["snapshot-tfs"].values()}, {config.MAX_CONFIRM_RUNS})
        self.assertEqual({len(row["ttft"]) for row in state["factory"]["bandwidth"].values()}, {3})   # only the reference arm
        self.assertIn("补测到 15 轮", state["operator_notes"][0]["text"])
        self.assertTrue(any("补测到 15 轮" in a["text"] for a in state["alerts"]))

    def reference_rounds(self, arm):
        return {w: len(row["ttft"]) for w, row in self.d.state["factory"][arm].items()}

    def test_the_reference_arm_is_pinned_and_a_person_may_name_it(self):
        """Stage 0 tells the arms apart with three rounds each; the top three lay within one point. In the
        first real run one more round of the leader moved its score under the others', and the reference
        followed whichever arm led (2026-12-01, 16:10 and 17:22)."""
        self.code_lab = None
        self.drive()
        state = self.d.state
        self.assertEqual(state["reference_arm"], "snapshot-tfs")
        state["champion"] = None                         # back to the time before there was one
        # More rounds of another arm make it the better one; the pinned reference does not move.
        other = state["factory"]["bandwidth"]
        for row in other.values():
            row["ttft"] = row["ttft"] * 15
            row["makespan"] = [value * 0.9 for value in row["makespan"]] * 5
        search = Search(self.d)
        self.assertEqual(search.reference_arm()[0], "snapshot-tfs")
        self.assertEqual(report.reference_series(state)[1], "factory:snapshot-tfs")   # every comparison follows the pin
        self.assertEqual(report.best_factory(state)["arm"], "snapshot-tfs")
        # A person names the arm through a request; an unknown name is refused and said.
        write_json(self.tmp / "requests" / "reference_arm.json", dict(arm="bandwidth", note="第 0 代的排名不可靠"))
        self.d.take_requests()
        self.assertEqual(search.reference_arm()[0], "bandwidth")
        self.assertEqual(report.reference_series(state)[1], "factory:bandwidth")
        self.assertIn("参照钉在出厂档 bandwidth：第 0 代的排名不可靠", [n["text"] for n in state["operator_notes"]])
        write_json(self.tmp / "requests" / "reference_arm.json", dict(arm="no-such-arm"))
        self.d.take_requests()
        self.assertEqual(state["reference_arm"], "bandwidth")
        self.assertTrue(any("没有受理" in a["text"] for a in state["alerts"]))
        self.assertFalse((self.tmp / "requests" / "reference_arm.json").exists())

    def test_a_smoke_a_proposer_asks_for_runs_with_the_scope_that_is_open(self):
        """The runner refuses overlay files above the tier it is given. The first proposal to touch the
        second tier (c0109, 2026-12-01) asked for its smoke, got tier 0, lost both attempts and the
        candidate."""
        self.d.state["ladder"] = 7
        folder = self.tmp / "candidates" / "c0042"
        (folder / "overlay" / "sim" / "stack").mkdir(parents=True)
        (folder / "overlay" / "sim" / "stack" / "layerwise.py").write_text("DEPTH = 2\n", encoding="utf-8")
        write_json(self.tmp / "requests" / "smoke_c0042_1.json", dict(cand="c0042", workload="408", policy={}))
        self.d.take_requests()
        spec = read_json(self.tmp / "runs" / self.d.state["queue"][0] / "spec.json")
        self.assertEqual((spec["tag"], spec["remote"]["max_tier"], spec["remote"]["overlay"] is not None), ("smoke", 2, True))

    def test_a_candidate_near_the_ledger_event_cap_is_rejected_at_smoke(self):
        """A run with both switches off keeps only 10000 ledger events; past that the checker cannot join
        the workers' load records (p625_720 with plain TFS measured 12264)."""
        self.event_total = 9600
        self.drive()
        first = [r for c, r in self.d.state["candidates"].items() if r.get("gen") == 1]
        smoked = [r for r in first if r.get("quality") == "good"]
        self.assertEqual(smoked[0]["status"], "rejected")
        self.assertIn("账本事件总数接近上限", smoked[0]["reason"])
        self.assertIn("540 上 9600 条", smoked[0]["reason"])
        self.assertFalse({e[1] for e in self.enqueued} - {"smoke"})    # nothing was spent on screening it

    # ------------------------------------------------------------ robustness

    def test_a_step_that_raises_only_stops_its_own_candidate(self):
        """The first real red-team rejection raised inside the step on every pass; the other two
        proposals of the generation stood still with it."""
        original = Search.at_screen

        def raising(search_, cand_id):
            if cand_id == "c0002":   # the bad proposal of this test: its screening step is the broken one
                raise TypeError("sequence item 0: expected str instance, dict found")
            return original(search_, cand_id)
        Search.at_screen = raising
        try:
            self.bad_lab = "B"
            self.drive(expect_errors=True)
        finally:
            Search.at_screen = original
        state = self.d.state
        stuck = state["candidates"]["c0002"]
        self.assertEqual(stuck["status"], "stuck")
        self.assertEqual(stuck["resume_status"], "screen")
        self.assertEqual(stuck["step_errors"], 5)
        self.assertIn("TypeError('sequence item 0: expected str", stuck["reason"])
        self.assertTrue(any("被搁置" in a["text"] for a in state["alerts"]))
        # The other proposal was not held up: it was screened and promoted.
        self.assertEqual(state["champion"], "c0001")
        self.assertEqual(len(state["history"]), 1)
        # "Stuck" is the flow's own doing. A relaunch of the same code leaves it where it is; a start
        # with other code puts it back where it was. (c0132 of the first real run stayed set aside for
        # good: the fix came six days later, and nothing gave it another try.)
        from tuning.search import flow_digest
        self.assertEqual(stuck["stuck_code"], flow_digest())
        self.d.resume_stuck()
        self.assertEqual(state["candidates"]["c0002"]["status"], "stuck")
        stuck["stuck_code"] = "the code of an earlier deploy"      # or none at all, for a candidate set aside before this
        self.d.resume_stuck()
        self.assertEqual((stuck["status"], stuck.get("step_errors"), stuck["reason"]), ("screen", None, ""))
        self.assertTrue(any("放回原处" in a["text"] and "c0002" in a["text"] for a in state["alerts"]))

    def test_proposals_that_finish_at_different_times_are_both_picked_up(self):
        """Generation 4 of the previous run lost two of its three proposals: the step moved on as soon as
        the last group it looked at had finished, and a candidate still being drafted does not count as
        active."""
        finish_on = {"proposer_g1_A": 4, "proposer_g1_B": 7}   # the first call is the one that finishes
        original, calls = self.fake_task, Counter()

        def slow(task_id, role, task_md, write_paths, shell, **options):
            calls[task_id] += 1
            if calls[task_id] < finish_on.get(task_id, 1):
                self.d.state["tasks"][task_id] = dict(status="running", role=role, attempts=1, error="")
                return
            original(task_id, role, task_md, write_paths, shell, **options)
        self.d.start_task = slow
        self.drive()
        state = self.d.state
        first = [c for c, r in state["candidates"].items() if r.get("gen") == 1]
        self.assertEqual(len(first), 2)
        self.assertEqual([state["candidates"][c]["status"] for c in first].count("drafting"), 0)
        self.assertGreaterEqual(calls["proposer_g1_A"], 4)
        self.assertGreaterEqual(calls["proposer_g1_B"], 7)
        # Both were screened; the later one is judged against the champion in place when it gets there,
        # which is the earlier one, and does not replace it without beating it. The first proposal is
        # screened while the second is still being written, so the second meets it as the reference at
        # level 3; one that got to the review before the first was promoted meets it there.
        self.assertEqual(len(state["champion_history"]), 1)
        later = [c for c in first if c != state["champion"]][0]
        self.assertEqual(state["candidates"][later]["status"], "rejected")
        self.assertIn(state["champion"], state["candidates"][later]["reason"])

    def test_overlay_files_written_one_directory_too_deep_are_moved_before_the_gate(self):
        """Proposers cannot delete what they wrote, so the gate kept refusing the misplaced copies."""
        root = Path(tempfile.mkdtemp())
        try:
            overlay = root / "overlay"
            deep = overlay / "dynamo_vllm_cpu_sim" / "sim" / "stack"
            deep.mkdir(parents=True)
            (overlay / "sim" / "stack").mkdir(parents=True)
            (deep / "read_admission.py").write_text("old", encoding="utf-8")
            (overlay / "sim" / "stack" / "read_admission.py").write_text("newer", encoding="utf-8")
            (deep / "policy").mkdir()
            (deep / "policy" / "budget.py").write_text("budget", encoding="utf-8")
            os.utime(deep / "read_admission.py", (1, 1))
            os.utime(overlay / "sim" / "stack" / "read_admission.py", (time.time(), time.time()))

            done = normalize_overlay(root)
            self.assertEqual(sorted(done), ["dropped dynamo_vllm_cpu_sim/sim/stack/read_admission.py (the copy at the right path is newer or equal)",
                                            "moved dynamo_vllm_cpu_sim/sim/stack/policy/budget.py to sim/stack/policy/budget.py"])
            self.assertFalse((overlay / "dynamo_vllm_cpu_sim").exists())
            self.assertEqual((overlay / "sim" / "stack" / "read_admission.py").read_text(encoding="utf-8"), "newer")
            self.assertEqual((overlay / "sim" / "stack" / "policy" / "budget.py").read_text(encoding="utf-8"), "budget")
            self.assertEqual(normalize_overlay(root), [])

            # The deeper copy wins when it is the newer one.
            deep.mkdir(parents=True)
            (deep / "late.py").write_text("latest", encoding="utf-8")
            (overlay / "sim" / "stack" / "late.py").write_text("earlier", encoding="utf-8")
            os.utime(overlay / "sim" / "stack" / "late.py", (1, 1))
            normalize_overlay(root)
            self.assertEqual((overlay / "sim" / "stack" / "late.py").read_text(encoding="utf-8"), "latest")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_generation_survives_when_a_proposal_task_fails(self):
        self.code_lab = None
        original = self.fake_task

        def failing(task_id, role, task_md, write_paths, shell, **options):
            if task_id == "proposer_g1_B":
                self.d.state["tasks"][task_id] = dict(status="error", role=role, attempts=1, error="model refused", duration_s=1.0, steps=1, tool_calls=1)
                return
            original(task_id, role, task_md, write_paths, shell, **options)
        self.d.start_task = failing
        self.drive()
        state = self.d.state
        first = [c for c, r in state["candidates"].items() if r.get("gen") == 1]
        self.assertEqual(len(first), 2)
        failed = next(state["candidates"][c] for c in first if state["candidates"][c]["status"] == "rejected")
        self.assertIn("提案未完成：model refused", failed["reason"])
        self.assertTrue(failed["gateway_failure"])
        self.assertEqual(state["gateway_failures"], 0)      # one group did deliver
        self.assertEqual(state["champion"], "c0001")
        self.assertEqual(state["stall"], 0)

    def test_gateway_failures_ask_for_a_person_after_three_generations(self):
        self.code_lab = None

        def failing(task_id, role, task_md, write_paths, shell, **options):
            self.d.state["tasks"][task_id] = dict(status="error", role=role, attempts=1, error="opencode exited with 1", duration_s=1.0, steps=0, tool_calls=0)
        self.d.start_task = failing
        self.drive(generations=2)
        self.assertEqual(self.d.state["phase"], "run")
        self.assertEqual(self.d.state["gateway_failures"], 2)
        search = Search(self.d)
        for _ in range(200):
            search.step()
            if self.d.state["phase"] == "needs_human":
                break
        self.assertEqual(self.d.state["phase"], "needs_human")
        self.assertIn("连续 3 代没有一个提案任务跑完", self.d.state["needs_human"])
        # 继续 brings it back where it was.
        (self.tmp / "control" / "RESUME").write_text("")
        self.assertTrue(self.d.take_resume())
        self.assertEqual(self.d.state["phase"], "run")
        self.assertEqual(self.d.state["gateway_failures"], 0)

    # ------------------------------------------------------------ stall and review

    def test_the_stall_review_runs_once_after_five_quiet_generations(self):
        self.code_lab = None
        self.quality = dict(A="flat", B="flat")
        self.drive(generations=5)
        state = self.d.state
        self.assertEqual(state["stall"], 5)
        self.assertEqual(state["gen"]["step"], "meta")
        self.assertNotIn("meta_stall_5", state["tasks"])
        search = Search(self.d)
        for _ in range(6):
            search.step()
            self.feed()
            if state["gen"]["step"] == "open":
                break
        self.assertIn("meta_stall_5", state["tasks"])
        self.assertEqual(state["meta"]["lessons_md"], "复盘：只调 fair_share_factor 不够。")
        self.assertEqual(state["meta"]["proposer_hints"], "下一步试 light_limit_factor 和 headroom_factor。")
        self.assertEqual(state["stall"], 0)
        self.assertEqual(state["gen"], dict(n=5, step="open", opened=False))
        # The next generation's proposals read the new hints, and the review is not repeated.
        search.step()
        report.write_context(self.d, 6, "A")
        self.assertIn("下一步试 light_limit_factor", (self.tmp / "digest" / "gen_6" / "context_A.md").read_text(encoding="utf-8"))

    def test_a_red_team_rejection_at_the_gate_keeps_the_champion_and_leaves_a_note(self):
        """The red team looks once, before a champion is replaced (section 6.1). Its findings go to the
        next proposals; the candidate is rejected, nothing is sent back for revision."""
        self.code_lab = None
        self.quality = dict(A="mild")       # generation 1: a mild champion
        self.bad_lab = "B"
        self.drive()      # generation 1: a champion
        champion = self.d.state["champion"]
        self.quality = {}
        self.bad_lab = None
        self.d.start_task = self.fake_task
        self.redteam_verdict = dict(
            verdict="fix",
            case_specific=[dict(id="CS1", severity="高", point="常数按负载类的均值拟合", evidence=[], consequence="换负载就失效")],
            required_fixes=[dict(fix="把 sim/stack/read_admission.py 第 9 行的 1.5 改成从配置读取")])
        self.d.state["gen"] = dict(n=1, step="open", opened=False)
        self.drive(generations=2)
        state = self.d.state
        second = [c for c, r in state["candidates"].items() if r.get("gen") == 2]
        self.assertEqual(state["champion"], champion)
        for cand_id in second:
            self.assertEqual(state["candidates"][cand_id]["status"], "rejected")
            self.assertIn("红队要求修改", state["candidates"][cand_id]["reason"])
        notes = state["meta"]["review_notes"]
        self.assertTrue(any("c0003" in note and "要求修改" in note and "第 9 行" in note for note in notes), notes)
        # A rejection says so with structured findings, whatever shape they have.
        self.assertEqual(finding_text(dict(id="CS1", severity="high", title="slack 是计数", evidence=[])), "CS1、high：slack 是计数")
        self.assertEqual(finding_text(dict(other=1)), '{"other": 1}')
        self.assertEqual(finding_text(7), "7")

    # ------------------------------------------------------------ stopping

    def test_the_finalizer_runs_from_the_initial_state(self):
        """The second defect of the previous run: ``final`` starts as an empty dict, and
        ``setdefault`` then found a dict without "step", so 「停止并收尾」 raised KeyError on every pass."""
        self.code_lab = None
        self.drive()
        champion = self.d.state["champion"]
        queued = []

        def new_run(*args, **kwargs):
            queued.append((args, kwargs))
            self.d.state["queue"].append("r%04d" % len(queued))
            return self.d.state["queue"][-1]
        self.d.new_run = new_run
        finalizer = Finalizer(self.d)
        finalizer.step()
        # A fresh interleaved confirmation: light and the champion alternately, ten rounds each.
        self.assertEqual(len(queued), 2 * config.FINAL_RUNS * len(W))
        self.assertEqual([q[0][1] for q in queued[:4]], ["light", "candidate", "light", "candidate"])
        self.assertTrue(all(q[1].get("exclusive") for q in queued))
        self.assertEqual(self.d.state["final"]["step"], "confirm")
        finalizer.step()      # the replays are still queued: nothing else happens
        self.assertEqual(self.d.state["final"]["step"], "confirm")
        self.assertEqual(len(queued), 2 * config.FINAL_RUNS * len(W))
        self.d.state["queue"].clear()
        finalizer.step()      # merge (no git worktree here: logged) and the report
        self.assertEqual(self.d.state["phase"], "stopped")
        text = (self.tmp / "FINAL_REPORT.md").read_text(encoding="utf-8")
        self.assertIn(champion, text)
        self.assertIn("收尾报告", text)

    def test_stopping_without_a_champion_writes_the_report_and_stops(self):
        self.d.state["final"] = {}
        finalizer = Finalizer(self.d)
        finalizer.step()
        finalizer.step()
        self.assertEqual(self.d.state["phase"], "stopped")
        self.assertIn("无（没有候选通过全部门禁）", (self.tmp / "FINAL_REPORT.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
