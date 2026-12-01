"""Parameter candidates: values only, no code (docs/新策略自动调优任务说明-20261128.md, section 6.1).

``plan`` lists the parameter candidates worth a replay next, best first. It starts from the current
champion, or when there is none from the best factory arm, and moves one knob at a time across its
registered range (phase A). Around a knob that did something it adds finer values (phase B), then
pairs of the knobs that worked (phase C). A parameter candidate that passes level 2 becomes a base
itself. The plan is computed from the candidates' results, so it is called again after every replay;
``Search.tick_params`` puts its first untried entry into the queue whenever the queue is idle.
"""
import copy
import json
import math

from . import config, evaluator
from .report import baseline_series, factory_series, series

# Coarse sweeps go in this order: the knobs with the most leverage first. Reordered on 2026-11-30 after
# generation 1 of the first real run: fair_share_factor 4.0 lifted 408's TTFT by 19% without changing
# the classification (122 heavy hints against 120), which makes the post-denial light limit, not the
# share line, the lever to sweep first; and quantile 0.95 (c0003) gave up the gains on the long workloads.
PRIORITY = ("admission.light_limit_factor", "admission.fair_share_factor", "admission.heavy_needs_quantile",
            "admission.quantile", "admission.permit_budget_factor", "launch.heavy_spread",
            "admission.headroom_factor", "admission.max_heavy_permits", "routing_accounting.waiting_factor",
            "admission.light_pick", "admission.all_over_pick", "admission.snapshot_order",
            "admission.headroom_reserve_fraction", "admission.retry_interval_wall_s")
# First-pass values besides the ends of the range, for knobs whose interesting region is inside it.
# light_limit_factor 0.25 is what fair_share_factor 4.0 reached indirectly (1.56 GB/s against 6.25).
COARSE_EXTRA = {
    "admission.light_limit_factor": [0.25],
    "admission.quantile": [0.6, 0.8, 0.9],
}
# Knobs of the heavy-read classification and of the permit ledger. With force_light nothing is a heavy
# read, so they change nothing.
HEAVY_KNOBS = frozenset({
    "admission.fair_share_factor", "admission.quantile", "admission.heavy_needs_quantile",
    "admission.permit_budget_factor", "admission.max_heavy_permits", "admission.light_limit_factor",
    "admission.light_pick", "launch.heavy_spread"})
MECHANISM = {
    "launch.heavy_spread": dict(signal=["waiting_heavies"], action=["route"], timing=["arrival"], feedback=["open_loop"]),
    "routing_accounting.waiting_factor": dict(signal=["waiting_heavies"], action=["route"], timing=["arrival"], feedback=["open_loop"]),
    "admission.headroom_factor": dict(signal=["demand_sum"], action=["order"], timing=["schedule"], feedback=["closed_loop"]),
    "admission.headroom_reserve_fraction": dict(signal=["demand_sum"], action=["order"], timing=["schedule"], feedback=["closed_loop"]),
    "admission.all_over_pick": dict(signal=["demand_sum"], action=["order"], timing=["schedule"], feedback=["closed_loop"]),
    "admission.snapshot_order": dict(signal=["demand_sum"], action=["order"], timing=["schedule"], feedback=["closed_loop"]),
    "admission.light_limit_factor": dict(signal=["demand_sum"], action=["admit", "order"], timing=["schedule"], feedback=["closed_loop"]),
    "admission.light_pick": dict(signal=["demand_sum"], action=["order"], timing=["schedule"], feedback=["closed_loop"]),
}


def policy_key(policy):
    return json.dumps(policy or {}, sort_keys=True, ensure_ascii=False)


FINISHED = ("rejected", "stuck", "champion", "retired")


def settings_twin(state, policy, skip=None):
    """An earlier, finished candidate whose policy is exactly ``policy``, or None.

    Settings an earlier candidate already ran with answer themselves, so the flow does not replay them.
    The offline gate (``python tune.py gate``) reports the same, while a proposer can still change course:
    generation 21 of the first real run proposed the settings of c0045, which had failed at level 1.
    """
    key = policy_key(policy)
    if key == "{}":
        return None
    for other in (state.get("candidates") or {}).values():
        if other.get("id") != skip and other.get("policy") and policy_key(other["policy"]) == key \
                and other.get("status") in FINISHED:
            return other
    return None


def _get(policy, dotted):
    node = policy
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None, False
        node = node[part]
    return node, True


def _set(policy, dotted, value):
    node = policy
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _apply(base_policy, moves):
    """A copy of ``base_policy`` with ``moves`` set."""
    policy = copy.deepcopy(base_policy)
    for key, value in moves.items():
        _set(policy, key, value)
    return policy


def applicable(key, policy, available):
    """Does the knob change anything under this policy, on this machine?"""
    spec = config.PARAMS[key]
    admission = policy.get("admission") or {}
    if spec.get("needs") and spec["needs"] not in available:
        return False
    if spec.get("needs") == "bandwidth" and not admission.get("bandwidth_permits"):
        return False
    if spec.get("needs") == "snapshot" and not admission.get("prefill_bandwidth_selection"):
        return False
    if admission.get("force_light") and key in HEAVY_KNOBS:
        return False
    return True


def current_value(policy, key):
    value, found = _get(policy, key)
    return value if found and value is not None else config.PARAMS[key]["factory"]


def coarse_values(key, policy):
    """Two to four values across the range, away from the current one: the ends, then any extra
    first-pass values the knob has."""
    spec = config.PARAMS[key]
    current = current_value(policy, key)
    if spec["unit"] in ("bool", "enum"):
        return [value for value in spec["range"] if value != current]
    low, high = spec["range"]
    if spec["unit"] == "count":
        wanted = [1, 2, 4] if current == 0 else [0, 2, 4]
        return sorted({value for value in wanted if low <= value <= high and value != current})
    wanted = list(COARSE_EXTRA.get(key, [])) + [low, high]
    return [value for value in wanted if low <= value <= high and value != current]


def _mid(a, b, low):
    return math.sqrt(a * b) if low > 0 else 0.5 * (a + b)


def fine_values(key, policy, best):
    """Between the best coarse value and the current one, and between it and the far end of the range."""
    spec = config.PARAMS[key]
    if spec["unit"] != "ratio" or key == "admission.quantile":
        return []
    current = current_value(policy, key)
    low, high = spec["range"]
    out = [_mid(best, current, low)]
    far = high if best > current else low
    if abs(best - far) > 1e-12:
        out.append(_mid(best, far, low))
    return sorted({round(value, 6) for value in out})


def moves_of(policy):
    """The registered knobs a policy sets, as {dotted key: value}."""
    out = {}
    for key in config.PARAMS:
        value, found = _get(policy, key)
        if found:
            out[key] = value
    return out


def card_for(base_name, moves):
    """The card of a parameter candidate: what it moves, and the two client metrics it must improve."""
    params = {}
    for key, value in moves.items():
        spec = config.PARAMS[key]
        if spec["unit"] in ("bool", "enum"):
            params[key] = dict(value=value, choices=list(spec["range"]))
        else:
            params[key] = dict(value=value, min=spec["range"][0], max=spec["range"][1])
    knobs = "、".join("%s = %s（%s）" % (key, value, config.PARAMS[key]["meaning"]) for key, value in moves.items())
    return dict(
        name=("%s｜调参 %s" % (base_name, "，".join("%s=%s" % (key.rsplit(".", 1)[-1], value) for key, value in moves.items())))
        if moves else base_name,
        tier=0,
        mechanism=copy.deepcopy(MECHANISM.get(next(iter(moves), None), dict(signal=["demand_sum"], action=["admit"], timing=["schedule"], feedback=["closed_loop"]))),
        params=params, causal="在「%s」的基础上改一个或几个取值：%s。取值改变的是判重线、许可预算或选队余量，从而改变在途需求之和与实例空转，两者决定平均 TTFT 和完成时间。" % (base_name, knobs),
        signature=[dict(workload="*", metric="mean_ttft_s", direction="down"), dict(workload="*", metric="makespan_s", direction="down")],
        failure="取值只对部分负载合适：在重读多的负载上减少争用，在重读少的负载上换来排队或实例空转，平均 TTFT 或完成时间回退。",
        protection="取值都在登记范围内，由静态门禁检查；评价要求任何负载上都没有超出噪声的回退，回退即淘汰。")


def _ordered_bases(state, available):
    """[(key, name, policy, rank)]: the champion first, then parameter candidates that passed level 2 by
    score, then the factory arms by score against light."""
    bases = []
    champion = state["candidates"].get(state.get("champion")) if state.get("champion") else None
    if champion and champion.get("policy"):
        bases.append((policy_key(champion["policy"]), "冠军 %s" % champion["id"], champion["policy"], 0))
    passing = [c for c in state["candidates"].values()
               if c.get("kind") == "param" and c.get("policy") and (c.get("level") or 0) >= 2
               and c.get("status") not in ("rejected", "stuck") and c["id"] != state.get("champion")]
    passing.sort(key=lambda c: -(c.get("score") if c.get("score") is not None else -9))
    for index, cand in enumerate(passing):
        bases.append((policy_key(cand["policy"]), cand["id"], cand["policy"], 1 + index / max(1, len(passing))))
    light = baseline_series(state)
    arms = []
    for arm, spec in config.FACTORY_ARMS.items():
        if spec.get("needs") and spec["needs"] not in available:
            continue
        rows = state.get("factory", {}).get(arm, {})
        results = evaluator.workload_result(light, factory_series(state, arm)) if light else {}
        score = evaluator.total_score(results) if results and set(results) == set(config.WORKLOADS) else None
        arms.append((score if score is not None else -9, arm))
    for index, (score, arm) in enumerate(sorted(arms, key=lambda item: (-item[0], item[1]))):
        spec = config.FACTORY_ARMS[arm]
        policy = copy.deepcopy(spec["policy"])
        if spec.get("heavy_spread"):
            policy["launch"] = dict(heavy_spread=spec["heavy_spread"])
        bases.append((policy_key(policy), "出厂 %s" % spec["title"], policy, 2 + index / max(1, len(arms))))
    return bases


def _moves_of(state, base_key):
    """{(knob, value): candidate} of the parameter candidates already tried on one base."""
    out = {}
    for cand in state["candidates"].values():
        if cand.get("kind") != "param" or cand.get("base") != base_key or len(cand.get("moves") or {}) != 1:
            continue
        for key, value in (cand.get("moves") or {}).items():
            out[(key, value)] = cand
    return out


def _level(cand):
    return (cand.get("level") or 0, cand.get("score") if cand.get("score") is not None else -9)


def plan(state, available=frozenset()):
    """Parameter candidates to try next, best first: dicts with policy, card, parent, base, moves."""
    available = frozenset(available)
    tried = {policy_key(cand.get("policy")) for cand in state["candidates"].values() if cand.get("policy")}
    out = []

    def add(base_key, base_name, base_policy, moves):
        policy = _apply(base_policy, moves)
        key = policy_key(policy)
        if key in tried:
            return
        tried.add(key)
        out.append(dict(policy=policy, card=card_for(base_name, moves), parent=None, base=base_key,
                        moves=dict(moves), base_name=base_name))

    for base_key, base_name, base_policy, _rank in _ordered_bases(state, available):
        knobs = [key for key in PRIORITY if key in config.PARAMS and applicable(key, base_policy, available)]
        # Phase A: one knob at a time, across its range.
        for key in knobs:
            for value in coarse_values(key, base_policy):
                add(base_key, base_name, base_policy, {key: value})
        done = _moves_of(state, base_key)
        best = {}
        for key in knobs:
            options = [(value, cand) for (k, value), cand in done.items() if k == key]
            if options:
                best[key] = max(options, key=lambda item: _level(item[1]))
        # Phase B: finer values around the best value of every knob that was tried.
        for key, (value, cand) in sorted(best.items(), key=lambda item: (-_level(item[1][1])[0], -_level(item[1][1])[1])):
            for fine in fine_values(key, base_policy, value):
                add(base_key, base_name, base_policy, {key: fine})
        # Phase C: pairs of the knobs that passed level 2.
        winners = sorted([(key, value) for key, (value, cand) in best.items() if (cand.get("level") or 0) >= 2],
                         key=lambda item: -_level(best[item[0]][1])[1])
        for index, (first, a) in enumerate(winners):
            for second, b in winners[index + 1:]:
                add(base_key, base_name, base_policy, {first: a, second: b})
    return out
