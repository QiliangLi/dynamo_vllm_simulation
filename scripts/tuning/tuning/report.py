"""What the agents read (markdown digests) and what the user watches (the dashboard).

Everything here is derived from the state document and the run results; nothing
is decided here. ``code_map`` is written once at deploy: where the strategy
logic lives, what the frozen checkers demand of any candidate, and which
signals the ledger can see when it decides.
"""
import html
import json
import re
import statistics
import time
from pathlib import Path

from . import config, evaluator, roles
from .store import read_json

W = list(config.WORKLOADS)


def pct(value, digits=1):
    return "-" if value is None else "%+.*f%%" % (digits, 100 * value)


def num(value, digits=3):
    return "-" if value is None else ("%.*f" % (digits, value))


def _cell(value):
    """A table cell. A candidate's name may contain a pipe or a line break; either would end the cell."""
    return str(value).replace("|", "\\|").replace("\n", " ")


def table(headers, rows):
    out = ["| " + " | ".join(_cell(h) for h in headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_cell(cell) for cell in row) + " |" for row in rows]
    return "\n".join(out)


# ---------------------------------------------------------------- code map

CODE_MAP = """# 读调度策略：代码地图与硬约束

本文件描述仿真栈里三份策略方案的位置、冻结校验对候选的硬性要求、以及账本在决策时刻能看到什么。提案前必读。
所有路径相对 `base/dynamo_vllm_cpu_sim/`。`base/` 是打过 `stack.patch` 和四个策略补丁之后的包。候选的覆盖层（`candidates/<编号>/overlay/`）里就是这些路径，不再套一层 `dynamo_vllm_cpu_sim/`：例如 `overlay/sim/stack/read_admission.py`。覆盖层里的文件从 `base/` 复制原文件再改。

## 1. 一条请求怎么流过栈

```
客户端按计划到达发 HTTP → Dynamo frontend（kv router 选实例；α 影响等待重读的计分；--heavy-spread 让重读改选等待重读少的实例）
  → 入口服务 sim.stack.admission_service：按 tier 查询结果建画像（压力 = 读取字节 / 独占计算时间）
      → 账本 on_arrivals：给请求冻结一个「是否重读」的提示
  → 提示随请求下发到 vLLM worker
  → worker 的 ReadGate：重读请求在外部 KV 查询之前向账本申请许可；被拒（原因 full）则本轮跳过
      → 开工上报：每条请求第一次分配成功后，向账本登记它的理论需求（快照选队开启时）
  → 分配 slot，逐层读取与计算
  → HTTP 首 token 反馈到账本 → 释放许可，销掉开工登记
```

## 2. 三份方案与它们的配置键

| 方案 | 开关 | 位置 | 现在的规则 |
|---|---|---|---|
| 带宽加权的许可账本 | `admission.bandwidth_permits` | `sim/stack/read_admission.py`（`bandwidth_limit_Bps`、`fair_share_Bps`、`on_arrivals`、`acquire`） | 需求严格大于均分份额（参考带宽 ÷（k × 实例数）），并且达到 P75 分位线，才是重读。账本里已有重读时，在持需求加本条不超过预算（β × 参考带宽）才批；账本为空时任何需求都批。可设同时在持许可的条数上限 |
| 被拒后的轻读选队 | 同上 | `sim/stack/scheduler_admission.py`（`ReadGate.select_waiting`，`tuning` 里是本轮的 admission 配置） | 被拒后轻读上限 = min（剩余额度，λ × 均分份额）。放得下的轻读里选需求最大的、最小的或最早到的 |
| 开工上报与快照选队 | `admission.prefill_bandwidth_selection`，`admission.force_light` | `sim/stack/admission_service.py`（`register_active_prefill`、`prefill_snapshot`）、`sim/stack/scheduler_admission.py`（`select_snapshot`、`update_snapshot`）、`sim/stack/feedback.py`、`admission_outbox.py`、`best_effort.py` | 余量 = h ×（参考带宽 − 其他实例已登记的需求）− r × 参考带宽。候选先 skipped_waiting 后 waiting，或按需求从小到大。取第一条重读或第一条放得下的轻读；全部超限时取第一条重读、需求最小的或原队列顺序 |
| 重读分散路由 | 启动参数 `--heavy-spread`，写在 policy.json 的 `launch.heavy_spread` | Rust：`source_dev/dynamo/lib/kv-router/src/pending_score.rs`、`scheduling/selector.rs`；frontend 的 `main.py` | 取 off、5、10、100 之一。只对新到的重读生效；候选必须与最佳原分的 KV 命中相同 |

每个键的含义和取值范围见 `digest/params.md`。取值一律通过 policy.json 下发；只改取值的候选不需要代码。

## 3. 冻结校验的硬约束

每一轮回放结束后，仓库自带的校验（`scripts/run_tfs_stack.py` 的 `verify`、`scripts/check_read_admission.py`）都会审计账本事件和 worker 日志。**不满足就整轮失败**。候选不能改这两个脚本。

**正式许可的生命周期**（任何候选都要遵守）：

1. 拒绝许可时，返回的 `reason` 只能是 `"full"`，且 `ok` 为 True。不能发明新的拒绝原因。
2. 只有提示里 `is_heavy_read` 为 True 的请求可以申请许可。轻读请求永远不能持有许可。
3. 每个有加载的重读请求，恰好有一个「已释放」的许可。顺序：提示下发 ≤ 许可授予 ≤ 加载提交 ≤ 加载完成 ≤ 首 token ≤ 许可释放。释放原因必须是 `first_token`。**许可不能在首 token 之前释放。**
4. 账本事件里的 `held_before`、`held_after` 会被独立重算：授予时加一，释放时减一。
5. 普通授予必须满足 `cap is None or held_after <= cap`。要超发，只能在事件里把 `cap` 记为 None。
6. 每条请求都要收到存储提示；worker 日志里的提示必须与账本里的一致。
7. 所有记录结束时状态为 FINISHED 且不持有许可；所有许可最终是 released 或 rolled_back。
8. `execution_feedback` 是 `disabled`，此时不允许出现带 `engine_id` 的 `feedback_received` 事件。
9. 记录的时间顺序：`arrival_s <= submitted_s <= first_token_s <= finish_s`，`load_submit_s <= load_done_s <= first_token_s`。
10. 请求数、读取字节、模型计算总量会与基线逐值比对。计算模型不能动。

**带宽账本**（`admission.bandwidth_permits` 开启的轮次）：校验按同一份配置重算规则，然后逐事件比对。

11. 每条提示的 `is_heavy_read` 必须等于「需求 > 均分份额，并且（需求 ≥ 分位线，或 `heavy_needs_quantile` 为否）」。均分份额、预算都按上面的公式从配置算。
12. 每次授予必须满足「账本为空，或在持 + 本条 ≤ 预算」，并且在持许可条数没有超过 `max_heavy_permits`。每次被拒必须是不满足其中之一。`held_Bps_before`、`held_Bps_after`、`remaining_Bps` 逐事件重算。

所以：**开着带宽账本的轮次，账本的判重规则和许可规则只能通过配置键改，不能用代码改。** 要试规则层面的改动（按实例分桶、公平性约束、老化、用实测速率记账），把 `bandwidth_permits` 关掉，在账本里另记一本你自己的「在读需求」的账来决定扣住谁。正式许可仍走第 1 到 10 条。

**开工登记**（`admission.prefill_bandwidth_selection` 开启的轮次）：

13. 每条请求第一次分配成功后登记一次，销账一次，版本号逐次加一。首 token 或请求结束时销账。排空后登记表为空。
14. `admission.force_light` 开启时不得有任何重读提示，也不得有许可。

**快照选队的选法不受逐事件校验**：候选顺序、余量系数、全部超限时选哪条，都可以改（取值用配置键，规则用覆盖层改 `select_snapshot`）。登记与销账本身不能改。

15. **账本事件总数**：带宽账本或快照选队开着的轮次，校验改读完整日志，不受 10000 条上限影响。两个都关着的轮次，入口只保留最近 10000 条，超过即整轮以 `KeyError` 失败。实测：light 在 720 条请求的负载上约 7900 条，普通 TFS 约 12300 条（失败）。冒烟会在 408 和 540 上各跑一轮，任一轮的事件总数达到 9200 条，候选就被淘汰。

## 4. 文件与职责（核心范围内、可以替换的文件）

| 文件 | 职责 | 关键位置 |
|---|---|---|
| `sim/admission.py` | `AdmissionController`：θ 与 cap 的计算、重读判定、许可的申请与释放（正式许可的规则，冻结） | `on_arrivals`、`is_heavy`、`held`、`on_event` |
| `sim/stack/read_admission.py` | `FrozenClassification`：到达时冻结分类并下发提示；`acquire` 是许可判定的核心 | `on_arrivals`、`acquire`、`rollback`、`on_event` |
| `sim/stack/admission_service.py` | 中央账本服务：HTTP 入口、画像建立、控制消息（acquire / rollback / prefill_started / routing_ready）、状态快照 | `arrive`、`control`、`register_active_prefill`、`prefill_snapshot`、`create_app` |
| `sim/stack/scheduler_admission.py` | worker 侧的 `ReadGate`：何时申请、被拒后选谁、快照选队。`patch_schedule` 与 `install_scheduler_adapter` 受保护，不能改 | `ReadGate.allow`、`select_waiting`、`select_snapshot`、`begin_step` |
| `sim/stack/feedback.py`、`admission_outbox.py`、`best_effort.py`、`admission_rpc*.py`、`dynamo_admission_rpc.py` | worker 与账本之间的控制通路 | 客户端、重试、状态收集 |
| `sim/stack/load_observation.py` | worker 本地的加载事实日志（逐层提交、完成） | `LoadObserver` |
| `sim/stack/routing_accounting.py`、`async_score.py` | 路由计分账本的 Python 侧客户端，α = `waiting_factor` | `ScoreClient` |
| `sim/request_profile.py`、`sim/reference_time.py` | 画像：需求怎么估；配置键的默认值与校验（`normalize_config`） | `build_profile`、`estimate`、`pressure`、`normalize_config` |
| `sim/stack/storage_hint.py`、`tier_profile.py`、`ingress_control.py`、`server_ingress_control.py` | 提示的校验、tier 画像、入口侧分诊 | |

新增模块放在 `sim/stack/policy/` 下。配置通过 `policy.json` 的 `admission`、`routing_accounting`、`request_profile` 三个节和 `launch` 下发。

不在范围内：`scripts/check_read_admission.py`、`scripts/run_tfs_stack.py`、`scripts/stack_vllm_worker.py`（三个策略补丁改到的脚本），存储与计算模型，客户端与汇总。第二梯队（停滞时才放开）：`sim/stack/layer_storage.py`、`layerwise.py`（预取深度）；`sim/priority.py`、`sim/stack/edf_priority.py`、`budget_priority.py` 与配置键 `request_ordering`、`policy`（排队）。Rust 侧（路由评分、重读分散）运行器不会重新编译，暂不搜索。

## 5. 账本在决策时刻能看到什么

- 能看到：每条已到达请求的画像（计划到达时刻、估计读取字节、压力、参考计算时间）、自己冻结的提示、HTTP 首 token 与完成反馈、worker 发来的 acquire / rollback / prefill_started 请求及其时刻、其他实例已登记的理论需求（快照选队开启时）。
- 看不到（默认）：每次加载何时开始、何时结束，每一层读取的实际耗时。这些只写在 worker 本地的 `worker*.steps.loads.jsonl` 里。近似：重读请求发出 acquire 的时刻约等于它开始读取；首 token 约等于读取结束。
- worker 侧（`ReadGate`）能看到：本实例的等待队列、运行队列、每条请求的提示、本实例的许可、账本最近的回复（剩余额度、其他实例已登记的需求）。

## 6. 每一轮的运行配置（五个负载相同，除非注明）

- 入口：`scripts/run_4w25.sh` 的步骤，4 个 worker，每个同时只跑 1 条请求（`max_num_seqs` 1），FCFS，`request_ordering` fcfs。
- 存储：6 个盘各 4.167 GB/s，共享链路 25 GB/s，`bandwidth_policy` max_min_fair，`kv_bytes_per_token` 65536，`read_latency_s` 0.0001。
- 读取方式：`kv_transfer_mode` layer_pipeline，提前一层预取，16 层。
- 准入：`admission.mode` tfs，`quantile` 0.75，`reference_bandwidth_Bps` 25e9，`release_on` first_token，`aging_enabled` false，`placement` scheduler，`classification` arrival，`retry_interval_wall_s` 0.002，`idle_bypass` false，`profile_source` dynamo_tier，`native_ingress` true。
- 路由：`router_mode` kv（Dynamo 原生 kv router 选实例），`routing_accounting.enabled` true，`waiting_factor`（α）0.1。
- `wall_time_scale` 1：模型秒就是墙钟秒。

## 7. 诊断量的定义

逐轮摘要 `digest` 里的量，时间轴都以客户端首次发送为零点：

- `overload.overload_s`：在途请求的峰值需求之和超过链路带宽的时长。`layer_overload_s` 只在其层读取尚未完成的瞬间计入需求。`saturated_s`：实际吞吐达到链路带宽 90% 以上的时长。
- `overload.read_stretch_median / p95`：层读取实际耗时 /（字节 ÷ 链路带宽）。
- `workers.idle_s`：四个实例在运行窗口内没有执行请求的总时间。`starved_idle_s` 是其中「本实例已有请求到达在等」的那部分。
- `read_wait_s`：所有步的（步耗时 − 模型计算时长）之和，主要是等 KV。`first_layer_wait_mean_s`：每条请求第一层读取的平均耗时。
- `permits.*`：重读提示数、授予数、被拒次数、被挡住的请求数与总等待时间。
- `ttft_by_kind.light / heavy`：轻读和重读各自的平均 TTFT。
- `reference.*`：无争用参考（每条请求按独占链路速度、同样的实例归属、FCFS）；计算下界 = 计算总量 / 实例数；链路下界 = 读取量 / 带宽。
- `timeline`：0.25 秒一格的在途需求与正在执行的请求数。

## 8. 自测命令

- `python tune.py gate <候选编号>`：离线跑一遍静态门禁（范围、受保护的函数、被禁内容、卡片字段、参数取值与测试是否齐全），不占用仿真机。
- `python tune.py test <候选编号>`：在 WSL 里按你的覆盖层搭一份仿真环境，运行 `tests/` 下的 unittest。
- `python tune.py smoke <候选编号> 408`：申请一次真实回放（408 最短）。结果写入 `candidates/<候选编号>/smoke.json`。排队期间请等待，不要重复申请。
"""


def write_code_map(workspace):
    (Path(workspace) / "digest").mkdir(parents=True, exist_ok=True)
    (Path(workspace) / "digest" / "code_map.md").write_text(CODE_MAP, encoding="utf-8")


def params_markdown(available=frozenset()):
    lines = ["# 参数登记表", "",
             "候选可以设置的每个值。键是 policy.json 里的点路径。与带宽有关的一律是比例。`需要` 一栏为空表示任何配置下都可以设。", "",
             table(["键", "单位", "取值范围", "出厂值", "需要", "含义"],
                   [[key, spec["unit"], "、".join(str(v) for v in spec["range"]) if spec["unit"] in ("bool", "enum") else "%g 到 %g" % spec["range"],
                     spec["factory"], spec.get("needs", ""), spec["meaning"]]
                    for key, spec in config.PARAMS.items()]), "",
           "## 三个开关", "",
           table(["键", "含义"], [[key, spec["meaning"]] for key, spec in config.SWITCHES.items()]), "",
           "## 本机的能力", "",
           "运行器会拒绝需要本机没有的能力的取值。现在有：`%s`。" % ("、".join(sorted(available)) or "无"), "",
           "## policy.json 的形状", "",
           "```json", json.dumps(dict(admission=dict(bandwidth_permits=True, prefill_bandwidth_selection=True,
                                                   fair_share_factor=1.5, light_pick="smallest"),
                                      launch=dict(heavy_spread="10"), routing_accounting=dict(waiting_factor=0.2)),
                              ensure_ascii=False, indent=2), "```", "",
           "`launch.heavy_spread` 是启动参数 `--heavy-spread`，不是配置键。其余的键都写在自己的节里。", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- series and results

def series(runs, tag):
    out = {}
    for workload, tags in (runs or {}).items():
        rows = tags.get(tag) or []
        if rows:
            out[workload] = dict(ttft=[r["ttft"] for r in rows], makespan=[r["makespan"] for r in rows])
    return out


def baseline_series(state, arm="light"):
    return {w: dict(ttft=list(v[arm]["ttft"]), makespan=list(v[arm]["makespan"]))
            for w, v in state["baseline"].items() if arm in v and v[arm]["ttft"]}


def factory_series(state, arm):
    return {w: dict(ttft=list(v["ttft"]), makespan=list(v["makespan"]))
            for w, v in (state.get("factory") or {}).get(arm, {}).items() if v.get("ttft")}


def factory_scores(state):
    """The factory arms against light: [{id, arm, results, score}], best first, only arms with every workload."""
    base = baseline_series(state)
    if not base:
        return []
    out = []
    for arm in (state.get("factory") or {}):
        results = evaluator.workload_result(base, factory_series(state, arm))
        if set(results) != set(W):
            continue
        out.append(dict(id="factory:" + arm, arm=arm, kind="factory", tag="factory", results=results,
                        score=evaluator.total_score(results), cand=dict(id="factory:" + arm, kind="factory", status="factory",
                                                                         card=dict(name=config.FACTORY_ARMS[arm]["title"]))))
    return sorted(out, key=lambda item: -(item["score"] if item["score"] is not None else -9))


def best_factory(state):
    """The factory arm everything is measured against: the pinned one, else the best score.

    Pinned by the flow the first time it needs an arm (``Search.reference_arm``), because the arms are told
    apart with three rounds each and the leading one changed twice in an afternoon on 2026-12-01. Every
    comparison goes through here — levels 1 to 3, "not weaker than the factory", the digests — so the
    rounds the flow adds to the pinned arm are the rounds the candidates are judged against. (For three
    generations they were not: the rounds went to spread5, the comparisons stayed with the leader.)
    """
    rows = factory_scores(state)
    pinned = state.get("reference_arm")
    for row in rows:
        if row["arm"] == pinned:
            return row
    return rows[0] if rows else None


def reference_series(state):
    """What a candidate must beat: the champion's confirmed runs, else the factory arm in place (pinned, see
    ``best_factory``), else the baseline.

    Returns (series, incumbent): incumbent is the champion's id, "factory:<arm>", or None for the baseline.
    """
    champion = state.get("champion")
    cand = state["candidates"].get(champion) if champion else None
    if cand:
        confirmed = series(cand.get("runs"), "confirm")
        if set(confirmed) == set(W):
            return confirmed, champion
    best = best_factory(state)
    if best:
        return factory_series(state, best["arm"]), best["id"]
    return baseline_series(state), None


def best_tag(cand):
    runs = cand.get("runs") or {}
    if all(len((runs.get(w) or {}).get("confirm") or []) >= 1 for w in W):
        return "confirm"
    if all(len((runs.get(w) or {}).get("screen") or []) >= 1 for w in W):
        return "screen"
    return None


def scored(state, with_factory=True):
    """Every candidate with a full set of screen or confirm runs, with its result against the baseline."""
    base = baseline_series(state)
    if not base:
        return []
    out = list(factory_scores(state)) if with_factory else []
    for cand_id, cand in state["candidates"].items():
        tag = best_tag(cand)
        if not tag:
            continue
        results = evaluator.workload_result(base, series(cand["runs"], tag))
        if set(results) != set(W):
            continue
        out.append(dict(id=cand_id, tag=tag, results=results, score=evaluator.total_score(results),
                        cand=cand, kind=cand.get("kind", "llm")))
    return sorted(out, key=lambda item: -(item["score"] if item["score"] is not None else -9))


def noise_bands(state):
    """The noise band of each workload and metric from stage 0: light, plain TFS and the factory arms."""
    arms = {}
    for arm in ("light", "tfs"):
        rows = baseline_series(state, arm)
        if rows:
            arms[arm] = rows
    for arm in (state.get("factory") or {}):
        rows = factory_series(state, arm)
        if rows:
            arms[arm] = rows
    return evaluator.noise_bands(arms, config.NOISE_FLOOR)


def stress_results(state, cand):
    """Attack outcomes: the candidate against light on each stress workload it ran."""
    out = {}
    for stress, spec in config.STRESS_SPECS.items():
        light = state["stress_baseline"].get(stress, {}).get("light")
        rows = [r for tags in (cand.get("runs") or {}).values() for r in (tags.get("attack") or []) if r.get("stress") == stress]
        if not light or len(light["ttft"]) < 2 or not rows:
            continue
        key = next(w for w in tags_for_stress(cand, stress))
        out[stress] = dict(
            ttft=evaluator.improvement(evaluator.stats(light["ttft"]), evaluator.stats([r["ttft"] for r in rows])),
            makespan=evaluator.improvement(evaluator.stats(light["makespan"]), evaluator.stats([r["makespan"] for r in rows])),
            regresses=any(evaluator.regression(evaluator.stats(light[m]), evaluator.stats([r[m] for r in rows]))
                          for m in ("ttft", "makespan")), key=key)
    return out


def tags_for_stress(cand, stress):
    for workload, tags in (cand.get("runs") or {}).items():
        if any(r.get("stress") == stress for r in (tags.get("attack") or [])):
            yield workload


def leave_one_out(state, cand_id):
    """G4. Drop each workload in turn: does the candidate stay in the top three?"""
    rows = scored(state)
    if not rows:
        return True, {}
    report = {}
    for drop in W:
        ranking = sorted(rows, key=lambda item: -(evaluator.total_score({w: r for w, r in item["results"].items() if w != drop}) or -9))
        names = [item["id"] for item in ranking[:3]]
        report[drop] = cand_id in names
    return all(report.values()), report


# ---------------------------------------------------------------- digests for the agents

def _mean_digest(digests):
    """Average the scalar leaves of several run digests."""
    if not digests:
        return {}
    out = {}
    for key in ("overload", "workers", "permits", "waits", "read_wait_s", "model_sum_s", "reference", "admission_events",
                "ttft_by_kind", "first_layer_wait_mean_s"):
        samples = [d[key] for d in digests if key in d]
        if not samples:
            continue
        if isinstance(samples[0], dict):
            out[key] = {k: statistics.mean(s[k] for s in samples if k in s) for k in samples[0]
                        if all(isinstance(s.get(k), (int, float)) for s in samples)}
        else:
            out[key] = statistics.mean(samples)
    return out


def run_digest(daemon, run_id):
    try:
        return read_json(daemon.ws / "runs" / run_id / "result.json").get("digest") or {}
    except (OSError, ValueError):
        return {}


def digests_of(daemon, run_ids):
    return [digest for digest in (run_digest(daemon, run_id) for run_id in run_ids) if digest]


def workload_block(daemon, name, label, cand=None):
    """One workload's numbers: the baseline, plain TFS, the factory arms, and the candidate if it ran here."""
    state = daemon.state
    base = state["baseline"].get(name, {}).get("light")
    if not base:
        return ""
    lines = ["### %s（`%s`）" % (label, name), ""]
    st, sm = evaluator.stats(base["ttft"]), evaluator.stats(base["makespan"])
    lines.append("默认策略 light（%d 轮）：平均 TTFT %.3f ± %.3f s，完成时间 %.3f ± %.3f s。" % (
        st["n"], st["mean"], st["sd"], sm["mean"], sm["sd"]))
    digests = digests_of(daemon, base["runs"])
    agg = _mean_digest(digests)
    if agg:
        o, w, ref = agg.get("overload", {}), agg.get("workers", {}), agg.get("reference", {})
        lines.append("默认策略的诊断：超载 %.2f s（按层读取计 %.2f s），饱和 %.2f s，读取拉伸中位 %.1f 倍 / P95 %.1f 倍，链路利用率 %.2f；"
                     "实例空转合计 %.1f s（其中有请求在等却空转 %.1f s），等 KV 合计 %.1f s。" % (
                         o.get("overload_s", 0), o.get("layer_overload_s", 0), o.get("saturated_s", 0),
                         o.get("read_stretch_median", 0), o.get("read_stretch_p95", 0), o.get("link_utilization", 0),
                         w.get("idle_s", 0), w.get("starved_idle_s", 0), agg.get("read_wait_s", 0)))
        lines.append("参考：无争用 FCFS 的平均 TTFT %.3f s、完成时间 %.3f s；计算下界 %.3f s，链路下界 %.3f s。" % (
            ref.get("mean_ttft_s", 0), ref.get("makespan_s", 0), ref.get("compute_floor_s", 0), ref.get("link_floor_s", 0)))
        loads = (digests[0].get("workers") or {}).get("per_worker") or []
        if loads:
            lines.append("四个实例各执行 %s 条请求，忙碌 %s 秒。" % (
                "、".join(str(int(x["requests"])) for x in loads), "、".join(num(x["busy_s"], 1) for x in loads)))
    tfs_runs = state["baseline"].get(name, {}).get("tfs", {}).get("runs") or []
    if tfs_runs:
        t = _mean_digest(digests_of(daemon, tfs_runs))
        if t.get("permits", {}).get("theta_final_Bps"):
            lines.append("普通 TFS 在本负载的口径（参照轮次）：θ = %.2f GB/s，额度 %s，重读提示 %d 条。" % (
                t["permits"]["theta_final_Bps"] / 1e9, t["permits"].get("cap_final"), t["permits"].get("heavy_hints", 0)))
    if state.get("tfs_unavailable", {}).get(name):
        lines.append("普通 TFS 在本负载上跑不出有效轮次（%s），没有参照数据。" % state["tfs_unavailable"][name])
    first = digests[0] if digests else {}
    if first.get("classes"):
        lines += ["", table(["类（只用于诊断）", "条数", "平均到达 s", "重读占比", "平均 TTFT s", "P95 TTFT s", "平均需求 GB/s", "读取 GB"],
                            [[cls, v["n"], num(v.get("mean_arrival_s"), 2) if v.get("mean_arrival_s") is not None else "-",
                              ("%.0f%%" % (100 * v["heavy_share"])) if "heavy_share" in v else "-", num(v["mean_ttft_s"]),
                              num(v["p95_ttft_s"]), num(v["mean_pressure_GBs"], 2), num(v["read_GB"], 3)]
                             for cls, v in first["classes"].items()]), ""]
        lines += [_timeline_md(first), ""]
    rows = []
    for arm in (state.get("factory") or {}):
        data = state["factory"][arm].get(name) or {}
        if len(data.get("ttft") or []) >= config.FACTORY_RUNS - 1:
            ft, fm = evaluator.stats(data["ttft"]), evaluator.stats(data["makespan"])
            res = evaluator.workload_result({name: dict(ttft=base["ttft"], makespan=base["makespan"])},
                                            {name: dict(ttft=data["ttft"], makespan=data["makespan"])})[name]
            rows.append([config.FACTORY_ARMS[arm]["title"], ft["n"], "%.3f ± %.3f" % (ft["mean"], ft["sd"]),
                         "%.3f ± %.3f" % (fm["mean"], fm["sd"]), pct(res["ttft"]), pct(res["makespan"])])
    if rows:
        lines += ["", table(["出厂档位", "轮数", "平均 TTFT s", "完成时间 s", "TTFT 相对 light", "完成时间 相对 light"], rows), ""]
    if cand:
        runs = (cand.get("runs") or {}).get(name) or {}
        for tag, title in (("confirm", "确认"), ("screen", "筛选"), ("smoke", "冒烟")):
            rows_ = runs.get(tag) or []
            if rows_:
                res = evaluator.workload_result({name: dict(ttft=base["ttft"], makespan=base["makespan"])},
                                                {name: dict(ttft=[r["ttft"] for r in rows_], makespan=[r["makespan"] for r in rows_])})[name]
                lines.append("候选 `%s` 在本负载的%s回放（%d 轮）：平均 TTFT %.3f s（%s），完成时间 %.3f s（%s）。" % (
                    cand.get("id"), title, res["cand_n"], res["cand_ttft"], pct(res["ttft"]), res["cand_makespan"], pct(res["makespan"])))
                break
        for tag in ("confirm", "screen"):
            rows_ = runs.get(tag) or []
            if rows_:
                agg = _mean_digest(digests_of(daemon, [r["run"] for r in rows_]))
                if agg:
                    o, w = agg.get("overload", {}), agg.get("workers", {})
                    lines.append("候选的诊断：超载 %.2f s，饱和 %.2f s，读取拉伸 P95 %.1f 倍，实例空转 %.1f s（有请求在等 %.1f s），"
                                 "等 KV %.1f s，被挡请求 %d 个共 %.1f s。" % (
                                     o.get("overload_s", 0), o.get("saturated_s", 0), o.get("read_stretch_p95", 0),
                                     w.get("idle_s", 0), w.get("starved_idle_s", 0), agg.get("read_wait_s", 0),
                                     agg.get("permits", {}).get("blocked_requests", 0), agg.get("permits", {}).get("blocked_total_s", 0)))
                break
    return "\n".join(lines)


def _timeline_md(digest):
    """One line per second: in-flight demand against the link, and requests computing."""
    timeline = digest.get("timeline") or {}
    demand, active = timeline.get("demand_GBs") or [], timeline.get("active_requests") or []
    if not demand:
        return ""
    per_sec = [statistics.mean(demand[i:i + 4] or [0]) for i in range(0, len(demand), 4)]
    act = [statistics.mean(active[i:i + 4] or [0]) for i in range(0, len(active), 4)]
    cells = []
    for index, value in enumerate(per_sec):
        bar = "#" * min(30, int(value / 25 * 10))
        cells.append("%2d s 需求 %5.1f GB/s 执行 %3.1f %s" % (index, value, act[index] if index < len(act) else 0, bar))
    return "时间线（每秒一行，需求为在途请求的峰值需求之和；链路 25 GB/s）：\n\n```\n" + "\n".join(cells) + "\n```"


def write_baseline_digest(daemon):
    state = daemon.state
    lines = ["# 基线摘要", "", "默认策略（light）与普通 TFS，同一入口、同一机器，一次一轮。平均 TTFT 与完成时间都是客户端口径。", ""]
    rows = []
    bands = state.get("noise_bands") or {}
    for w in W:
        light = state["baseline"].get(w, {}).get("light")
        if not light:
            continue
        tfs = state["baseline"].get(w, {}).get("tfs", {})
        lt, lm = evaluator.stats(light["ttft"]), evaluator.stats(light["makespan"])
        tt = evaluator.stats(tfs["ttft"]) if tfs.get("ttft") else None
        tm = evaluator.stats(tfs["makespan"]) if tfs.get("ttft") else None
        agg = _mean_digest(digests_of(daemon, light["runs"]))
        ref = agg.get("reference", {})
        band = bands.get(w) or {}
        rows.append([config.WORKLOADS[w]["title"], lt["n"], "%.3f ± %.3f" % (lt["mean"], lt["sd"]), "%.3f ± %.3f" % (lm["mean"], lm["sd"]),
                     "%.3f ± %.3f" % (tt["mean"], tt["sd"]) if tt else "无有效轮次", "%.3f ± %.3f" % (tm["mean"], tm["sd"]) if tm else "-",
                     num(ref.get("mean_ttft_s")), num(ref.get("makespan_s")), num(ref.get("compute_floor_s")), num(ref.get("link_floor_s")),
                     "%.1f%% / %.1f%%" % (100 * band.get("ttft", 0), 100 * band.get("makespan", 0)) if band else "-"])
    lines += [table(["负载", "轮数", "默认 平均TTFT s", "默认 完成时间 s", "普通TFS 平均TTFT s", "普通TFS 完成时间 s",
                     "无争用参考 TTFT", "无争用参考 完成", "计算下界", "链路下界", "噪声带 TTFT / 完成"], rows), ""]
    for workload, reason in sorted((state.get("tfs_unavailable") or {}).items()):
        lines.append("- 普通 TFS 在 %s 上没有有效轮次：%s" % (config.WORKLOADS[workload]["title"], reason))
    lines += ["噪声带取自第 0 代：light、普通 TFS 和出厂各档的重复运行里，各负载各指标相对标准差的最大值，不低于 0.5%%。"
              "第 1 级评价的淘汰线是噪声带的两倍。任何单个数字都要放在这个波动里看。", "",
              "## 已知的反例（来自 lql_dev 和上一轮的探索，作为先验）", "",
              "- measured 策略在 cap=1 时自锁：串行下按实际占用算出的中位数，得到的 cap 仍是 1。",
              "- 放宽 cap 在巨需求负载上有害：平均 TTFT 明显变差。",
              "- 固定 cap=1 让 408 的完成时间从约 12.2 s 变到 20.5 s。",
              "- lease 释放改回首 token 后更差。",
              "- 「排队」和「竞争」可以互相转换：限制并发会把竞争换成排队，两者都伤平均 TTFT；只有减少实例空转才能改善完成时间。",
              "- 上一轮一个候选在 10 GB/s 压力负载上完成时间回退被淘汰。带宽加权的规则在低带宽下怎么表现，要重点看。", ""]
    (daemon.ws / "digest" / "baseline.md").write_text("\n".join(lines), encoding="utf-8")


def write_bounds(daemon):
    """Stage 0's ceiling references and noise bands, for the dashboard and the agents."""
    state = daemon.state
    bounds = {}
    for w in W:
        light = state["baseline"].get(w, {}).get("light")
        if not light:
            continue
        agg = _mean_digest(digests_of(daemon, light["runs"]))
        ref, sm = agg.get("reference", {}), evaluator.stats(light["makespan"])
        floors = [v for v in (ref.get("compute_floor_s"), ref.get("link_floor_s")) if v]
        bounds[w] = dict(light_ttft=evaluator.stats(light["ttft"])["mean"], light_makespan=sm["mean"],
                         no_contention_ttft=ref.get("mean_ttft_s"), no_contention_makespan=ref.get("makespan_s"),
                         floor_makespan=max(floors) if floors else None)
    state["bounds"] = bounds
    state["noise_bands"] = noise_bands(state)


def write_factory_digest(daemon):
    """digest/factory.md: the factory arms against light, and the policy of each, to copy from."""
    state = daemon.state
    lines = ["# 出厂参考", "",
             "入口现有的各策略档，默认取值。第 0 代各测 %d 轮，串行。它们是只读的参照，不参与晋升。"
             "没有冠军时，候选的参照对象是这里总分最高的一档。" % config.FACTORY_RUNS, ""]
    rows = factory_scores(state)
    if rows:
        lines += [table(["档位", "平均TTFT 改进", "完成时间 改进", "排序分"],
                        [[r["cand"]["card"]["name"], pct(_mean(r["results"], "ttft")), pct(_mean(r["results"], "makespan")), pct(r["score"])]
                         for r in rows]), ""]
        best = rows[0]
        lines += ["逐负载（平均 TTFT s / 完成时间 s，相对 light）：", ""]
        per = [["档位"] + [config.WORKLOADS[w]["title"] for w in W]]
        for r in rows:
            per.append([r["cand"]["card"]["name"]] + ["%.3f（%s）/ %.2f（%s）" % (r["results"][w]["cand_ttft"], pct(r["results"][w]["ttft"]),
                                                                                   r["results"][w]["cand_makespan"], pct(r["results"][w]["makespan"])) for w in W])
        lines += [table(per[0], per[1:]), "",
                  "参照对象：`%s`。它的 policy.json 如下，可以在它之上改取值：" % best["cand"]["card"]["name"], ""]
    for arm in (state.get("factory") or {}):
        spec = config.FACTORY_ARMS[arm]
        policy = json.loads(json.dumps(spec["policy"]))
        if spec.get("heavy_spread"):
            policy["launch"] = dict(heavy_spread=spec["heavy_spread"])
        lines += ["## %s" % spec["title"], "", "```json", json.dumps(policy, ensure_ascii=False, indent=2), "```", ""]
    unavailable = [arm for arm, spec in config.FACTORY_ARMS.items() if arm not in (state.get("factory") or {})]
    if unavailable:
        lines += ["没有测的档位：%s（本机没有带重读分散的 Dynamo 构建）。" % "、".join(unavailable), ""]
    (daemon.ws / "digest" / "factory.md").write_text("\n".join(lines), encoding="utf-8")


def write_champion_digest(daemon):
    state = daemon.state
    lines = ["# 当前冠军", ""]
    champion = state.get("champion")
    cand = state["candidates"].get(champion) if champion else None
    if not cand:
        best = best_factory(state)
        lines += ["现在还没有冠军。参照对象是出厂参考里总分最高的一档（%s，见 `digest/factory.md`）。" % (
            best["cand"]["card"]["name"] if best else "还没有数据"), "",
                  "第一个冠军必须同时满足：相对参照对象，排序分的 95% 置信下界更高，且任何负载上两个指标都没有超出噪声的回退；"
                  "相对默认策略 light，平均 TTFT 和完成时间都改善，且任何负载上都没有超出噪声的回退。", ""]
    else:
        card = cand.get("card") or {}
        lines += ["冠军 `%s`（第 %d 代产生，类型 %s）。" % (champion, cand.get("gen", 0), "提案" if cand["kind"] == "llm" else "调参"), "",
                  "机制：%s。" % card.get("name", ""), "", "因果链：%s" % card.get("causal", ""), "",
                  "参数：" + "、".join("%s = %s" % (k, v.get("value")) for k, v in (card.get("params") or {}).items()), ""]
        base = baseline_series(state)
        res = evaluator.workload_result(base, series(cand.get("runs"), "confirm") or series(cand.get("runs"), "screen"))
        lines += [table(["负载", "冠军 平均TTFT s", "相对默认", "冠军 完成时间 s", "相对默认"],
                        [[config.WORKLOADS[w]["title"], num(r["cand_ttft"]), pct(r["ttft"]), num(r["cand_makespan"]), pct(r["makespan"])]
                         for w, r in res.items()]), "",
                  "policy.json：", "", "```json", json.dumps(cand.get("policy") or {}, ensure_ascii=False, indent=2), "```", "",
                  "CARD 全文见 `candidates/%s/CARD.md`，代码见 `candidates/%s/overlay/`。" % (champion, champion), ""]
    (daemon.ws / "digest" / "champion.md").write_text("\n".join(lines), encoding="utf-8")


SHORT = {"408": "408", "540": "540", "synthetic720": "720", "synthetic770": "770", "coldchat540": "混合540"}
ELIMINATED_AT = re.compile(r"^第 (\d) 级淘汰")


def reached_level(cand):
    """The level a candidate was eliminated at, else the level it holds.

    A candidate rejected at level 2 holds ``level`` 1, the last one it passed: the generation report and
    the tried-candidates table showed "第 1 级" beside "第 2 级淘汰". The second stall review (2026-12-01)
    had to tell its readers to count by the reason column and not by the level column.
    """
    match = ELIMINATED_AT.match(cand.get("reason") or "")
    return int(match.group(1)) if match else int(cand.get("level") or 0)


def change_text(cand):
    """What a candidate changed, in one cell: its settings and the files it replaced."""
    policy = cand.get("policy") or {}
    admission = policy.get("admission") or {}
    parts = ["%s=%s" % (key, value) for key, value in admission.items()
             if key not in ("bandwidth_permits", "prefill_bandwidth_selection") or value is not True]
    launch = policy.get("launch") or {}
    parts += ["heavy_spread=%s" % value for key, value in launch.items()]
    parts += ["%s=%s" % (key, value) for key, value in (policy.get("routing_accounting") or {}).items()]
    files = [rel.rsplit("/", 1)[-1] for rel in ((cand.get("gate") or {}).get("files") or [])]
    if files:
        parts.insert(0, "改代码：" + "、".join(files))
    return "，".join(str(part) for part in parts) or "（见 CARD.md）"


def tried_table(state, generation, limit=30):
    """The candidates of earlier generations: what each changed, how far it got, its result against the
    reference, and why it stopped. Written by the program.

    In the first real run generation 7 proposed "drop the quantile line" a third time: the context showed
    rejected candidates as bare ids with a score against light, so nothing told the proposer what had
    been tried or how badly it had gone.
    """
    reference, incumbent = reference_series(state)
    rows = []
    for cand_id, cand in state["candidates"].items():
        if (cand.get("gen") or 0) >= generation or cand.get("status") in ("drafting", "drafted"):
            continue
        tag = best_tag(cand)
        if tag:
            res = evaluator.workload_result(reference, series(cand.get("runs"), tag))
            result = " ".join("%s %+.0f/%+.0f" % (SHORT[w], 100 * res[w]["ttft"], 100 * res[w]["makespan"])
                              if w in res else "%s -" % SHORT[w] for w in W)
        elif cand.get("runs"):
            result = "没有跑完五个负载"
        else:
            result = "没有回放"
        rows.append(["`%s`" % cand_id, cand.get("kind"), change_text(cand), "第 %s 级" % reached_level(cand),
                     result, (cand.get("reason") or cand.get("status") or "")[:150]])
    if not rows:
        return "（之前的代还没有候选。）"
    head = "参照对象是 `%s`。成绩是 平均TTFT / 完成时间，正数是比参照对象好；取该候选轮次最多的一组回放，单轮或两轮的数字在噪声内不能当结论。" % (incumbent or "默认策略")
    return head + "\n\n" + table(["候选", "类型", "改了什么", "走到", "408 | 540 | 720 | 770 | 混合540", "结局与原因"], rows[-limit:])


def write_context(daemon, generation, lab):
    state = daemon.state
    rows = scored(state)
    lines = ["# 第 %d 代上下文（提案组 %s）" % (generation, lab), ""]
    ladder = min(int(state.get("ladder") or 0), len(config.LADDER) - 1)
    # Every rung opened so far, not only the last one: from rung 6 on a rung is a label with nothing
    # behind it ("the Rust side, not searched for now"), and as the only line shown it read as the
    # direction to take (first real run: the rung from the close of generation 21 on).
    lines += ["当前停滞阶梯：%d / %d。到这里逐级放开的范围如下；写「暂不搜索」的几级只是说明，不是提案方向："
              % (ladder, len(config.LADDER) - 1)]
    lines += ["- 第 %d 级：%s" % (index, name) for index, name in enumerate(config.LADDER[:ladder + 1])]
    lines += ["已放开的第二梯队：%s" % ("、".join(scope_tiers(state)) or "无"), ""]
    lines += ["## 排行榜（相对默认策略 light）", ""]
    if rows:
        lines += [table(["候选", "类型", "轮次", "平均TTFT 改进", "完成时间 改进", "排序分", "状态"],
                        [["`%s`" % r["id"], r["cand"].get("kind", "factory"), r["tag"], pct(_mean(r["results"], "ttft")),
                          pct(_mean(r["results"], "makespan")), pct(r["score"]), r["cand"].get("status")] for r in rows[:12]]), ""]
    else:
        lines += ["还没有任何候选或出厂档位跑完五个负载。", ""]
    lines += ["## 已试过的候选（之前的代）", "", tried_table(state, generation), ""]
    meta = state["meta"]
    lines += ["## 经验教训", "", meta.get("lessons_md") or "（还没有）", "",
              "## 本代提示", "", "给提案人：%s" % (meta.get("proposer_hints") or "（无）"), ""]
    notes = meta.get("review_notes") or []
    if notes:
        lines += ["## 红队留下的修改点（冠军前审查淘汰的候选）", ""]
        lines += ["- %s" % note for note in notes[-8:]] + [""]
    lines += ["## 机制地图", ""]
    counts = map_counts(state)
    total = len(config.MECHANISM_CELLS)
    tried = sum(1 for c in config.MECHANISM_CELLS if counts.get(c))
    lines += ["已试 %d / %d 格。按「信号 × 动作」统计已试格数（每格含 时机 × 反馈 的全部小格）：" % (tried, total), ""]
    lines += [table(["信号 \\ 动作"] + list(config.ACTIONS),
                    [[s] + [sum(1 for t in config.TIMINGS for f in config.FEEDBACKS if counts.get("%s/%s/%s/%s" % (s, a, t, f)))
                            for a in config.ACTIONS] for s in config.SIGNALS]), ""]
    untested = [c for c in config.MECHANISM_CELLS if not counts.get(c)]
    lines += ["完全没碰过的格子（最多列 40 个）：" + "、".join(untested[:40]) if untested else "机制地图上已没有未试格子。", ""]
    lens = roles_lens(state, lab)
    lines += ["## 本代的视角", "", "提案组 %s 本代优先从「%s」出发思考。这只是起点，不限制你。" % (lab, lens), ""]
    lines += operator_notes(state)
    (daemon.ws / "digest" / ("gen_%d" % generation)).mkdir(parents=True, exist_ok=True)
    (daemon.ws / "digest" / ("gen_%d" % generation) / ("context_%s.md" % lab)).write_text("\n".join(lines), encoding="utf-8")
    return "digest/gen_%d/context_%s.md" % (generation, lab)


def _mean(results, key):
    return statistics.mean(r[key] for r in results.values())


def operator_notes(state):
    """What the operator changed about the measuring conditions, for every role that reads results.

    ``state['operator_notes']`` is a list of {at, text}; the daemon never writes it.
    """
    notes = (state.get("operator_notes") or [])[-5:]
    if not notes:
        return []
    return ["## 运维备注（测量条件的变化）", ""] + ["- %s：%s" % (note.get("at", ""), note.get("text", "")) for note in notes] + [""]


def open_tier_of(state):
    rung = int(state.get("ladder") or 0)
    return max([t for t, at in config.TIER2_RUNG.items() if rung >= at] or [0])


def scope_tiers(state):
    """Names of the tier-2 tiers that are open."""
    from . import scope
    return [scope.TIER2[t]["name"] for t in sorted(config.TIER2_RUNG) if t <= open_tier_of(state)]


def roles_lens(state, lab):
    """The lens one proposal group starts from in a generation. Groups of one generation never share a lens."""
    labs = config.LABS
    index = (state["gen"]["n"] * len(labs) + labs.index(lab)) % len(config.LENSES)
    return config.LENSES[index]


def map_counts(state):
    return {cell: len(ids) for cell, ids in (state.get("map") or {}).items() if ids}


def write_run_digests(daemon, generation):
    """The proposers' input: each workload's numbers, baseline, factory arms and the current champion."""
    state = daemon.state
    champion = state["candidates"].get(state.get("champion")) if state.get("champion") else None
    lines = ["# 逐负载数字（第 %d 代）" % generation, "",
             "数字由程序从运行记录算出。时间轴是其中一轮的，用于看形状；均值才是结论。", ""]
    for w in W:
        lines += [workload_block(daemon, w, config.WORKLOADS[w]["title"], champion), ""]
    folder = daemon.ws / "digest" / ("gen_%d" % generation)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run_digests.md").write_text("\n".join(lines), encoding="utf-8")


EVALUATION_RULES = """## 评价规则（冻结，不能修改；写在这里，免得靠猜）

参照对象：有冠军时是冠军的确认轮次；没有冠军时是出厂参考里总分最高的一档。改进 =（参照均值 − 候选均值）/ 参照均值，正数是改进。
- 每个负载的得分 = 0.5 × 平均 TTFT 改进 + 0.5 × 完成时间改进。排序分 = 0.5 ×（各负载得分的平均值）+ 0.5 ×（最差负载的得分）。
- 第 1 级（每个负载 1 轮）：任何一个负载上，一项指标比参照对象差出噪声带的两倍，即淘汰。
- 第 2 级（合计 2 轮）：相对参照对象，平均 TTFT 改进 > 0 且平均完成时间改进 > 0，并且任何一个负载上任何一个指标不低于 -10%%。
- 第 3 级（合计 %(confirm)d 轮，分不出高低时加到 %(most)d 轮；同时跑压力套）：
  - 相对参照对象：排序分的 95%% 单侧下界 > 0，并且没有任何负载上任何指标出现超出噪声的回退；
  - 相对默认策略 light：两个指标的平均改进都 > 0，并且没有任何负载上任何指标出现超出噪声的回退。
  回退 = 候选均值 − 参照均值 > max(0.5%% × 参照均值, %(z).3f × 标准误)。
- 冠军前审查：通过第 3 级后，红队审查一次并跑它指定的攻击负载。红队要求修改或否决，即淘汰。压力套上不得比 light 差；留一法：去掉任何一个负载后仍在前三；卡片里承诺的诊断量要兑现，否则记为未解释收益。
- 门禁不过、冒烟失败、回放失败两次：直接淘汰，没有修订。
- 噪声带 = 第 0 代各参考档在该负载该指标上相对标准差的最大值，不低于 0.5%%。
"""


def _ledger_events(ws):
    events = []
    try:
        with (Path(ws) / "ledger.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return events


def mechanism_text(card):
    """('信号 × 动作 · 时机 · 反馈', '参数取值') of a candidate card."""
    card = card if isinstance(card, dict) else {}
    mechanism = card.get("mechanism") if isinstance(card.get("mechanism"), dict) else {}

    def join(axis):
        value = mechanism.get(axis)
        if isinstance(value, list):
            return "/".join(str(item) for item in value) or "?"
        return str(value) if value else "?"

    params = card.get("params") if isinstance(card.get("params"), dict) else {}
    values = ", ".join("%s=%s" % (name, spec.get("value") if isinstance(spec, dict) else spec) for name, spec in params.items())
    return "%s × %s · %s · %s" % (join("signal"), join("action"), join("timing"), join("feedback")), values or "无"


def _clip(text, limit=900):
    return str(text or "（卡片里没有写）").replace("\n", " ").strip()[:limit] or "（卡片里没有写）"


def write_generation_report(daemon):
    """Facts of one generation for the stall review; written by the program, not by a model."""
    state = daemon.state
    generation = state["gen"]["n"]
    lines = ["# 第 %d 代报告" % generation, ""]
    mine = [cand for cand in state["candidates"].values() if cand.get("gen") == generation]
    rows = []
    for cand in mine:
        mechanism, params = mechanism_text(cand.get("card"))
        rows.append([cand["id"], cand["kind"], (cand.get("card") or {}).get("name", ""), mechanism, params, cand.get("status"),
                     "第 %s 级" % reached_level(cand), pct(cand.get("score")), cand.get("reason") or ""])
    lines += [table(["候选", "类型", "名称", "机制：信号 × 动作 · 时机 · 反馈", "参数", "状态", "到达", "排序分", "原因"], rows)
              or "（本代没有候选）", ""]
    per_workload = [row for row in scored(state, with_factory=False) if row["cand"].get("gen") == generation]
    lines += ["## 本代候选的逐负载结果", "",
              "相对默认策略 light，正数是改进。取该候选轮次最多的一组回放（确认优先于筛选）。", ""]
    for row in per_workload:
        cand = row["cand"]
        measured = []
        for workload, result in row["results"].items():
            runs = ((cand.get("runs") or {}).get(workload) or {}).get(row["tag"]) or []
            measured.append([workload, pct(result["ttft"]), pct(result["makespan"]), result["cand_n"], "是" if result["regresses"] else ""])
        lines += ["### %s（%s）" % (row["id"], (cand.get("card") or {}).get("name", "")), ""]
        lines += [table(["负载", "平均TTFT 改进", "完成时间 改进", "轮次", "回退"], measured), ""]
    if not per_workload:
        lines += ["本代没有跑完五个负载的候选。", ""]
    rejected = [cand for cand in mine if cand.get("status") == "rejected" and cand.get("level1")]
    if rejected:
        lines += ["## 第 1 级淘汰的明细", "", table(["候选", "淘汰原因"], [[cand["id"], cand.get("reason", "")] for cand in rejected]), ""]
    described = [cand for cand in mine if cand.get("card")]
    if described:
        lines += ["## 本代候选的卡片自述（提案人写的，不是结论）", ""]
        for cand in described:
            card = cand["card"]
            lines += ["### %s（%s）" % (cand["id"], card.get("name", "")), "",
                      "原因链：%s" % _clip(card.get("causal")), "",
                      "预设的失败形态：%s" % _clip(card.get("failure")), "",
                      "全文见 `candidates/%s/CARD.md`。" % cand["id"], ""]
    lines += operator_notes(state)
    lines += [EVALUATION_RULES % dict(confirm=config.CONFIRM_RUNS, most=config.MAX_CONFIRM_RUNS, z=evaluator.Z95)]
    lines += ["冠军：%s。连续没有候选通过第 2 级：%d 代（满 %d 代复盘一次）。停滞阶梯：第 %d 级。已放开到第二梯队第 %d 档。" % (
        state.get("champion") or "无", state.get("stall", 0), config.STALL_GENERATIONS, state.get("ladder", 0), open_tier_of(state)), ""]
    notes = state["meta"].get("review_notes") or []
    if notes:
        lines += ["## 红队留下的修改点", ""] + ["- %s" % note for note in notes[-10:]] + [""]
    tasks = [(t, r) for t, r in state["tasks"].items() if "g%d" % generation in t or ("_%d_" % generation) in t]
    if tasks:
        lines += [table(["任务", "角色", "状态", "用时 min", "步数"], [["`%s`" % t, r.get("role"), r.get("status"), num((r.get("duration_s") or 0) / 60, 1), r.get("steps")] for t, r in tasks]), ""]
    lines += ["## 经验教训（供你修订）", "", state["meta"].get("lessons_md") or "（还没有）", ""]
    lines += ["## 假设库（供你修订）", "", "```", json.dumps(state["meta"].get("hypotheses") or [], ensure_ascii=False, indent=1), "```", ""]
    folder = daemon.ws / "generations" / ("gen_%d" % generation)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.md").write_text("\n".join(lines), encoding="utf-8")
    return "generations/gen_%d/report.md" % generation


# ---------------------------------------------------------------- dashboard

STYLE = """body{font:14px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:0;background:#0f1419;color:#dfe6ee}
header{display:flex;gap:18px;align-items:center;padding:12px 20px;background:#151b23;border-bottom:1px solid #263241;flex-wrap:wrap}
h1{font-size:18px;margin:0} h2{font-size:15px;margin:18px 0 6px;color:#8fb8ff}
main{padding:12px 20px 40px} .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:16px}
.card{background:#151b23;border:1px solid #263241;border-radius:8px;padding:12px 14px}
table{border-collapse:collapse;width:100%} th,td{padding:3px 8px;text-align:right;border-bottom:1px solid #222b36;white-space:nowrap}
th:first-child,td:first-child{text-align:left} th{color:#93a4b8;font-weight:600}
.pos{color:#5ad18f} .neg{color:#ff7a7a} .muted{color:#7d8b9d} .warn{color:#ffcf5c}
.kpi{font-size:22px;font-weight:600} .lbl{color:#93a4b8;font-size:12px}
.mapg{display:grid;grid-template-columns:repeat(9,1fr);gap:3px;font-size:11px} .mapg div{background:#1b232e;padding:3px 4px;text-align:center;border-radius:3px}
a{color:#8fb8ff} pre{white-space:pre-wrap;font-size:12px;background:#0b0f14;padding:8px;border-radius:6px;max-height:260px;overflow:auto}
"""


def _class(value):
    return "pos" if value > 0.005 else ("neg" if value < -0.005 else "muted")


class Dashboard:
    def __init__(self, daemon):
        self.d = daemon
        self.state = daemon.state

    def render(self):
        state, d = self.state, self.d
        elapsed = _now() - state.get("created", _now())
        champion = state["candidates"].get(state.get("champion")) if state.get("champion") else None
        base = baseline_series(state)
        head = "读调度策略自动调优看板 · 第 %d 代 · 已运行 %s · %s" % (
            state["gen"]["n"], _dur(elapsed), {"run": "运行中", "stage0": "第 0 代准备", "paused": "已暂停", "stopping": "正在收尾",
                                               "stopped": "已停止", "needs_human": "需要人工处理"}.get(state["phase"], state["phase"]))
        parts = [head_html(head, state, champion), '<div class="grid">']
        parts.append(card("相对默认策略的改进（冠军）", improvements_table(state, champion, base)))
        parts.append(card("出厂参考（相对默认策略）", factory_table(state)))
        parts.append(card("排行榜（前 10，相对默认策略）", leaderboard_table(state)))
        parts.append(card("改进趋势（排序分，按代）", trend_svg(state)))
        parts.append(card("机制地图：信号 × 动作（数字是已试的小格数）", map_html(state)))
        parts.append(card("正在运行与最近结果", live_table(state, d)))
        parts.append(card("停滞阶梯与复盘", ladder_html(state, d)))
        parts.append(card("用量与健康", usage_table(state, d)))
        parts.append(card("提示与告警", alerts_html(state)))
        parts.append("</div>")
        link = lambda text, path: '<a href="%s">%s</a>' % (path, text)  # noqa: E731
        rendered = _now()
        parts.append('<p class="muted">更新于 %s · %s · %s · %s · %s · 刷新：每 60 秒</p>' % (
            time.strftime("%H:%M:%S", time.localtime(rendered)), link("账本 ledger.jsonl", "../ledger.jsonl"),
            link("代码地图", "../digest/code_map.md"), link("参数登记表", "../digest/params.md"), link("当前冠军", "../digest/champion.md")))
        # The page only changes while the daemon renders it. A daemon that is down, or a supervisor that
        # gave up on it, leaves the last page standing: say so on the page itself, however it was loaded.
        page = "<!doctype html><html lang='zh'><head><meta charset='utf-8'><meta http-equiv='refresh' content='60'>" \
               "<title>读调度策略自动调优看板</title><style>%s</style></head><body>%s%s</body></html>" % (
                   STYLE, "\n".join(parts), STALE_SCRIPT.replace("RENDERED_MS", str(int(rendered * 1000))))
        out = d.ws / "dashboard" / "index.html"
        tmp = out.with_name("index.html.tmp")
        tmp.write_text(page, encoding="utf-8")
        tmp.replace(out)


STALE_SCRIPT = """<script>
(function () {
  var staleMinutes = Math.floor((Date.now() - RENDERED_MS) / 60000);
  if (staleMinutes < 5) return;
  var box = document.createElement("div");
  box.style.cssText = "border:1px solid #ff7a7a;padding:10px 14px;margin:10px 0;color:#ff7a7a";
  box.textContent = "看板已经 " + staleMinutes + " 分钟没有更新：守护进程可能已经停止。" +
    "查看工作区里的 SUPERVISOR_STOPPED.txt、NEEDS_HUMAN.md 和 daemon.log。";
  document.body.insertBefore(box, document.body.firstChild);
})();
</script>"""


def _now():
    import time
    return time.time()


def _dur(seconds):
    seconds = int(max(0, seconds))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    return ("%d 天 " % days if days else "") + "%d 小时 %d 分" % (hours, rest // 60)


def card(title, body):
    return "<div class='card'><h2>%s</h2>%s</div>" % (html.escape(title), body)


def head_html(head, state, champion):
    alerts = [a for a in state.get("alerts", []) if a["level"] in ("warn", "error")]
    text = "<h1>%s</h1><span class='lbl'>冠军</span> <b>%s</b> <span class='muted'>%s</span>" % (
        html.escape(head), html.escape(state.get("champion") or "无"),
        html.escape(((champion or {}).get("card") or {}).get("name", "")) if champion else "")
    if state.get("needs_human"):
        text += "<div class='neg'>需要人工处理：%s</div>" % html.escape(state["needs_human"])
    if alerts:
        text += "<div class='warn'>最近告警：%s</div>" % html.escape(alerts[-1]["text"])
    if state["env"].get("waiting_reason"):
        text += "<div class='warn'>环境：%s，自 %s 等待中</div>" % (html.escape(state["env"]["waiting_reason"]), state["env"].get("waiting_since"))
    return "<header>%s</header>" % text


def improvements_table(state, champion, base):
    rows = []
    bounds = state.get("bounds") or {}
    if champion:
        res = evaluator.workload_result(base, series(champion.get("runs"), "confirm") or series(champion.get("runs"), "screen"))
        for w in W:
            r = res.get(w)
            b = bounds.get(w, {})
            rows.append("<tr><td>%s</td><td>%s</td><td class='%s'>%s</td><td>%s</td><td class='%s'>%s</td><td>%s</td></tr>" % (
                html.escape(config.WORKLOADS[w]["title"]), num(r["cand_ttft"]) if r else "-", _class(r["ttft"] if r else 0),
                pct(r["ttft"]) if r else "-", num(r["cand_makespan"]) if r else "-", _class(r["makespan"] if r else 0),
                pct(r["makespan"]) if r else "-",
                "参考 %s / %s" % (num(b.get("no_contention_ttft"), 2), num(b.get("no_contention_makespan"), 2)) if b else "-"))
    return ("<table><tr><th>负载</th><th>冠军 TTFT s</th><th>改进</th><th>冠军 完成 s</th><th>改进</th><th>无争用参考</th></tr>%s</table>"
            % "".join(rows) if rows else "<p class='muted'>还没有冠军。参照对象是出厂参考里最好的一档。</p>")


def factory_table(state):
    rows = factory_scores(state)
    if not rows:
        return "<p class='muted'>出厂参考还没有数据。</p>"
    return "<table><tr><th>档位</th><th>平均TTFT</th><th>完成时间</th><th>排序分</th></tr>%s</table>" % "".join(
        "<tr><td>%s</td><td class='%s'>%s</td><td class='%s'>%s</td><td class='%s'>%s</td></tr>" % (
            html.escape(r["cand"]["card"]["name"]), _class(_mean(r["results"], "ttft")), pct(_mean(r["results"], "ttft")),
            _class(_mean(r["results"], "makespan")), pct(_mean(r["results"], "makespan")), _class(r["score"] or 0), pct(r["score"]))
        for r in rows)


def models_actually_used(state):
    """( {"<model id> (<reasoning level>)": tasks}, tasks without a record )

    Read from opencode's own sessions, not from what the roles were assigned: its provider is the user's
    gateway and is called "kimi" for every model it carries, GLM included, which reads as if a Kimi model
    were in use. The model id is what tells them apart.
    """
    from . import llm
    index = llm.session_model_index()
    counts, unverified = {}, 0
    for record in (state.get("tasks") or {}).values():
        models = record.get("models")
        key = max(models, key=models.get) if models else index.get(record.get("session_id"))
        if not key:
            unverified += 1
            continue
        name, _, variant = key.partition("#")
        name = name.rsplit("/", 1)[-1] + ("" if variant in ("default", "") else "（%s 档）" % variant)
        counts[name] = counts.get(name, 0) + 1
    return counts, unverified


def usage_table(state, daemon):
    kinds = state.get("runs_by_kind", {})
    total = sum(kinds.values())
    glm = state["tokens"].get("glm", {})
    other = sum(sum(row.get(k, 0) for k in ("input", "output", "reasoning"))
                for family, row in state["tokens"].items() if family not in ("glm", "by_role", "by_model"))
    health = state["env"].get("health") or {}
    try:
        used, unverified = models_actually_used(state)
        used_text = "、".join("%s ×%d" % (name, count) for name, count in sorted(used.items(), key=lambda item: -item[1])) \
            + ("；无法核对 %d 次" % unverified if unverified else "")
        if not used and not unverified:
            used_text = "还没有任务"
    except Exception as error:  # noqa: BLE001 - the dashboard must render
        used_text = "读不到 opencode 的记录：%r" % error
    return "<table>%s</table>" % "".join(
        "<tr><td class='lbl'>%s</td><td>%s</td><td class='lbl'>%s</td><td>%s</td></tr>" % (pair[0][0], pair[0][1], pair[1][0], pair[1][1])
        for pair in [
            (("运行轮次", "%d（成功 %d，失败 %d）" % (state["runs_total"], state["runs_ok"], state["runs_failed"])),
             ("回放并行度", "%d（一次一轮）" % config.PARALLEL)),
            (("GLM token", "%.2f 亿（%d 次调用）" % (sum(glm.get(k, 0) for k in ("input", "output", "reasoning")) / 1e8, glm.get("calls", 0))),
             ("非 GLM 模型 token", "%.0f 万" % (other / 1e4))),
            (("实际使用的模型（opencode 的记录）", html.escape(used_text)),
             ("kimi 字样", "来自网关（提供商）的名字，GLM 也挂在它下面；模型看后半段")),
            (("提案 / 调参（轮次）", "%d / %d" % (kinds.get("llm", 0), kinds.get("param", 0))),
             ("连续没有候选通过第 2 级", "%d 代（满 %d 代复盘）" % (state.get("stall", 0), config.STALL_GENERATIONS))),
            (("WSL", "正常" if health.get("ok") else ("异常：%s" % health.get("reason"))),
             ("漂移", "对照连续偏离 %d 次" % state.get("drift_strikes", 0))),
            (("排队 / 在跑", "%d / %d" % (len(state["queue"]), len(state["active"]))),
             ("运行目录占用", html.escape(daemon.state["env"].get("disk", "?")))),
        ])


def trend_svg(state):
    history = state.get("history") or []
    width, height, pad = 560, 170, 34
    if len(history) < 2:
        return "<p class='muted'>完成两代后显示趋势。</p>"
    values = [100 * (h.get("best_score") or 0) for h in history]
    lo, hi = min(0, min(values)), max(1, max(values))
    x = lambda i: pad + (width - 2 * pad) * i / (len(values) - 1)  # noqa: E731
    y = lambda v: height - pad - (height - 2 * pad) * (v - lo) / (hi - lo)  # noqa: E731
    points = " ".join("%.1f,%.1f" % (x(i), y(v)) for i, v in enumerate(values))
    return "<svg viewBox='0 0 %d %d' width='100%%' style='max-width:620px'><polyline fill='none' stroke='#5ad18f' stroke-width='2' points='%s'/>%s%s</svg>" % (
        width, height, points,
        "".join("<circle cx='%.1f' cy='%.1f' r='3' fill='#5ad18f'/><text x='%.1f' y='%.1f' fill='#93a4b8' font-size='11' text-anchor='middle'>%s</text>"
                % (x(i), y(v), x(i), y(v) - 8, ("第%d代" % h["gen"]) if i in (0, len(values) - 1) or h.get("promoted") else "")
                for i, (v, h) in enumerate(zip(values, history))),
        "<text x='%d' y='%d' fill='#93a4b8' font-size='11'>0%%</text>" % (6, y(0) + 4))


def map_html(state):
    counts = map_counts(state)
    cells = ["<div class='muted'>信号 \\ 动作</div>"] + ["<div class='muted'>%s</div>" % a for a in config.ACTIONS]
    for s in config.SIGNALS:
        cells.append("<div class='muted' style='text-align:left'>%s</div>" % s)
        for a in config.ACTIONS:
            n = sum(1 for t in config.TIMINGS for f in config.FEEDBACKS if counts.get("%s/%s/%s/%s" % (s, a, t, f)))
            shade = int(40 + 150 * n / (len(config.TIMINGS) * len(config.FEEDBACKS)))
            cells.append("<div style='color:rgb(%d,225,%d)'>%d</div>" % (60 + 180 * n / 8, 140 - 60 * n / 8, n))
    return "<div class='mapg'>%s</div><p class='muted'>已试 %d / %d 格</p>" % (
        "".join(cells), sum(1 for c in config.MECHANISM_CELLS if counts.get(c)), len(config.MECHANISM_CELLS))


def leaderboard_table(state):
    rows = scored(state)
    if not rows:
        return "<p class='muted'>还没有跑完五个负载的候选。</p>"
    return "<table><tr><th>候选</th><th>类型</th><th>轮次</th><th>平均TTFT</th><th>完成时间</th><th>排序分</th><th>状态</th></tr>%s</table>" % "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td class='%s'>%s</td><td class='%s'>%s</td><td class='%s'>%s</td><td>%s</td></tr>" % (
            html.escape(r["id"]), r["cand"].get("kind", "factory"), r["tag"], _class(_mean(r["results"], "ttft")), pct(_mean(r["results"], "ttft")),
            _class(_mean(r["results"], "makespan")), pct(_mean(r["results"], "makespan")), _class(r["score"] or 0), pct(r["score"]),
            html.escape(str(r["cand"].get("status")))) for r in rows[:10])


def live_table(state, daemon):
    rows = []
    for run_id, item in sorted(state["active"].items(), key=lambda kv: kv[1]["started"]):
        rows.append("<tr><td>%s</td><td>%s</td><td>槽位 %d</td><td>%s</td></tr>" % (run_id, item.get("workload", "-"), item["slot"], _dur(_now() - item["started"])))
    last = state["dashboard"].get("last_run") or {}
    recent = [e for e in daemon.store.events("run_finished", reverse=True, limit=12)]
    body = "<table><tr><th>运行</th><th>负载</th><th>槽位</th><th>已用时</th></tr>%s</table>" % "".join(rows) if rows else "<p class='muted'>现在没有在跑的轮次。</p>"
    body += "<table><tr><th>最近完成</th><th>负载</th><th>标签</th><th>候选</th><th>TTFT</th><th>完成</th><th>状态</th></tr>%s</table>" % "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='%s'>%s</td></tr>" % (
            e.get("run"), e.get("workload"), e.get("tag"), e.get("cand") or "-", num(e.get("ttft")), num(e.get("makespan"), 2),
            "pos" if e.get("status") == "done" else "neg", html.escape(str(e.get("status"))) + (": " + html.escape(str(e.get("error"))[:80]) if e.get("error") else ""))
        for e in recent)
    return body


def ladder_html(state, daemon):
    rung = min(state.get("ladder", 0), len(config.LADDER) - 1)
    items = "".join("<div class='%s'>%s %s</div>" % ("" if i == rung else "muted", "▶" if i == rung else "·", html.escape(text))
                    for i, text in enumerate(config.LADDER))
    tiers = "、".join(scope_tiers(state)) or "无"
    dossier = (daemon.ws / "meta" / "exhaustion.md")
    counts = map_counts(state)
    untested = sum(1 for c in config.MECHANISM_CELLS if not counts.get(c))
    return "<p>连续未更替冠军：%d 代（满 %d 代升一级）。已放开第二梯队：%s。停滞阶梯：第 %d 级。连续没有候选通过第 2 级：%d 代。</p><pre>%s</pre><p>机制地图未试格：%d。假设库：%d 条。%s</p>" % (
        state.get("stagnation", 0), config.STAGNATION_GENERATIONS, tiers, state.get("ladder", 0), state.get("stall", 0), items, untested,
        len(state["meta"].get("hypotheses") or []), "枯竭档案已生成，见 meta/exhaustion.md。" if dossier.exists() else "尚未生成枯竭档案。")


def alerts_html(state):
    alerts = state.get("alerts") or []
    return "<pre>%s</pre>" % html.escape("\n".join("%s [%s] %s" % (a["at"], a["level"], a["text"]) for a in alerts[-12:])) if alerts else "<p class='muted'>没有告警。</p>"
