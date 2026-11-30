"""Unit tests of the tuning workflow that need neither WSL nor opencode.

Run from scripts/tuning:  python -m unittest discover -s tests
"""
import json
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

from tuning import config, daemon as core, evaluator, gates, param_search, report, scope, store  # noqa: E402
from tuning.store import write_json  # noqa: E402

W = list(config.WORKLOADS)


class ConfigTests(unittest.TestCase):
    def test_only_glm_models_are_configured_and_any_other_is_named(self):
        """The Kimi models' quota is used up (the user's instruction, 2026-11-30)."""
        self.assertEqual(config.non_glm_models(), [])
        self.assertEqual(config.non_glm_models(dict(proposer="kimi/moonshot/kimi-k3.1-pro#high")), ["proposer=kimi/moonshot/kimi-k3.1-pro#high"])
        self.assertEqual(config.non_glm_models(dict(meta="kimi/kimi-k3#default", redteam=config.GLM)), ["meta=kimi/kimi-k3#default"])

    def test_every_workload_names_an_entry_and_the_five_benchmarks(self):
        self.assertEqual(list(config.WORKLOADS), ["408", "540", "synthetic720", "synthetic770", "coldchat540"])
        self.assertEqual(config.WORKLOADS["synthetic720"]["entry"], "synthetic720")
        self.assertEqual(config.WORKLOADS["coldchat540"]["bench"], "agentxmooncake_coldchat_540_50s_4_25GBps")

    def test_every_stress_source_and_class_exists(self):
        for name, spec in config.STRESS_SPECS.items():
            if "source" in spec:
                self.assertIn(spec["source"], config.WORKLOADS, name)

    def test_param_keys_resolve_against_the_factory_policies(self):
        for key, spec in config.PARAMS.items():
            self.assertIn(spec["unit"], ("ratio", "quantile", "bool", "enum", "count", "s"), key)
            if spec["unit"] == "enum":
                self.assertIn(spec["factory"], spec["range"], key)
            else:
                self.assertGreaterEqual(spec["factory"], spec["range"][0], key)
                self.assertLessEqual(spec["factory"], spec["range"][1], key)
        for switch in config.SWITCHES:
            used = any(switch.rsplit(".", 1)[-1] in arm["policy"].get("admission", {}) for arm in config.FACTORY_ARMS.values())
            self.assertTrue(used, switch)


class EvaluatorTests(unittest.TestCase):
    def test_improvement_and_bound(self):
        reference = dict(mean=10.0, se=0.1)
        candidate = dict(mean=9.0, se=0.1)
        self.assertAlmostEqual(evaluator.improvement(reference, candidate), 0.10)
        # 10% improvement, 95% lower bound is 10% - 1.645 * sqrt(0.02) / 10
        self.assertAlmostEqual(evaluator.improvement_lb(reference, candidate), 0.10 - 1.645 * 0.1414213562 / 10)

    def test_regression_allows_noise(self):
        reference = dict(mean=10.0, se=0.2)
        self.assertFalse(evaluator.regression(reference, dict(mean=10.2, se=0.2)))
        self.assertTrue(evaluator.regression(reference, dict(mean=10.9, se=0.2)))

    def _series(self, ttft, makespan):
        return {w: dict(ttft=list(ttft), makespan=list(makespan)) for w in W}

    def test_promotion_needs_confident_gain_without_regression(self):
        reference = self._series([2.0, 2.1, 1.9], [10.0, 10.2, 9.8])
        good = self._series([1.5, 1.6, 1.4], [9.0, 9.2, 8.8])
        self.assertTrue(evaluator.decide_promotion(evaluator.workload_result(reference, good))["promote"])
        noisy = self._series([2.0, 2.1, 1.9], [10.0, 10.2, 9.8])
        self.assertFalse(evaluator.decide_promotion(evaluator.workload_result(reference, noisy))["promote"])
        mixed = {w: dict(ttft=[1.5, 1.6, 1.4], makespan=[9.0, 9.2, 8.8]) for w in W}
        mixed[W[1]] = dict(ttft=[2.6, 2.7, 2.5], makespan=[12.0, 12.2, 11.8])
        decision = evaluator.decide_promotion(evaluator.workload_result(reference, mixed))
        self.assertFalse(decision["promote"])
        self.assertEqual(decision["regressions"], [W[1]])

    def test_score_balances_mean_and_worst(self):
        reference = self._series([2.0], [10.0])
        candidate = self._series([1.0], [9.0])
        results = evaluator.workload_result(reference, candidate)
        # mean TTFT: 2.0 -> 1.0 is 50%; makespan: 10 -> 9 is 10%; per workload 30%, five equal workloads.
        self.assertAlmostEqual(evaluator.total_score(results), 0.30)

    def test_screen_pass_needs_both_directions(self):
        reference = self._series([2.0], [10.0])
        worse = self._series([2.2], [9.0])
        self.assertFalse(evaluator.screen_pass(evaluator.workload_result(reference, worse))[0])
        better = self._series([1.8], [9.0])
        self.assertTrue(evaluator.screen_pass(evaluator.workload_result(reference, better))[0])

    def test_level_one_rejects_only_what_is_clearly_worse(self):
        """Level 1 has one round per workload, so it rejects only beyond twice the noise band (section 4)."""
        reference = self._series([2.0], [10.0])
        band = {w: dict(ttft=0.12, makespan=0.04) for w in W}   # already twice the band
        slight = self._series([2.1], [10.3])
        self.assertEqual(evaluator.clearly_worse(evaluator.workload_result(reference, slight), band), [])
        worse = self._series([2.1], [10.5])
        self.assertEqual(evaluator.clearly_worse(evaluator.workload_result(reference, worse), band),
                         ["%s 的完成时间低了 5.0%%（噪声带 4.0%%）" % w for w in W])
        worse_ttft = self._series([2.3], [10.0])
        self.assertIn("平均 TTFT", evaluator.clearly_worse(evaluator.workload_result(reference, worse_ttft), band)[0])

    def test_noise_band_is_the_largest_relative_sd_over_the_reference_arms(self):
        arms = dict(light=self._series([2.0, 2.2], [10.0, 10.4]), bandwidth=self._series([1.5, 1.65], [9.0, 9.18]))
        bands = evaluator.noise_bands(arms, 0.005)
        self.assertAlmostEqual(bands[W[0]]["ttft"], param_search.math.sqrt(0.02) / 2.1)
        self.assertAlmostEqual(bands[W[0]]["makespan"], max(0.4 / math_sqrt2 / 10.2, 0.18 / math_sqrt2 / 9.09))
        self.assertGreaterEqual(bands[W[0]]["makespan"], 0.005)
        self.assertEqual(evaluator.noise_bands({}, 0.005), {})

    def test_goal_one_needs_both_means_better_and_no_regression(self):
        reference = self._series([2.0, 2.1, 1.9], [10.0, 10.2, 9.8])
        good = self._series([1.8, 1.9, 1.7], [9.6, 9.8, 9.4])
        self.assertEqual(evaluator.both_better(evaluator.workload_result(reference, good))[0], True)
        one_way = self._series([1.8, 1.9, 1.7], [10.5, 10.6, 10.4])
        ok, why = evaluator.both_better(evaluator.workload_result(reference, one_way))
        self.assertFalse(ok)
        self.assertIn("方向不全对", why)
        mixed = {w: dict(ttft=[1.5, 1.6, 1.4], makespan=[9.0, 9.2, 8.8]) for w in W}
        mixed[W[2]] = dict(ttft=[3.5, 3.6, 3.4], makespan=[12.0, 12.2, 11.8])
        ok, why = evaluator.both_better(evaluator.workload_result(reference, mixed))
        self.assertFalse(ok)
        self.assertEqual(evaluator.regressing(evaluator.workload_result(reference, mixed)), [W[2]])
        self.assertEqual(evaluator.both_better({})[0], False)

    def test_control_outside_three_sigma(self):
        self.assertEqual(evaluator.control_ok(dict(ttft=[2.0, 2.1, 1.9, 2.05], makespan=[10, 10.1, 9.9, 10]), 2.05, 10.0), [])
        self.assertEqual(evaluator.control_ok(dict(ttft=[2.0, 2.1, 1.9, 2.05], makespan=[10, 10.1, 9.9, 10]), 2.6, 10.0), ["ttft"])


math_sqrt2 = 2 ** 0.5


class ScopeTests(unittest.TestCase):
    def test_tier1_paths(self):
        self.assertEqual(scope.check_overlay_paths(["sim/admission.py", "sim/stack/policy/budget.py"], 0), [])
        self.assertEqual(scope.check_overlay_paths(["sim/storage.py"], 0), ["sim/storage.py"])
        self.assertEqual(scope.check_overlay_paths(["../x.py"], 0), ["../x.py"])
        self.assertEqual(scope.check_overlay_paths(["sim/stack/layer_storage.py"], 1), [])
        self.assertEqual(scope.check_overlay_paths(["sim/priority.py"], 1), ["sim/priority.py"])
        self.assertEqual(scope.check_overlay_paths(["sim/priority.py"], 2), [])

    def test_the_scripts_the_strategy_patches_touch_stay_closed(self):
        for path in ("scripts/check_read_admission.py", "scripts/run_tfs_stack.py", "scripts/stack_vllm_worker.py"):
            self.assertEqual(scope.check_overlay_paths([path], 2), [path])

    def test_policy_keys_and_launch_flags(self):
        self.assertEqual(scope.check_policy({"admission": {}, "routing_accounting": {}, "launch": {"heavy_spread": "10"}}, 0), [])
        self.assertEqual(scope.check_policy({"storage": {}}, 0), ["storage"])
        self.assertEqual(scope.check_policy({"request_ordering": "edf"}, 2), [])
        self.assertEqual(scope.check_policy({"request_ordering": "edf"}, 1), ["request_ordering"])
        self.assertEqual(scope.check_launch({"launch": {"heavy_spread": "10"}}), [])
        self.assertEqual(scope.check_launch({"launch": {"heavy_spread": 10}}), ['policy.launch.heavy_spread 只能是 off、5、10、100（字符串），现在是 10'])
        self.assertTrue(scope.check_launch({"launch": {"heavy_spread": "20"}}))
        self.assertTrue(scope.check_launch({"launch": {"workers": 8}}))
        self.assertTrue(scope.check_launch({"launch": "10"}))
        self.assertEqual(scope.check_launch({}), [])

    def test_forbidden_lines(self):
        hard, allowed = scope.forbidden_lines(["x = 1", "label = row['class_id']", "os.environ['X']  # tuning-allow: read config"])
        self.assertEqual(hard, ["label = row['class_id']"])
        self.assertEqual(allowed, ["os.environ['X']  # tuning-allow: read config"])
        for token in ("coldchat", "p625", "synthetictail", "agentx", "mooncake"):
            self.assertEqual(scope.forbidden_lines(['name = "%s"' % token])[0], ['name = "%s"' % token])

    def test_added_lines_and_protected_functions(self):
        base = "def keep():\n    return 1\n\ndef other():\n    return 2\n"
        new = "def keep():\n    return 1\n\ndef other():\n    return 3\n"
        self.assertEqual(scope.added_source_lines(base, new), ["    return 3"])
        path = "sim/stack/scheduler_admission.py"
        self.assertEqual(scope.protected_functions_changed("def patch_schedule(x):\n    return 1\n", "def patch_schedule(x):\n    return 1\n", path), [])
        self.assertEqual(scope.protected_functions_changed("def patch_schedule(x):\n    return 1\n", "def patch_schedule(x):\n    return 2\n", path), ["patch_schedule"])

    def test_every_scope_file_exists_in_the_package(self):
        base = HERE.parents[1] / "dynamo_vllm_cpu_sim"
        if not base.exists():
            self.skipTest("package sources not next to scripts/tuning")
        missing = [f for f in scope.TIER1_FILES if not (base / f).exists()]
        missing += [f for tier in scope.TIER2_ORDER for f in scope.TIER2[tier]["files"] if not (base / f).exists()]
        self.assertEqual(missing, [])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.base = self.tmp / "base"
        package = self.base / scope.PACKAGE / "sim" / "stack"
        package.mkdir(parents=True)
        (package / "read_admission.py").write_text("VALUE = 1\n", encoding="utf-8")
        self.cand = self.tmp / "candidates" / "c0001"
        (self.cand / "overlay" / "sim" / "stack").mkdir(parents=True)
        (self.cand / "tests").mkdir()
        (self.cand / "overlay" / "sim" / "stack" / "read_admission.py").write_text("VALUE = 2\n", encoding="utf-8")
        (self.cand / "tests" / "test_scale_invariance.py").write_text("import unittest\n", encoding="utf-8")
        (self.cand / "policy.json").write_text(json.dumps({"admission": {"fair_share_factor": 0.9}}), encoding="utf-8")
        (self.cand / "card.json").write_text(json.dumps(self.card()), encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def card(self, **changes):
        card = dict(name="带宽账本", tier=0, mechanism=dict(signal=["demand_sum"], action=["admit"], timing=["schedule"], feedback=["closed_loop"]),
                    params={"admission.fair_share_factor": dict(value=0.9, min=0.5, max=4.0)},
                    causal="把在途需求之和控制在链路带宽的一个比例以内，减少争用造成的等待，代价是可能让实例空转，用回填保护。",
                    signature=[dict(workload="*", metric="overload_s", direction="down")],
                    failure="当所有请求都是重读且实例数很少时，可能全部被挡住，造成空转和更长的完成时间，需要回填规则。",
                    protection="等待超过阈值的请求优先放行一条，避免饿死和死锁情况的发生，保护机制必须足够简单。")
        card.update(changes)
        return card

    def write_card(self, **changes):
        (self.cand / "card.json").write_text(json.dumps(self.card(**changes)), encoding="utf-8")

    def test_clean_candidate_passes(self):
        result = gates.static_gate(self.cand, self.base, 0)
        self.assertTrue(result.passed, result.issues)

    def test_issues_are_reported(self):
        self.write_card(tier=2, mechanism=dict(signal=["magic"], action=["admit"], timing=["schedule"], feedback=["closed_loop"]))
        (self.cand / "overlay" / "sim" / "storage.py").write_text("X = 1\n", encoding="utf-8")
        (self.cand / "overlay" / "sim" / "stack" / "read_admission.py").write_text("VALUE = row['class_id']\n", encoding="utf-8")
        result = gates.static_gate(self.cand, self.base, 0)
        self.assertFalse(result.passed)
        joined = " ".join(result.issues)
        for text in ("tier", "mechanism.signal", "sim/storage.py", "class_id"):
            self.assertIn(text, joined)

    def test_param_must_match_policy(self):
        self.write_card(params={"admission.fair_share_factor": dict(value=0.7, min=0.5, max=4.0)})
        result = gates.static_gate(self.cand, self.base, 0)
        self.assertFalse(result.passed)
        self.assertTrue(any("不一致" in issue for issue in result.issues))

    def test_scale_test_is_required_only_for_code(self):
        (self.cand / "tests" / "test_scale_invariance.py").unlink()
        (self.cand / "tests" / "test_budget.py").write_text("import unittest\n", encoding="utf-8")
        result = gates.static_gate(self.cand, self.base, 0)
        self.assertTrue(any("尺度不变" in issue for issue in result.issues))
        # A values-only candidate has no code to test.
        shutil.rmtree(self.cand / "overlay")
        result = gates.static_gate(self.cand, self.base, 0)
        self.assertTrue(result.passed, result.issues)

    def test_values_outside_the_registry_are_refused(self):
        policy = {"admission": {"fair_share_factor": 9.0, "bandwidth_permits": "yes", "quantile": 0.99,
                                "light_pick": "biggest", "unknown_knob": 1},
                  "launch": {"heavy_spread": "10"}}
        (self.cand / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        shutil.rmtree(self.cand / "overlay")
        self.write_card(params={})
        result = gates.static_gate(self.cand, self.base, 0, available=frozenset({"bandwidth", "snapshot"}))
        joined = "\n".join(result.issues)
        self.assertIn("fair_share_factor = 9.0", joined)
        self.assertIn("bandwidth_permits 必须是布尔值", joined)
        self.assertIn("admission.quantile = 0.99", joined)
        self.assertIn("light_pick = 'biggest'", joined)
        self.assertIn("unknown_knob", joined)
        self.assertIn("heavy_spread 需要 heavy_spread", joined)
        self.assertFalse(result.passed)

    def test_a_knob_needing_a_missing_build_is_refused_only_there(self):
        policy = {"admission": {"bandwidth_permits": True, "prefill_bandwidth_selection": True}, "launch": {"heavy_spread": "5"}}
        (self.cand / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        shutil.rmtree(self.cand / "overlay")
        self.write_card(params={"launch.heavy_spread": dict(value="5", choices=["off", "5", "10", "100"])})
        self.assertFalse(gates.static_gate(self.cand, self.base, 0).passed)
        self.assertTrue(gates.static_gate(self.cand, self.base, 0, available=frozenset({"heavy_spread"})).passed)

    def test_enum_and_bool_params_are_registered_with_choices(self):
        policy = {"admission": {"heavy_needs_quantile": False, "light_pick": "smallest"}}
        (self.cand / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
        shutil.rmtree(self.cand / "overlay")
        self.write_card(params={"admission.heavy_needs_quantile": dict(value=False, choices=[False, True]),
                                "admission.light_pick": dict(value="smallest", choices=["largest_fit", "smallest", "earliest"])})
        passed = gates.static_gate(self.cand, self.base, 0)
        self.assertTrue(passed.passed, passed.issues)
        # light_pick was moved while the bandwidth ledger is off: it changes nothing, which is a warning.
        self.assertTrue(any("light_pick 只在 admission.bandwidth_permits 开启时起作用" in text for text in passed.warnings), passed.warnings)
        self.write_card(params={"admission.light_pick": dict(value="largest_fit", choices=["largest_fit", "smallest", "earliest"])})
        self.assertTrue(any("不一致" in issue for issue in gates.static_gate(self.cand, self.base, 0).issues))

    def test_manifest_detects_tampering(self):
        gates.write_manifest(self.cand)
        self.assertEqual(gates.manifest_changes(self.cand), [])
        (self.cand / "policy.json").write_text("{}", encoding="utf-8")
        self.assertEqual(gates.manifest_changes(self.cand), ["policy.json"])

    def test_signature_check(self):
        card = self.card(signature=[dict(workload="*", metric="overload_s", direction="down"), dict(workload="408", metric="idle_s", direction="up")])
        digest = lambda overload, idle: {"overload": {"overload_s": overload}, "workers": {"idle_s": idle}}  # noqa: E731
        pairs = {w: dict(cand=digest(1.0, 6.0), ref=digest(4.0, 3.0), cand_summary={"mean_ttft_s": 1, "makespan_s": 9}, ref_summary={"mean_ttft_s": 2, "makespan_s": 10}) for w in W}
        kept, missed = gates.signature_check(card, pairs)
        self.assertEqual(len(kept), 2)
        self.assertEqual(missed, [])
        pairs["408"] = dict(cand=digest(1.0, 3.0), ref=digest(4.0, 3.0), cand_summary={"mean_ttft_s": 1, "makespan_s": 9}, ref_summary={"mean_ttft_s": 2, "makespan_s": 10})
        kept, missed = gates.signature_check(card, pairs)
        self.assertEqual(len(kept), 1)
        self.assertTrue(missed[0].startswith("408"))


class ControlScriptTests(unittest.TestCase):
    def test_control_scripts_are_written_and_end_in_single_crlf(self):
        import tune
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            tune.write_controls(ws, "pythonw.exe")
            for name in ("暂停.cmd", "继续.cmd", "停止并收尾.cmd", "启动看板.cmd"):
                data = (ws / name).read_bytes()
                self.assertTrue(data.endswith(b"\r\n"), name)
                self.assertNotIn(b"\r\r\n", data, name)
            self.assertIn(b"type nul > control\\PAUSE", (ws / "暂停.cmd").read_bytes())
            self.assertIn(b"type nul > control\\STOP", (ws / "停止并收尾.cmd").read_bytes())
            # "继续" used to delete NEEDS_HUMAN.md, which the daemon never looked at.
            resume = (ws / "继续.cmd").read_bytes()
            self.assertIn(b"type nul > control\\RESUME", resume)
            self.assertNotIn(b"NEEDS_HUMAN", resume)
            self.assertIn(b"dashboard\\index.html", (ws / "启动看板.cmd").read_bytes())
            supervisor = (ws / "守护.vbs").read_bytes()
            self.assertIn(b"pythonw.exe", supervisor)
            self.assertEqual(supervisor, (ws / "supervisor.vbs").read_bytes())


class FrozenHashTests(unittest.TestCase):
    def test_deploy_that_changes_a_frozen_file_is_reported(self):
        """A changed frozen file stopped the daemon at its next restart; the deploy said nothing."""
        import tune
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "tuning").mkdir()
            for name in core.FROZEN_FILES:
                (ws / "tuning" / name).write_bytes(b"first\n")
            write_json(ws / "state.json", dict(frozen=core.frozen_hashes_of(ws / "tuning")))
            self.assertEqual(tune.frozen_mismatch(ws), [])
            (ws / "tuning" / "config.py").write_bytes(b"second\n")
            self.assertEqual(tune.frozen_mismatch(ws), ["config.py"])
            self.assertEqual(tune.frozen_mismatch(ws / "nowhere"), [])


class DigestRefresh(unittest.TestCase):
    def test_the_daemons_digests_are_rewritten_from_the_state_and_not_tracked(self):
        """Tracked, the guard reverted the champion digest to "none" after the next model task."""
        import tune
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            (root / "digest" / "champion.md").write_text("被某个任务改过的内容", encoding="utf-8")
            daemon.refresh_digests()
            self.assertIn("现在还没有冠军", (root / "digest" / "champion.md").read_text(encoding="utf-8"))
            self.assertFalse((root / "digest" / "baseline.md").exists())
            for workload in config.WORKLOADS:
                daemon.state["baseline"][workload] = dict(light=dict(ttft=[2.0, 2.1], makespan=[10.0, 10.2], runs=[]))
            report.write_factory_digest(daemon)
            daemon.refresh_digests()
            self.assertIn("| ABC408 | 2 |", (root / "digest" / "baseline.md").read_text(encoding="utf-8"))
            self.assertIn("出厂参考", (root / "digest" / "factory.md").read_text(encoding="utf-8"))
            for name in ("digest/baseline.md", "digest/champion.md", "digest/factory.md", "digest/params.md"):
                self.assertIn(name + "\n", tune.IGNORE)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class PlannedExit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.daemon = core.Daemon(self.root)
        self.daemon.state = core.initial_state("x")
        self.control = self.root / "control"
        self.control.mkdir(exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_the_same_error_ten_passes_in_a_row_asks_for_a_person(self):
        """Forty passes of any errors, with a backoff up to five minutes, was two hours of standing still."""
        for _ in range(9):
            self.assertFalse(self.daemon.note_error(TypeError("sequence item 0: expected str")))
        self.assertTrue(self.daemon.note_error(TypeError("sequence item 0: expected str")))
        # Different errors in turn are counted, but only the long threshold applies to them.
        other = core.Daemon(self.root)
        for index in range(39):
            self.assertFalse(other.note_error(ValueError("number %d" % index)))
        self.assertTrue(other.note_error(ValueError("number 39")))

    def test_a_restart_waits_for_the_model_tasks(self):
        """Killing a task loses half an hour of a proposal's work."""
        (self.control / "RESTART").write_text("")
        release = threading.Event()
        worker = threading.Thread(target=release.wait, daemon=True)
        worker.start()
        self.daemon.threads["proposer_g1_A"] = worker
        self.assertIsNone(self.daemon.planned_exit())
        self.assertTrue((self.control / "RESTART").exists())
        release.set()
        worker.join()
        self.assertEqual(self.daemon.planned_exit(), "restart")
        self.assertFalse((self.control / "RESTART").exists())
        self.assertIsNone(self.daemon.planned_exit())

    def test_unfreeze_registers_what_is_on_disk(self):
        """A command that wrote the state file itself lost the race with the daemon's own saves."""
        self.daemon.state["frozen"] = dict(config_py="stale")
        (self.control / "UNFREEZE").write_text("")
        self.assertEqual(self.daemon.planned_exit(), "unfreeze")
        self.assertEqual(self.daemon.state["frozen"], core.frozen_hashes())
        self.assertFalse((self.control / "UNFREEZE").exists())

    def test_an_unfreeze_left_for_a_stopped_daemon_is_honoured_before_the_check(self):
        self.daemon.state["frozen"] = dict(config_py="stale")
        (self.control / "UNFREEZE").write_text("")
        self.assertTrue(self.daemon.register_frozen_at_start())
        self.daemon.verify_frozen()  # does not raise
        self.assertFalse((self.control / "UNFREEZE").exists())
        self.assertFalse(self.daemon.register_frozen_at_start())


class NeedsHumanRecovery(unittest.TestCase):
    """The third defect of the previous run: needs_human had no way out."""

    def test_resume_returns_to_the_interrupted_phase_and_clears_the_notice(self):
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            daemon.state["phase"] = "run"
            daemon.needs_human("磁盘不足")
            self.assertEqual(daemon.state["phase"], "needs_human")
            self.assertTrue((root / "NEEDS_HUMAN.md").exists())
            self.assertIn("继续", (root / "NEEDS_HUMAN.md").read_text(encoding="utf-8"))
            self.assertEqual(daemon.control(), "go")
            # What 继续.cmd and `control resume` do: write control/RESUME.
            (root / "control" / "RESUME").write_text("")
            self.assertEqual(daemon.control(), "resume")
            self.assertTrue(daemon.take_resume())
            self.assertEqual(daemon.state["phase"], "run")
            self.assertEqual(daemon.state["needs_human"], "")
            self.assertFalse((root / "control" / "RESUME").exists())
            self.assertFalse((root / "NEEDS_HUMAN.md").exists())
            self.assertTrue(any("已从「需要人工处理」恢复" in row["text"] for row in daemon.state["alerts"]))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_resume_without_a_stored_phase_goes_to_run(self):
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            daemon.state.update(phase="needs_human", needs_human="x")
            (root / "control" / "RESUME").write_text("")
            self.assertTrue(daemon.take_resume())
            self.assertEqual(daemon.state["phase"], "run")
            # Nothing to resume from: the file is consumed and nothing changes.
            daemon.state["phase"] = "run"
            self.assertFalse(daemon.take_resume())
        finally:
            shutil.rmtree(root, ignore_errors=True)


class DigestTests(unittest.TestCase):
    def test_event_count_comes_from_the_full_log_and_says_when_the_snapshot_was_capped(self):
        """The snapshot keeps the last 10000 ledger events; the join in the checker needs the first ones."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("digest", HERE / "wsl" / "digest.py")
        digest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(digest)
        root = Path(tempfile.mkdtemp())
        try:
            (root / "admission.events.jsonl").write_text('{"event": "a"}\n' * 10001 + '{"event": "last"}\n', encoding="utf-8")
            final = dict(events=[dict(event="late")] * 10000)
            self.assertEqual(digest.admission_events(root, final), dict(total=10002, cap=10000, kept=10000, capped=True))
            self.assertEqual(digest.admission_events(Path(root) / "nowhere", dict(events=[1, 2])), dict(total=2, cap=10000, kept=2, capped=False))
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ParseJsonTests(unittest.TestCase):
    def test_trailing_commas_comments_and_python_spelling_are_read(self):
        from tuning import roles
        self.assertEqual(roles.parse_json('{"a": [1, 2,], // c\n "b": {"c": 3, },}'), {"a": [1, 2], "b": {"c": 3}})
        self.assertEqual(roles.parse_json("{'a': False, 'b': None}"), {"a": False, "b": None})
        with self.assertRaises(ValueError):
            roles.parse_json("[1, 2")


class ModelRecordTests(unittest.TestCase):
    def test_the_model_a_task_ran_on_is_read_from_opencode_not_assumed_from_the_role(self):
        """The provider is the user's gateway, called "kimi" for GLM too; opencode's own default is a Kimi model."""
        import sqlite3
        from tuning import llm
        root = Path(tempfile.mkdtemp())
        try:
            db = root / "opencode.db"
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, data TEXT)")
            connection.execute("CREATE TABLE session_v2 (id TEXT, model TEXT)")
            glm = dict(providerID="kimi", id="zhipu/glm-5.4", variant="high")
            kimi = dict(providerID="kimi", id="moonshot/kimi-k3.1-pro")
            rows = [("ses_a", 100_000, glm), ("ses_a", 200_000, glm), ("ses_a", 900_000, kimi),   # the last one is a later task's
                    ("ses_b", 100_000, kimi), ("ses_c", 100_000, None)]
            for index, (session, created, model) in enumerate(rows):
                connection.execute("INSERT INTO session_message VALUES (?, ?, 'assistant', ?, ?, 0, ?)",
                                   (str(index), session, index, created, json.dumps(dict(role="assistant", model=model))))
            connection.execute("INSERT INTO session_v2 VALUES ('ses_a', ?)", (json.dumps(glm),))
            connection.execute("INSERT INTO session_v2 VALUES ('ses_b', ?)", (json.dumps(kimi),))
            connection.execute("INSERT INTO session_v2 VALUES ('ses_d', NULL)")
            connection.commit()
            connection.close()

            self.assertEqual(llm.session_models("ses_a", 95, 240, db_path=db),
                             {"kimi/zhipu/glm-5.4#high": 2})
            self.assertEqual(llm.session_models("ses_b", 95, 240, db_path=db), {"kimi/moonshot/kimi-k3.1-pro#default": 1})
            self.assertEqual(llm.session_models("ses_c", 95, 240, db_path=db), {})
            self.assertIsNone(llm.session_models(None, 95, 240, db_path=db))
            self.assertIsNone(llm.session_models("ses_a", 95, 240, db_path=root / "nowhere.db"))
            self.assertEqual(llm.session_model_index(db_path=db),
                             {"ses_a": "kimi/zhipu/glm-5.4#high", "ses_b": "kimi/moonshot/kimi-k3.1-pro#default"})

            family = core.model_family
            self.assertEqual(family({"kimi/zhipu/glm-5.4#high": 3}), "glm")
            self.assertEqual(family({"kimi/zhipu/glm-5.4#high": 3, "kimi/glm-5.3#high": 1}), "glm")
            self.assertEqual(family({"kimi/moonshot/kimi-k3.1-pro#default": 1}), "kimi")
            self.assertEqual(family({"kimi/kimi-k3#default": 1}), "kimi")
            self.assertEqual(family(None), "glm")

            state = core.initial_state("x")
            state["tokens"] = {"glm": dict(input=10, output=1, reasoning=1, calls=1, by_model={})}
            state["tasks"] = {"proposer_g1_A": dict(status="ok", session_id="ses_a", models={"kimi/zhipu/glm-5.4#high": 2}),
                              "redteam_c0001": dict(status="ok", session_id="ses_b"),
                              "proposer_g1_B": dict(status="ok", session_id="ses_z")}
            original = llm.OPENCODE_DB
            llm.OPENCODE_DB = db
            try:
                used, unverified = report.models_actually_used(state)
            finally:
                llm.OPENCODE_DB = original
            self.assertEqual(used, {"glm-5.4（high 档）": 1, "kimi-k3.1-pro": 1})
            self.assertEqual(unverified, 1)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class StoreTests(unittest.TestCase):
    def test_state_round_trip_and_ledger(self):
        root = Path(tempfile.mkdtemp())
        try:
            store_ = store.Store(root)
            state = core.initial_state("abc")
            store_.save(state)
            self.assertEqual(store_.load()["base_commit"], "abc")
            store_.append(dict(kind="a", value=1))
            store_.append(dict(kind="b", value=2))
            self.assertEqual([e["kind"] for e in store_.events()], ["a", "b"])
            self.assertEqual(len(store_.events("a")), 1)
            with self.assertRaises(TimeoutError):
                with store.Lock(root / "l.lock", timeout=0.1):
                    with store.Lock(root / "l.lock", timeout=0.1):
                        pass
        finally:
            shutil.rmtree(root, ignore_errors=True)


class DaemonTests(unittest.TestCase):
    def test_open_tier_follows_the_ladder(self):
        state = core.initial_state("x")
        for rung, tier in ((0, 0), (3, 0), (4, 1), (5, 2), (8, 2)):
            state["ladder"] = rung
            self.assertEqual(core.open_tier(state), tier, rung)

    def test_new_run_spec(self):
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            run_id = daemon.new_run("408", "light", "baseline")
            remote = json.loads((root / "runs" / run_id / "spec.json").read_text(encoding="utf-8"))["remote"]
            self.assertEqual(remote["bench"], config.WORKLOADS["408"]["bench"])
            self.assertTrue(remote["export_dir"].startswith("/mnt/"))
            self.assertTrue(remote["base_manifest"].endswith("base_manifest.json"))
            self.assertEqual(remote["strategy"], False)
            self.assertEqual(remote["heavy_spread"], None)
            # A candidate: the strategy harness, and the spread build when its policy asks for it.
            run_id = daemon.new_run("540", "candidate", "screen", policy={"admission": {"bandwidth_permits": True},
                                                                          "launch": {"heavy_spread": "10"}})
            remote = json.loads((root / "runs" / run_id / "spec.json").read_text(encoding="utf-8"))["remote"]
            self.assertTrue(remote["strategy"])
            self.assertEqual(remote["heavy_spread"], "10")
            self.assertEqual(daemon.state["runs_by_kind"], dict(llm=0, param=0))
            stress = daemon.new_run("bw10_540", "light", "stress_baseline", stress="bw10_540")
            remote = json.loads((root / "runs" / stress / "spec.json").read_text(encoding="utf-8"))["remote"]
            self.assertTrue(remote["input_dir"].endswith("/stress/bw10_540/input"))
            self.assertEqual(core.launch_of({"launch": {"heavy_spread": "off"}}), None)
            self.assertEqual(core.launch_of({"launch": {"heavy_spread": 5}}), None)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_initial_state_is_complete(self):
        state = core.initial_state("x")
        for key in ("phase", "baseline", "factory", "capabilities", "noise_bands", "candidates", "gen", "meta", "map",
                    "ladder", "stall", "tfs_unavailable"):
            self.assertIn(key, state)
        self.assertEqual(state["phase"], "stage0")
        self.assertEqual(state["stage0"]["step"], "baseline")
        json.dumps(state)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.daemon = core.Daemon(self.root)
        self.daemon.state = core.initial_state("x")
        self.digest = dict(reference=dict(mean_ttft_s=0.8, makespan_s=9.0, compute_floor_s=9.0, link_floor_s=5.0))
        for workload in W:
            runs = []
            for ttft, makespan in ((2.0, 11.0), (2.1, 11.5)):
                run_id = "b_%s_%d" % (workload, len(runs))
                write_json(self.root / "runs" / run_id / "result.json", dict(status="done", digest=self.digest))
                runs.append(run_id)
            self.daemon.state["baseline"][workload] = dict(light=dict(ttft=[2.0, 2.1], makespan=[11.0, 11.5], runs=runs),
                                                           tfs=dict(ttft=[1.9], makespan=[10.3], runs=[]))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def factory(self, factor_ttft, factor_mk, arm="bandwidth"):
        self.daemon.state["factory"][arm] = {
            workload: dict(ttft=[2.0 * factor_ttft, 2.1 * factor_ttft], makespan=[11.0 * factor_mk, 11.5 * factor_mk], runs=[])
            for workload in W}

    def test_bounds_from_measured_baselines(self):
        report.write_bounds(self.daemon)
        bounds = self.daemon.state["bounds"]["408"]
        self.assertAlmostEqual(bounds["light_makespan"], 11.25)
        self.assertAlmostEqual(bounds["light_ttft"], 2.05)
        self.assertAlmostEqual(bounds["no_contention_makespan"], 9.0)
        self.assertAlmostEqual(bounds["floor_makespan"], 9.0)
        # The noise band comes from the reference arms' repeated runs, never below the floor.
        band = self.daemon.state["noise_bands"]["408"]
        self.assertAlmostEqual(band["ttft"], evaluator.relative_sd([2.0, 2.1]))
        self.assertAlmostEqual(band["makespan"], evaluator.relative_sd([11.0, 11.5]))

    def test_reference_is_the_champion_then_the_best_factory_arm_then_light(self):
        reference, incumbent = report.reference_series(self.daemon.state)
        self.assertIsNone(incumbent)
        self.assertAlmostEqual(reference["408"]["ttft"][0], 2.0)
        self.factory(0.9, 0.95, "bandwidth")
        self.factory(0.8, 0.95, "snapshot-tfs")
        best = report.best_factory(self.daemon.state)
        self.assertEqual(best["arm"], "snapshot-tfs")
        reference, incumbent = report.reference_series(self.daemon.state)
        self.assertEqual(incumbent, "factory:snapshot-tfs")
        self.assertAlmostEqual(reference["408"]["ttft"][0], 1.6)
        self.assertEqual([row["arm"] for row in report.factory_scores(self.daemon.state)], ["snapshot-tfs", "bandwidth"])
        # An arm without every workload is not a reference.
        del self.daemon.state["factory"]["snapshot-tfs"]["coldchat540"]
        self.assertEqual(report.best_factory(self.daemon.state)["arm"], "bandwidth")
        self.daemon.state["candidates"]["c0007"] = dict(id="c0007", kind="param", status="champion", runs={
            w: dict(confirm=[dict(run="r", ttft=1.0, makespan=9.0)]) for w in W})
        self.daemon.state["champion"] = "c0007"
        reference, incumbent = report.reference_series(self.daemon.state)
        self.assertEqual(incumbent, "c0007")

    def test_generation_report_shows_where_each_candidate_helped_and_hurt(self):
        """The meta-strategist writes lessons from this report; one sentence per candidate is not enough."""
        self.daemon.state["gen"] = dict(n=1, step="close")
        self.daemon.state["meta"] = {}
        self.daemon.state["operator_notes"] = [dict(at="2026-11-26 04:06:10", text="回放改为一次一轮")]
        for workload in W:
            self.daemon.state["baseline"][workload] = dict(light=dict(ttft=[2.0] * 4, makespan=[10.0] * 4, runs=[]))
        runs = {workload: dict(screen=[dict(run="r_%s" % workload, ttft=2.0 * (1 - shift), makespan=10.0 * (1 + shift), stress=None)])
                for workload, shift in zip(W, (0.10, 0.10, -0.20, 0.10, 0.10))}
        card = dict(name="需求预算闸门 | 回填", mechanism=dict(signal=["demand_sum"], action=["admit", "hold"], timing=["arrival"],
                                                              feedback=["open_loop"]),
                    params=dict(**{"admission.permit_budget_factor": dict(value=1.15, min=1.0, max=1.2)}),
                    causal="在持需求之和超出链路", failure="链路没有富余时回退")
        self.daemon.state["candidates"]["c0001"] = dict(
            id="c0001", kind="llm", gen=1, status="rejected", card=card, runs=runs, score=-0.05, level=1, reason="第 1 级淘汰")
        self.daemon.state["candidates"]["c0002"] = dict(id="c0002", kind="llm", gen=1, status="rejected", card=dict(name="x"), runs={}, reason="门禁未过")
        path = report.write_generation_report(self.daemon)
        text = (self.root / path).read_text(encoding="utf-8")
        self.assertIn("## 本代候选的逐负载结果", text)
        self.assertIn("| synthetic720 | -20.0% | +20.0% | 1 | 是 |", text)
        self.assertIn("| 408 | +10.0% | -10.0% | 1 | 是 |", text)
        # The mechanism, the parameters and the proposer's own reasoning, so that nothing is inferred from a name.
        self.assertIn("demand_sum × admit/hold · arrival · open_loop | admission.permit_budget_factor=1.15 |", text)
        self.assertIn("需求预算闸门 \\| 回填", text)
        self.assertIn("原因链：在持需求之和超出链路", text)
        self.assertIn("预设的失败形态：链路没有富余时回退", text)
        self.assertIn("## 评价规则（冻结，不能修改；写在这里，免得靠猜）", text)
        self.assertIn("排序分 = 0.5 ×（各负载得分的平均值）+ 0.5 ×（最差负载的得分）", text)
        self.assertIn("第 1 级（每个负载 1 轮）", text)
        # A candidate without a card is left out of the per-workload and self-description sections.
        self.assertEqual(text.count("### c0002（x）"), 1)
        # A pipe inside a name must not split the row into extra columns.
        self.assertEqual(report.table(["候选", "机制"], [["c0003", "窗口 | 豁免"]]),
                         "| 候选 | 机制 |\n|---|---|\n| c0003 | 窗口 \\| 豁免 |")
        self.assertIn("- 2026-11-26 04:06:10：回放改为一次一轮", text)
        # The proposers' context carries the same note.
        report.write_context(self.daemon, 1, "A")
        context = (self.root / "digest" / "gen_1" / "context_A.md").read_text(encoding="utf-8")
        self.assertIn("回放改为一次一轮", context)

    def test_dashboard_renders_from_an_empty_state(self):
        report.Dashboard(self.daemon).render()
        page = (self.root / "dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn("读调度策略自动调优看板", page)
        self.assertIn("机制地图", page)
        self.assertIn("出厂参考", page)
        # A page that stops being redrawn must say so itself: the daemon may be down.
        self.assertNotIn("RENDERED_MS", page)
        self.assertRegex(page, r"Date\.now\(\) - \d{13}\)")
        self.assertRegex(page, r"更新于 \d\d:\d\d:\d\d")

    def test_params_digest_lists_every_knob(self):
        text = report.params_markdown(frozenset({"bandwidth", "snapshot", "heavy_spread"}))
        for key in config.PARAMS:
            self.assertIn(key, text)
        self.assertIn("heavy_spread", text)
        self.assertIn('"launch"', text)


class SignatureVocabulary(unittest.TestCase):
    def test_card_vocabulary_matches_the_digest_paths(self):
        # A metric the card may promise must be something the gate can look up, and vice versa.
        # The two client-side metrics come from the run summary instead of the digest.
        client_side = {"mean_ttft_s", "makespan_s"}
        self.assertEqual(set(config.SIGNATURE_METRICS) - client_side, set(gates.METRIC_PATHS))
        self.assertTrue(client_side <= set(config.SIGNATURE_METRICS))

    def test_every_promisable_metric_exists_in_the_digest_code(self):
        """``wsl/digest.py`` returns these keys; a renamed key would silently fail every promise."""
        source = (HERE / "wsl" / "digest.py").read_text(encoding="utf-8")
        for metric, (section, key) in gates.METRIC_PATHS.items():
            if metric in ("mean_ttft_s", "makespan_s"):
                continue  # client-side metrics, read from the summary
            if key is None:
                self.assertRegex(source, r"\b%s=" % re.escape(section), metric)  # a top-level scalar
                continue
            self.assertRegex(source, r"%s=dict\(" % re.escape(section), metric)
            self.assertRegex(source, r"\b%s=" % re.escape(key), metric)

    def test_promises_are_read_in_the_digest_spelling_and_unreadable_ones_are_left_out(self):
        """Generation 2 of the first real run lost both proposals at the gate: the metrics were spelled
        as the digests show them (overload.overload_s, permits.denied_count) and one direction was "flat"."""
        def card(signature):
            return dict(name="x", tier=0, mechanism=dict(signal=["demand_sum"], action=["admit"], timing=["schedule"], feedback=["closed_loop"]),
                        params={}, causal="因果链说明文字需要足够长才能通过检查，这里是凑长度的说明文字。",
                        signature=signature,
                        failure="失效模式的说明文字也需要足够长才能通过检查，这里是凑长度的说明文字。",
                        protection="保护机制的说明文字也需要足够长才能通过检查，这里是凑长度的说明文字。")
        promises = [dict(workload="synthetic720", metric="overload.overload_s", direction="down"),
                    dict(workload="*", metric="permits.denied_count", direction="up"),
                    dict(workload="408", metric="completion_s", direction="flat"),
                    dict(workload="mooncake", metric="bogus", direction="sideways"),
                    dict(workload="*", metric="workers.starved_idle_s", direction="higher")]
        value = card(promises)
        result = gates.check_card(value, 0)
        self.assertTrue(result.passed, result.issues)
        self.assertTrue(any("读不懂、已忽略" in text for text in result.warnings), result.warnings)
        self.assertEqual(value["signature"], [dict(workload="synthetic720", metric="overload_s", direction="down"),
                                              dict(workload="*", metric="denied", direction="up"),
                                              dict(workload="408", metric="makespan_s", direction="flat"),
                                              dict(workload="*", metric="starved_idle_s", direction="up")])
        value = card([dict(workload="*", metric="bogus", direction="down")])
        self.assertTrue(any("没有一项读得懂" in issue for issue in gates.check_card(value, 0).issues))
        self.assertEqual(gates.check_card(card([dict(workload="408", metric="read_stretch_p95", direction="down")]), 0).issues, [])
        # "flat" is kept while the quantity stays within 2% of the reference.
        value = card([dict(workload="*", metric="idle_s", direction="flat"), dict(workload="*", metric="overload_s", direction="down")])
        digest = lambda overload, idle: {"overload": {"overload_s": overload}, "workers": {"idle_s": idle}}  # noqa: E731
        pairs = {w: dict(cand=digest(2.0, 6.1), ref=digest(4.0, 6.0)) for w in W}
        self.assertEqual(gates.signature_check(value, pairs), (["* 上 idle_s 变化不大", "* 上 overload_s 变小"], []))
        # ... and missed where it moved by more than 2%. (A "*" promise is kept when half the workloads keep it.)
        pairs["408"] = dict(cand=digest(2.0, 6.5), ref=digest(4.0, 6.0))
        value = card([dict(workload="408", metric="idle_s", direction="flat"), dict(workload="*", metric="overload_s", direction="down")])
        self.assertEqual(gates.signature_check(value, pairs), (["* 上 overload_s 变小"], ["408 上 idle_s 变化不大"]))


class LadderRungs(unittest.TestCase):
    def test_the_second_tier_opens_on_the_ladder_and_everything_still_renders(self):
        """The first defect of the previous run: three places read ``config.TIER2``, which never existed
        (the dictionary lives in scope.TIER2). It only showed once the ladder reached rung 3."""
        from tuning.search import Finalizer
        root = Path(tempfile.mkdtemp())
        try:
            daemon = core.Daemon(root)
            daemon.state = core.initial_state("x")
            daemon.state["ladder"] = 5
            self.assertEqual(core.open_tier(daemon.state), 2)
            self.assertEqual(report.scope_tiers(daemon.state), ["逐层预取深度", "等待队列的基础排序"])
            report.write_context(daemon, 3, "A")
            self.assertIn("已放开的第二梯队：逐层预取深度、等待队列的基础排序",
                          (root / "digest" / "gen_3" / "context_A.md").read_text(encoding="utf-8"))
            self.assertIn("第二梯队 3：等待队列的基础排序", report.ladder_html(daemon.state, daemon))
            # The final report names the tier-2 parts a champion used.
            daemon.state["champion"] = "c0001"
            daemon.state["candidates"]["c0001"] = dict(id="c0001", kind="llm", gen=4, tier=2, card=dict(name="x"), runs={})
            self.assertIn("第二梯队用到的部分：逐层预取深度、等待队列的基础排序", Finalizer(daemon).report())
            # The Rust side never opens, however far the ladder goes.
            daemon.state["ladder"] = 9
            self.assertEqual(report.scope_tiers(daemon.state), ["逐层预取深度", "等待队列的基础排序"])
        finally:
            shutil.rmtree(root, ignore_errors=True)


class ParamSearchTests(unittest.TestCase):
    def state_with_factory(self):
        state = core.initial_state("x")
        for workload in W:
            state["baseline"][workload] = dict(light=dict(ttft=[2.0, 2.1], makespan=[10.0, 10.2], runs=[]))
        state["factory"] = {
            "bandwidth": {w: dict(ttft=[1.8, 1.9], makespan=[9.5, 9.6], runs=[]) for w in W},
            "snapshot-tfs": {w: dict(ttft=[1.6, 1.7], makespan=[9.0, 9.1], runs=[]) for w in W},
            "snapshot-light": {w: dict(ttft=[1.9, 2.0], makespan=[9.8, 9.9], runs=[]) for w in W},
        }
        return state

    def test_the_plan_starts_from_the_best_factory_arm_and_moves_one_knob_at_a_time(self):
        state = self.state_with_factory()
        plan = param_search.plan(state, frozenset({"bandwidth", "snapshot"}))
        first = plan[0]
        self.assertEqual(first["base_name"], "出厂 带宽加权准入 + 上报感知")
        self.assertEqual(first["policy"]["admission"]["bandwidth_permits"], True)
        self.assertEqual(first["policy"]["admission"]["prefill_bandwidth_selection"], True)
        key, value = next(iter(first["moves"].items()))
        self.assertEqual(first["policy"]["admission"][key.rsplit(".", 1)[-1]], value)
        self.assertEqual(len(first["moves"]), 1)
        # The post-denial light limit is swept first, with the value c0004 reached indirectly besides the ends.
        self.assertEqual(param_search.PRIORITY[0], "admission.light_limit_factor")
        self.assertEqual([item["moves"] for item in plan[:4]],
                         [{"admission.light_limit_factor": 0.25}, {"admission.light_limit_factor": 0.0},
                          {"admission.light_limit_factor": 2.0}, {"admission.fair_share_factor": 0.5}])
        keys = [list(item["moves"])[0] for item in plan if item["base"] == first["base"]]
        self.assertEqual(keys.count("admission.quantile"), 5)          # 0.6, 0.8, 0.9, then the ends 0.5 and 0.95
        self.assertEqual(keys.count("admission.light_pick"), 2)        # smallest, earliest
        self.assertEqual(keys.count("launch.heavy_spread"), 0)         # no build on this machine
        # Under force_light nothing is a heavy read: the classification and ledger knobs change nothing.
        light = [list(item["moves"])[0] for item in plan if item["base_name"].endswith("全轻读")]
        self.assertNotIn("admission.fair_share_factor", light)
        self.assertIn("admission.headroom_factor", light)
        self.assertEqual(len({param_search.policy_key(item["policy"]) for item in plan}), len(plan))

    def test_a_champion_is_the_first_base_and_tried_policies_are_not_repeated(self):
        state = self.state_with_factory()
        policy = dict(admission=dict(bandwidth_permits=True, fair_share_factor=2.0), launch=dict(heavy_spread="10"))
        state["champion"] = "c0009"
        state["candidates"]["c0009"] = dict(id="c0009", kind="param", status="champion", policy=policy, runs={})
        state["candidates"]["c0010"] = dict(id="c0010", kind="param", status="rejected", base=param_search.policy_key(policy),
                                            moves={"admission.permit_budget_factor": 0.5}, policy=dict(
                                                admission=dict(bandwidth_permits=True, fair_share_factor=2.0, permit_budget_factor=0.5),
                                                launch=dict(heavy_spread="10")), runs={})
        plan = param_search.plan(state, frozenset({"bandwidth", "snapshot", "heavy_spread"}))
        self.assertEqual(plan[0]["base_name"], "冠军 c0009")
        moves = [item["moves"] for item in plan if item["base"] == plan[0]["base"]]
        self.assertIn({"launch.heavy_spread": "5"}, moves[:14])
        self.assertNotIn({"launch.heavy_spread": "10"}, moves)
        self.assertNotIn({"admission.permit_budget_factor": 0.5}, moves)
        self.assertIn({"admission.permit_budget_factor": 1.2}, moves)
        self.assertIn({"admission.fair_share_factor": 0.5}, moves)      # the champion's own value is not repeated

    def test_fine_values_and_pairs_follow_what_worked(self):
        state = self.state_with_factory()
        base = param_search.policy_key(config.FACTORY_ARMS["snapshot-tfs"]["policy"])
        def tried(moves, level, score):
            cid = "c%04d" % (len(state["candidates"]) + 1)
            policy = json.loads(json.dumps(config.FACTORY_ARMS["snapshot-tfs"]["policy"]))
            for key, value in moves.items():
                param_search._set(policy, key, value)
            state["candidates"][cid] = dict(id=cid, kind="param", status="rejected" if level < 2 else "confirm", base=base,
                                            moves=moves, policy=policy, level=level, score=score, runs={})
        tried({"admission.permit_budget_factor": 0.5}, 2, 0.2)
        tried({"admission.permit_budget_factor": 1.2}, 1, -0.1)
        tried({"admission.fair_share_factor": 4.0}, 2, 0.15)
        plan = param_search.plan(state, frozenset({"bandwidth", "snapshot"}))
        moves = [item["moves"] for item in plan if item["base"] == base]
        self.assertIn({"admission.permit_budget_factor": 0.707107}, moves)      # geometric midpoint of 0.5 and 1
        self.assertIn({"admission.fair_share_factor": 2.0}, moves)              # geometric midpoint of 1 and 4
        # Both knobs passed level 2: their best values are combined, once, whichever base lists the policy first.
        combined = {param_search.policy_key(param_search._apply(config.FACTORY_ARMS["snapshot-tfs"]["policy"],
                                                                {"admission.permit_budget_factor": 0.5, "admission.fair_share_factor": 4.0}))}
        keys = [param_search.policy_key(item["policy"]) for item in plan]
        self.assertEqual(keys.count(next(iter(combined))), 1)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(param_search.fine_values("admission.quantile", {}, 0.5), [])
        self.assertEqual(param_search.coarse_values("admission.max_heavy_permits", {}), [1, 2, 4])
        self.assertEqual(param_search.coarse_values("admission.max_heavy_permits", {"admission": {"max_heavy_permits": 2}}), [0, 4])
        self.assertEqual(param_search.coarse_values("admission.heavy_needs_quantile", {}), [False])

    def test_card_of_a_parameter_candidate_passes_the_gate(self):
        card = param_search.card_for("出厂 X", {"admission.light_pick": "smallest", "admission.permit_budget_factor": 0.9})
        self.assertEqual(gates.check_card(card, 0).issues, [])
        self.assertEqual(card["params"]["admission.light_pick"], dict(value="smallest", choices=["largest_fit", "smallest", "earliest"]))


class GitBookkeeping(unittest.TestCase):
    def setUp(self):
        import subprocess
        from types import SimpleNamespace
        from tuning import gitops
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "ws" / "repo"
        self.repo.mkdir(parents=True)
        def git(*args):
            return subprocess.run(["git", "-C", str(self.repo)] + list(args), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
        git("init", "-q", "-b", gitops.BRANCH)
        for key, value in (("user.name", "t"), ("user.email", "t@localhost"), ("core.autocrlf", "false")):
            git("config", key, value)
        (self.repo / "README").write_text("x\n", encoding="utf-8")
        git("add", "README")
        git("commit", "-q", "-m", "base")
        self.git = git
        self.gitops = gitops
        self.daemon = SimpleNamespace(ws=self.tmp / "ws", state=dict(
            champion=None, ladder=0, parallel=1, runs_total=10, runs_ok=9, runs_failed=1, tokens={}, history=[],
            meta=dict(allocation=None, hypotheses=[], lessons_md="")))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def summary(self, generation):
        source = self.daemon.ws / "generations" / ("gen_%d" % generation)
        source.mkdir(parents=True, exist_ok=True)
        (source / "report.md").write_text("# %d\n" % generation, encoding="utf-8")

    def committed(self):
        return self.git("log", "--format=%s").stdout.strip().splitlines()

    def test_a_summary_an_earlier_pass_left_behind_goes_in_with_the_next_one(self):
        """Generation 4 of the first real run stayed untracked, and the daemon could only say that the
        worktree was not clean."""
        original = self.gitops._sync
        self.gitops._sync = lambda repo: ""
        try:
            self.summary(4)
            (self.repo / "scripts/tuning/generations/gen_4").mkdir(parents=True)
            (self.repo / "scripts/tuning/generations/gen_4/report.md").write_text("left behind\n", encoding="utf-8")
            self.summary(5)
            self.gitops.record_generation(self.daemon, 5)
        finally:
            self.gitops._sync = original
        self.assertEqual(len(self.committed()), 2)
        self.assertIn("补上之前没提交成的小结", self.committed()[0])
        self.assertEqual(self.git("status", "--porcelain").stdout, "")
        self.assertTrue((self.repo / "scripts/tuning/generations/gen_5/summary.json").exists())

    def test_git_failures_say_what_git_said(self):
        original = self.gitops._sync
        calls = []
        self.gitops._sync = lambda repo: calls.append(repo) or ""
        try:
            self.summary(7)
            self.gitops.record_generation(self.daemon, 7)
        finally:
            self.gitops._sync = original
        self.assertEqual(len(calls), 1)
        problem = self.gitops._commit(self.repo, ["scripts/tuning/generations/nope"], "x")
        self.assertTrue(problem.startswith("git add 失败"), problem)
        self.assertIn("nope", problem)
        self.assertEqual(len(self.committed()), 2)
        # Nothing new, nothing to commit, no complaint.
        self.assertEqual(self.gitops._commit(self.repo, ["scripts/tuning/generations"], "again"), "")


if __name__ == "__main__":
    unittest.main()
