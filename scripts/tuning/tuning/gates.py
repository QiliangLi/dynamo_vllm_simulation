"""Static gates a candidate must pass before any real run (previous design, sections 6, 9 and 11;
docs/新策略自动调优任务说明-20261128.md, sections 3.1 and 6.1).

A candidate is a directory: ``card.json`` (what and why), ``policy.json`` (config it sets),
``overlay/`` (package files it replaces or adds), and, when it has code, ``tests/`` (unittest
files run against the patched harness). ``static_gate`` reads all of it and reports issues; it
never runs anything.
"""
import hashlib
import json
from pathlib import Path

from . import scope
from .config import ACTIONS, FEEDBACKS, PARAMS, SIGNATURE_METRICS, SIGNALS, SWITCHES, TIMINGS, WORKLOADS

METRIC_PATHS = {"overload_s": ("overload", "overload_s"), "near_overload_s": ("overload", "near_overload_s"),
                "layer_overload_s": ("overload", "layer_overload_s"), "saturated_s": ("overload", "saturated_s"),
                "peak_demand_GBs": ("overload", "peak_demand_GBs"), "link_utilization": ("overload", "link_utilization"),
                "read_stretch_median": ("overload", "read_stretch_median"), "read_stretch_p95": ("overload", "read_stretch_p95"),
                "idle_s": ("workers", "idle_s"), "starved_idle_s": ("workers", "starved_idle_s"),
                "longest_idle_s": ("workers", "longest_idle_s"), "busy_s": ("workers", "busy_s"),
                "read_wait_s": ("read_wait_s", None), "first_layer_wait_mean_s": ("first_layer_wait_mean_s", None),
                "blocked_total_s": ("permits", "blocked_total_s"), "blocked_requests": ("permits", "blocked_requests"),
                "denied": ("permits", "denied"), "peak_held": ("permits", "peak_held"), "heavy_hints": ("permits", "heavy_hints"),
                "admission_wait_mean_s": ("waits", "admission_mean_s"),
                "light_ttft_mean_s": ("ttft_by_kind", "light"), "heavy_ttft_mean_s": ("ttft_by_kind", "heavy")}
CARD_KEYS = ("name", "tier", "mechanism", "params", "causal", "signature", "failure", "protection")


class GateResult:
    def __init__(self):
        self.issues = []
        self.warnings = []
        self.allow_lines = []
        self.files = {}
        self.params = {}

    @property
    def passed(self):
        return not self.issues

    def as_dict(self):
        return dict(passed=self.passed, issues=self.issues, warnings=self.warnings,
                    allow_lines=self.allow_lines, files=sorted(self.files), params=sorted(self.params))


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def candidate_files(cand_dir):
    """Every file of a candidate directory, as {relative path: sha256}."""
    out = {}
    for path in sorted(Path(cand_dir).rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and not path.name.endswith(".pyc") \
                and path.name not in ("helper.log", "manifest.json", "unittest.txt", "gate.json", "smoke.json"):
            out[str(path.relative_to(cand_dir)).replace("\\", "/")] = _digest(path)
    return out


def write_manifest(cand_dir):
    (Path(cand_dir) / "manifest.json").write_text(
        json.dumps(candidate_files(cand_dir), indent=1, sort_keys=True) + "\n", encoding="utf-8")


def manifest_changes(cand_dir):
    """Files that differ from the recorded manifest, and manifest entries that vanished."""
    path = Path(cand_dir) / "manifest.json"
    if not path.exists():
        return []
    recorded = _read_json(path)
    current = candidate_files(cand_dir)
    return sorted(k for k, v in recorded.items() if current.get(k) != v)


def load_policy(cand_dir):
    path = Path(cand_dir) / "policy.json"
    return _read_json(path) if path.exists() else {}


def load_card(cand_dir):
    path = Path(cand_dir) / "card.json"
    if not path.exists():
        return None, ["card.json 不存在"]
    try:
        card = _read_json(path)
    except ValueError as error:
        return None, ["card.json 不是合法 JSON：%s" % error]
    if not isinstance(card, dict):
        return None, ["card.json 必须是一个对象"]
    return card, []


def _get_path(policy, dotted):
    node = policy
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None, False
        node = node[part]
    return node, True


def _set_path(policy, dotted, value):
    node = policy
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def card_tier(card, max_tier):
    """The tier a candidate declares, clamped to what is open."""
    tier = card.get("tier") if isinstance(card, dict) else 0
    return tier if isinstance(tier, int) and not isinstance(tier, bool) and 0 <= tier <= max_tier else 0


def check_card(card, max_tier):
    """Schema, mechanism tags, parameter ranges and signature promises."""
    result = GateResult()
    add = result.issues
    missing = [key for key in CARD_KEYS if key not in card]
    if missing:
        add.append("card.json 缺少字段：%s" % "、".join(missing))
        return result
    if not isinstance(card["name"], str) or not card["name"].strip():
        add.append("name 不能为空")
    tier = card["tier"]
    if not isinstance(tier, int) or isinstance(tier, bool) or tier < 0:
        add.append("tier 必须是不小于 0 的整数（0 表示只用核心范围）")
    elif tier > max_tier:
        add.append("card.tier=%d，但第二梯队目前只放开到第 %d 档" % (tier, max_tier))
    mechanism = card["mechanism"]
    for axis, vocabulary in (("signal", SIGNALS), ("action", ACTIONS), ("timing", TIMINGS), ("feedback", FEEDBACKS)):
        tags = mechanism.get(axis) if isinstance(mechanism, dict) else None
        if not isinstance(tags, list) or not tags or any(tag not in vocabulary for tag in tags):
            add.append("mechanism.%s 必须是非空列表，取值限于 %s" % (axis, "/".join(vocabulary)))
    for key in ("causal", "failure", "protection"):
        if not isinstance(card[key], str) or len(card[key].strip()) < 20:
            add.append("%s 至少要用 20 个字说清楚" % key)
    params = card["params"]
    if not isinstance(params, dict):
        add.append("params 必须是对象")
    else:
        for name, spec in params.items():
            if not isinstance(spec, dict):
                add.append("params[%s] 需要 value、min、max，或 value 与 choices" % name)
            elif isinstance(spec.get("choices"), list) and spec["choices"]:
                # A knob with a few values (an enum, a boolean) has no min and max.
                if spec.get("value") in spec["choices"]:
                    result.params[name] = spec
                else:
                    add.append("params[%s] 的 value 必须是 choices（%s）之一" % (name, "、".join(map(str, spec["choices"]))))
            else:
                numbers = all(isinstance(spec.get(k), (int, float)) and not isinstance(spec.get(k), bool) for k in ("value", "min", "max"))
                if not (numbers and spec["min"] <= spec["value"] <= spec["max"]):
                    add.append("params[%s] 需要 value、min、max 三个数，且 min <= value <= max" % name)
                else:
                    result.params[name] = spec
    if not isinstance(card.get("signature"), list) or not card["signature"]:
        add.append("signature 必须是非空列表：承诺哪些诊断量会往哪个方向变")
    else:
        dropped = normalize_signature(card)
        if not card["signature"]:
            add.append("signature 里没有一项读得懂，需要 workload（%s 或 *）、metric（%s）、direction（down/up/flat）；读不懂的有：%s"
                       % ("/".join(WORKLOADS), "/".join(SIGNATURE_METRICS), "；".join(dropped[:3])))
        elif dropped:
            # Generation 2 of the first real run lost both proposals to this: they had written the
            # metrics as the digests show them (overload.overload_s, permits.denied_count) and one
            # direction as "flat". What cannot be read is ignored and said; it does not cost the replay.
            result.warnings.append("signature 里读不懂、已忽略的项：%s" % "；".join(dropped[:5]))
    return result


# How a promised metric may be spelled besides its registered name: as the digests show it
# (``section.key``), or under a close variant.
METRIC_ALIASES = {
    "denied_count": "denied", "denials": "denied", "completion_s": "makespan_s", "makespan": "makespan_s",
    "ttft": "mean_ttft_s", "mean_ttft": "mean_ttft_s", "light": "light_ttft_mean_s", "heavy": "heavy_ttft_mean_s",
    "blocked": "blocked_requests", "idle": "idle_s", "overload": "overload_s",
}
DIRECTION_ALIASES = {
    "down": "down", "smaller": "down", "lower": "down", "decrease": "down", "减少": "down", "变小": "down",
    "up": "up", "larger": "up", "higher": "up", "increase": "up", "增加": "up", "变大": "up",
    "flat": "flat", "unchanged": "flat", "stable": "flat", "不变": "flat", "持平": "flat",
}


def normalize_metric(name):
    """The registered name of a promised metric, or None when it is none of them."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if name in SIGNATURE_METRICS:
        return name
    bare = name.rsplit(".", 1)[-1].strip()
    return METRIC_ALIASES.get(bare, bare if bare in SIGNATURE_METRICS else None)


def normalize_signature(card):
    """Rewrite the card's promises into the registered vocabulary. Returns the ones that cannot be read,
    which are left out."""
    kept, dropped = [], []
    for item in card.get("signature") or []:
        metric = normalize_metric(item.get("metric")) if isinstance(item, dict) else None
        workload = str(item.get("workload") or "*").strip() if isinstance(item, dict) else ""
        direction = DIRECTION_ALIASES.get(str(item.get("direction") or "").strip().lower()) if isinstance(item, dict) else None
        if metric and workload in list(WORKLOADS) + ["*"] and direction:
            kept.append(dict(workload=workload, metric=metric, direction=direction))
        else:
            dropped.append(json.dumps(item, ensure_ascii=False, default=str)[:120])
    card["signature"] = kept
    return dropped


def in_range(value, spec):
    """Is ``value`` inside the registered range of a knob, with the registered type?"""
    unit = spec["unit"]
    if unit == "bool":
        return isinstance(value, bool)
    if unit == "enum":
        return isinstance(value, str) and value in spec["range"]
    low, high = spec["range"]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return low <= value <= high and (unit != "count" or float(value).is_integer())


# Capabilities every harness of this branch has; only heavy_spread depends on the installed Dynamo build.
ALWAYS_AVAILABLE = frozenset({"bandwidth", "snapshot"})
SWITCH_OF_NEED = {"bandwidth": "admission.bandwidth_permits", "snapshot": "admission.prefill_bandwidth_selection"}


def check_values(policy, available=frozenset()):
    """Issues in the registered knobs a policy sets (section 3.1): type, range, and capabilities
    the machine does not have."""
    issues = []
    for key, spec in PARAMS.items():
        value, found = _get_path(policy, key)
        if not found:
            continue
        if not in_range(value, spec):
            issues.append("%s = %r 超出登记范围 %s（%s）" % (
                key, value, "、".join(str(v) for v in spec["range"]) if spec["unit"] in ("bool", "enum")
                else "%g 到 %g" % spec["range"], spec["meaning"]))
        elif spec.get("needs") and spec["needs"] not in available and spec["needs"] not in ALWAYS_AVAILABLE:
            issues.append("%s 需要 %s，本机的构建里没有" % (key, spec["needs"]))
    for key, spec in SWITCHES.items():
        value, found = _get_path(policy, key)
        if found and not isinstance(value, bool):
            issues.append("%s 必须是布尔值，现在是 %r" % (key, value))
    return issues


def ineffective_knobs(policy):
    """Registered knobs that are set away from the factory value but change nothing under this policy."""
    out = []
    for key, spec in PARAMS.items():
        value, found = _get_path(policy, key)
        switch = SWITCH_OF_NEED.get(spec.get("needs"))
        if not found or not switch or value == spec["factory"]:
            continue
        if not _get_path(policy, switch)[0]:
            out.append("%s 只在 %s 开启时起作用" % (key, switch))
    return out


def check_param_only(policy):
    """A candidate without code may only set the registered knobs and the three switches."""
    known = set(PARAMS) | set(SWITCHES)
    issues = []
    for section in ("admission", "routing_accounting", "request_profile"):
        values = policy.get(section)
        if not isinstance(values, dict):
            continue
        extra = sorted("%s.%s" % (section, key) for key in values if "%s.%s" % (section, key) not in known)
        if extra:
            issues.append("只改取值的候选只能设登记表里的参数和三个开关，这些键不在登记表里：%s" % extra)
    return issues


def static_gate(cand_dir, base_dir, max_tier, available=frozenset()):
    """Everything checkable without running the simulation.

    ``available``: capabilities the machine has, out of "bandwidth", "snapshot" and "heavy_spread".
    """
    cand_dir, base_dir = Path(cand_dir), Path(base_dir)
    card, errors = load_card(cand_dir)
    if errors:
        result = GateResult()
        result.issues.extend(errors)
        return result
    result = check_card(card, max_tier)
    add = result.issues
    tier = card_tier(card, max_tier)

    overlay_root = cand_dir / "overlay"
    overlay = {}
    if overlay_root.exists():
        overlay = {str(p.relative_to(overlay_root)).replace("\\", "/"): p
                   for p in overlay_root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    result.files = dict(overlay)
    policy = load_policy(cand_dir)
    if not overlay and not policy:
        add.append("覆盖层和 policy.json 都是空的：这个候选什么都没改")
    for rel in overlay:
        if rel.endswith(".rs"):
            add.append("%s 改到了路由评分的 Rust 侧：运行器目前不会重新编译 Dynamo，这样的改动不会生效，暂不接受" % rel)
    bad = scope.check_overlay_paths(overlay, tier)
    if bad:
        add.append("overlay 里有范围之外的文件：%s" % bad)
    bad = scope.check_policy(policy, tier)
    if bad:
        add.append("policy.json 里有范围之外的键：%s" % bad)
    add.extend("policy.json：" + text for text in check_values(policy, available))
    add.extend("policy.json：" + text for text in scope.check_launch(policy))
    result.warnings.extend("policy.json：" + text for text in ineffective_knobs(policy))
    code = any(rel.endswith(".py") for rel in overlay)
    if not code:
        add.extend("policy.json：" + text for text in check_param_only(policy))

    for rel, path in overlay.items():
        text = path.read_text(encoding="utf-8", errors="replace")
        base_path = base_dir / scope.PACKAGE / rel
        base_text = base_path.read_text(encoding="utf-8", errors="replace") if base_path.exists() else ""
        if rel.endswith(".py"):
            try:
                compile(text, rel, "exec")
            except SyntaxError as error:
                add.append("%s 语法错误：%s" % (rel, error))
            changed = scope.protected_functions_changed(base_text, text, rel)
            if changed:
                add.append("%s 改动了受保护的函数 %s，必须保持与基线一致" % (rel, "、".join(changed)))
        hard, allowed = scope.forbidden_lines(scope.added_source_lines(base_text, text))
        for line in hard[:12]:
            add.append("%s 新增了不允许的内容：%s" % (rel, line.strip()[:140]))
        result.allow_lines.extend("%s: %s" % (rel, line.strip()[:160]) for line in allowed)
        if base_path.exists() and base_text == text:
            result.warnings.append("%s 与基线完全相同" % rel)

    for name, spec in result.params.items():
        value, found = _get_path(policy, name)
        if not found:
            add.append("params[%s] 在 policy.json 里没有对应的键" % name)
        elif "choices" in spec:
            if value != spec["value"]:
                add.append("params[%s] 的 value 与 policy.json 里的值不一致" % name)
        elif isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value - spec["value"]) > 1e-9:
            add.append("params[%s] 的 value 与 policy.json 里的值不一致" % name)

    tests = sorted((cand_dir / "tests").glob("test_*.py")) if (cand_dir / "tests").exists() else []
    if code:
        if not tests:
            add.append("候选改了代码，但 tests/ 下没有 unittest 文件（test_*.py）")
        if not any("scale" in path.name.lower() for path in tests):
            add.append("缺少尺度不变性测试：tests/ 下要有一个文件名含 scale 的测试（设计第九节 G2）")
    return result


def signature_check(card, pairs):
    """G5: did the promised diagnostics move the promised way?

    ``pairs``: {workload: {cand: digest, ref: digest, cand_summary, ref_summary}}.
    Returns (kept, missed): the promises that were observed, and those that were not.
    """
    kept, missed = [], []
    normalize_signature(card)
    for item in card.get("signature", []):
        votes = []
        for name in ([item["workload"]] if item["workload"] != "*" else sorted(pairs)):
            pair = pairs.get(name)
            if not pair:
                continue
            metric = item["metric"]
            try:
                if metric in ("mean_ttft_s", "makespan_s"):
                    before, after = pair["ref_summary"][metric], pair["cand_summary"][metric]
                else:
                    section, key = METRIC_PATHS[metric]
                    before = pair["ref"][section] if key is None else pair["ref"][section][key]
                    after = pair["cand"][section] if key is None else pair["cand"][section][key]
            except (KeyError, TypeError):
                votes.append(False)
                continue
            direction = item["direction"]
            if direction == "down":
                votes.append(after < before * 0.98)
            elif direction == "up":
                votes.append(after > before * 1.02)
            else:   # flat: it was promised not to move; a reference of zero cannot move
                votes.append(before == 0 or abs(after - before) <= 0.02 * abs(before))
        text = "%s 上 %s 变%s" % (item["workload"], item["metric"], {"down": "小", "up": "大", "flat": "化不大"}.get(item["direction"], "?"))
        if votes and 2 * sum(votes) >= len(votes):
            kept.append(text)
        else:
            missed.append(text)
    return kept, missed
