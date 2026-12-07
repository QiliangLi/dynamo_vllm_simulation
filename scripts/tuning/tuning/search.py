"""One generation of the search (docs/新策略自动调优任务说明-20261128.md, section 6.1) and the loop around it.

A generation has four steps: open, propose, pipeline, close. In the pipeline every candidate
advances by its own status:

    drafted → ready → (static gate, unit tests, smoke) → smoke → screen (1 round) → screen (2 rounds)
            → confirm (5 rounds and the stress suite) → review → champion | rejected
    ready → (static gate) → screen → ...     (a parameter candidate, or a proposal without code)

A candidate that fails a gate, a smoke replay or a level is rejected; nothing is sent back for
revision. While the proposals are being written, parameter candidates made by param_search.py go
through the replay queue, one workload at a time. After ``STALL_GENERATIONS`` generations without a
candidate past level 2, the meta-strategist reviews once (step meta).

``Search.step`` advances by one unit of work and returns; it is safe to call it again after a crash.
"""
import copy
import hashlib
import json
import re
import shutil
import statistics
import sys
import time
import traceback
from collections import Counter
from pathlib import Path

from . import config, evaluator, gates, param_search, roles, wsl
from .report import (_mean_digest, baseline_series, best_factory, digests_of, factory_series, leave_one_out,
                     open_tier_of, reference_series, series, stress_results, write_baseline_digest,
                     write_champion_digest, write_context, write_factory_digest, write_generation_report,
                     write_run_digests)
from .daemon import queued_key
from .store import read_json, write_json

ACTIVE = ("drafted", "ready", "smoke", "screen", "confirm", "review")
# The smoke replays run on the usual workload and on 540: 540 has 540 requests, about 8000 ledger events
# before the first denial, and a run with both switches off keeps only 10000. Past EVENT_LIMIT the
# candidate is rejected before any screening run is spent on it.
SMOKE_WORKLOADS = (config.SMOKE_WORKLOAD, "540")
EVENT_LIMIT = 9200
GATEWAY_FAILURE_GENERATIONS = 3   # generations in a row in which no proposal task ran: ask for a person


def normalize_overlay(folder):
    """Put files that were written one directory too deep where they belong; returns what it did.

    A few proposers took "the paths match the package" to include the package's own folder and wrote
    ``overlay/dynamo_vllm_cpu_sim/sim/...``. The gate refused them as out of scope. The shell denies rm,
    del and mv, so they could not undo it: one spent three revision rounds on it and was lost. Where a
    file exists at both places the newer one wins.
    """
    overlay = Path(folder) / "overlay"
    deep = overlay / "dynamo_vllm_cpu_sim"
    if not deep.is_dir():
        return []
    done = []
    for path in sorted(p for p in deep.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        target = overlay / path.relative_to(deep)
        name = path.relative_to(overlay).as_posix()
        if target.exists() and target.stat().st_mtime >= path.stat().st_mtime:
            path.unlink()
            done.append("dropped %s (the copy at the right path is newer or equal)" % name)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                target.unlink()
            shutil.move(str(path), str(target))
            done.append("moved %s to %s" % (name, target.relative_to(overlay).as_posix()))
    for path in sorted((p for p in deep.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
        except OSError:
            pass
    try:
        deep.rmdir()
    except OSError:
        pass
    return done


def finding_text(item):
    """One red-team finding as a line of text.

    The reviewers write findings as objects (id, severity, point, evidence, consequence, fix) or as
    strings. The first real rejection joined objects as if they were strings and stopped the
    generation: the pipeline step raised on every pass until the daemon was restarted.
    """
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        head = "、".join(str(item[key]) for key in ("id", "severity") if item.get(key))
        body = next((str(item[key]) for key in ("point", "title", "issue", "summary", "description", "consequence", "fix")
                     if item.get(key)), json.dumps(item, ensure_ascii=False))
        return "%s：%s" % (head, body) if head else str(body)
    return str(item)


# What ``evaluator.clearly_worse`` prints for one level-1 failure: workload, metric, how much worse, the line.
LEVEL1_ITEM = re.compile(r"^(.+?) 的(平均 TTFT|完成时间)低了 ([\d.]+)%（噪声带 ([\d.]+)%）$")


def level1_wording(items, bands):
    """The level-1 failures with the noise band named as well as the line.

    The frozen evaluator compares with the band times the level-1 factor and prints that line under the
    label "noise band": 1.6% for a workload whose band is 0.8%. Proposers read these reasons in the
    tried-candidates table, and a metric shown at twice its noise reads as one where more is luck.
    """
    out = []
    for item in items:
        match = LEVEL1_ITEM.match(item)
        band = ((bands.get(match.group(1)) or {}).get("ttft" if match.group(2) == "平均 TTFT" else "makespan")
                if match else None)
        if band is None:
            out.append(item)
            continue
        out.append("%s 的%s低了 %s%%（噪声带 %.1f%%，第 1 级的线是它的 %.0f 倍：%.1f%%）"
                   % (match.group(1), match.group(2), match.group(3), 100 * band,
                      config.LEVEL1_NOISE_MULTIPLE, float(match.group(4))))
    return out


def flow_digest():
    """A fingerprint of the flow's own code: tells a start after a deploy from a relaunch of the same code."""
    parts = [hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(Path(__file__).parent.glob("*.py"))]
    return hashlib.sha256("".join(parts).encode("ascii")).hexdigest()[:16]


class Search:
    def __init__(self, daemon):
        self.d = daemon
        self.state = daemon.state
        self.ws = daemon.ws

    # ------------------------------------------------------------ plumbing

    def step(self):
        self.tick_params()
        self.tick_reference()
        getattr(self, "step_" + self.state["gen"]["step"])()
        self.watch_idle()

    # An active candidate always has something in flight: a replay waiting or running, or a model task
    # running. One that waits for neither is decided in the next pass; standing that way is a defect.
    IDLE_WARN_S = 900
    IDLE_REPEAT_S = 3600
    STATUS_NAMES = dict(drafting="提案中", drafted="已交付", ready="待门禁", smoke="冒烟", screen="筛选", confirm="确认",
                        review="冠军前审查")

    def watch_idle(self):
        """Report an active candidate that has nothing in flight.

        The first real run lost four and a half hours to one that nobody saw (generation 18, 2026-12-01):
        it stood in "confirm" with no replay queued and nothing running, and the generation did not close.
        """
        state = self.state
        if state.get("phase") != "run":
            return
        now = time.time()
        running = [task for task, row in (state.get("tasks") or {}).items() if row.get("status") == "running"]
        launched = {row.get("cand") for row in (state.get("active") or {}).values()}
        for cand_id in self.active():
            cand = self.cand(cand_id)
            waiting = (any((cand.get("queued") or {}).values()) or cand_id in launched
                       or (cand["status"] == "confirm" and self.reference_short())
                       or any(task == "redteam_" + cand_id or (cand.get("lab") and task.endswith("_" + cand["lab"]))
                              for task in running))
            if waiting:
                cand.pop("idle_since", None)
                continue
            since = cand.get("idle_since") or now
            cand["idle_since"] = since
            if now - since >= self.IDLE_WARN_S and now - (cand.get("idle_reported") or 0) >= self.IDLE_REPEAT_S:
                cand["idle_reported"] = now
                minutes = (now - since) / 60
                self.d.alert("候选 %s 停在「%s」%.0f 分钟，没有任何在途的回放或模型任务：流程在等一个不会来的东西"
                             % (cand_id, self.STATUS_NAMES.get(cand["status"], cand["status"]), minutes), level="warn")
                self.log("candidate_idle", cand=cand_id, status=cand["status"], minutes=round(minutes))

    def log(self, event, **fields):
        self.d.log(event, gen=self.state["gen"]["n"], **fields)

    @property
    def read_shell(self):
        """Read-only commands. The digests are written by the program, so no analysis tool is needed."""
        return roles.READ_SHELL

    def cand(self, cand_id):
        return self.state["candidates"][cand_id]

    def cand_dir(self, cand_id):
        return self.ws / "candidates" / cand_id

    def capabilities(self):
        return frozenset(self.state.get("capabilities") or ("bandwidth", "snapshot"))

    def members(self, kind=None):
        gen = self.state["gen"]
        ids = list(gen.get("llm") or []) + list(gen.get("param") or [])
        return [c for c in ids if kind is None or self.cand(c)["kind"] == kind]

    def active(self, kind=None):
        return [c for c in self.members(kind) if self.cand(c)["status"] in ACTIVE]

    def new_candidate(self, **fields):
        self.state["cand_seq"] = self.state.get("cand_seq", 0) + 1
        cand_id = "c%04d" % self.state["cand_seq"]
        self.state["candidates"][cand_id] = dict(id=cand_id, created=time.time(), runs={}, queued={}, gate=None,
                                                 reason="", score=None, fail={}, level=0, **fields)
        self.cand_dir(cand_id).mkdir(parents=True, exist_ok=True)
        self.log("candidate_created", cand=cand_id, candidate_kind=fields.get("kind"))
        return cand_id

    def reject(self, cand_id, reason):
        self.cand(cand_id).update(status="rejected", reason=reason[:700])
        self.log("candidate_rejected", cand=cand_id, reason=reason[:300])

    def enqueue(self, cand_id, tag, rounds, workloads=None, stress=False, exclusive=None):
        """Queue replays so that every workload ends with ``rounds`` finished runs under ``tag``.

        Confirmations, attacks and the final runs are measured alone (no other replay in flight,
        zero port offset); screening may share the machine, but the workflow always replays one at a time.
        """
        cand = self.cand(cand_id)
        if exclusive is None:
            exclusive = tag in ("confirm", "attack", "final")
        folder = self.cand_dir(cand_id)
        overlay = folder / "overlay"
        policy_path = folder / "policy.json"
        if stress:
            known = cand.get("attack_specs") or []
            cand["attack_specs"] = known + [name for name in (workloads or []) if name not in known]
        for workload in workloads or list(config.WORKLOADS):
            spec = config.STRESS_SPECS.get(workload) if stress else None
            have = len((cand["runs"].get(workload) or {}).get(tag) or [])
            key = queued_key(tag, workload)
            outstanding = cand["queued"].get(key, 0)
            for _ in range(max(0, rounds - have - outstanding)):
                self.d.new_run(workload, "candidate", tag, cand=cand_id, gen=cand["gen"],
                               stress=workload if stress else None, workers=(spec or {}).get("workers", 4) if spec else 4,
                               overlay=overlay if overlay.exists() else None,
                               policy=read_json(policy_path) if policy_path.exists() else None,
                               max_tier=cand.get("tier", 0), exclusive=exclusive)
                cand["queued"][key] = outstanding + 1
                outstanding += 1

    def complete(self, cand_id, tag, need, stress=False, workloads=None):
        cand = self.cand(cand_id)
        names = (cand.get("attack_specs") or []) if stress else list(config.WORKLOADS)
        if workloads is not None:
            names = workloads
        return bool(names) and all(len((cand["runs"].get(name) or {}).get(tag) or []) >= need for name in names)

    def confirm_rounds_complete(self, cand):
        """The basic confirm rounds everywhere, and the raised target where more rounds were asked for.

        Extra rounds go only to the workloads that are still uncertain (section 4), so the others stay at
        the basic count while the target rises. Demanding the target on every workload waited forever:
        generation 18 of the first real run stood still for four hours on ten rounds for two workloads
        and five for the other three. A candidate that was raised before this was recorded has no list
        of raised workloads; it is judged on what it has, and the next top-up names them. Nothing is
        judged while a confirm replay of the candidate is still in flight.
        """
        target = cand.get("confirm_target", config.CONFIRM_RUNS)
        raised = set(cand.get("confirm_more") or [])
        for name in config.WORKLOADS:
            have = len(((cand.get("runs") or {}).get(name) or {}).get("confirm") or [])
            if have < (target if name in raised else config.CONFIRM_RUNS):
                return False
            if (cand.get("queued") or {}).get(queued_key("confirm", name), 0):
                return False
        return True

    def ensure(self, task_id, role, write_paths, shell, builder, max_attempts=2, **options):
        """'wait' while the task runs, 'ok', or 'failed' after too many attempts."""
        status = self.d.task_state(task_id)
        attempts = self.state["tasks"].get(task_id, {}).get("attempts", 0)
        if status in ("none", "lost") or (status in ("error", "timeout") and attempts < max_attempts):
            if attempts >= max_attempts + 1:
                return "failed"
            self.d.start_task(task_id, role, builder(), write_paths, shell, **options)
            return "wait"
        return "wait" if status == "running" else status

    # ------------------------------------------------------------ parameter candidates

    def tick_params(self):
        """When nothing waits for the machine, evaluate the next parameter candidate (section 6.1).

        Only inside an opened generation: the first real run made one in the moment before generation 1
        opened, and step_open then replaced the generation's lists, so that candidate was never advanced.
        """
        state = self.state
        gen = state["gen"]
        if state["phase"] != "run" or not gen.get("opened") or gen.get("step") not in ("propose", "pipeline"):
            return
        if self.d.busy() or self.active("param"):
            return
        for item in param_search.plan(state, self.capabilities())[:1]:
            child = self.new_candidate(kind="param", lab=None, gen=state["gen"]["n"], tier=0, status="ready",
                                       parent=state.get("champion"), policy=item["policy"], card=item["card"],
                                       moves=item["moves"], base=item["base"], base_name=item["base_name"])
            folder = self.cand_dir(child)
            write_json(folder / "policy.json", item["policy"])
            write_json(folder / "card.json", item["card"])
            gates.write_manifest(folder)
            state["gen"].setdefault("param", []).append(child)
            self.log("param_candidate_made", cand=child, moves=item["moves"], base=item["base_name"])

    # ------------------------------------------------------------ the reference's rounds

    def reference_arm(self):
        """The factory arm a candidate is measured against while there is no champion: (arm, spec) or None.

        Pinned the first time it is asked for (``state["reference_arm"]``; a person may set it through
        ``requests/reference_arm.json``). Not "the best of the moment": stage 0 tells the six arms apart
        with three rounds each, and the top three lay within one point of each other (spread5 9.4,
        spread100 8.4, snapshot-tfs 8.1 against light). One more round of spread5 on 2026-12-01 moved its
        score under the others', and a reference that follows the leader changes with every round.
        """
        if self.state.get("champion"):
            return None
        name = self.state.get("reference_arm")
        if not name:
            best = best_factory(self.state)
            if not best:
                return None
            name = self.state["reference_arm"] = best["arm"]
            self.log("reference_pinned", arm=name)
        spec = config.FACTORY_ARMS.get(name)
        if not spec or (spec.get("needs") and spec["needs"] not in self.capabilities()):
            return None
        if min(self.reference_rounds(name).values()) < 1:
            return None
        return name, spec

    def reference_rounds(self, arm):
        return {w: len(((self.state["factory"].get(arm) or {}).get(w) or {}).get("ttft") or []) for w in config.WORKLOADS}

    def reference_missing(self):
        """{workload: rounds of the reference still to arrive}, not counting those in flight."""
        arm = self.reference_arm()
        if not arm:
            return {}
        name = arm[0]
        state = self.state
        tracked = state.setdefault("reference_runs", {})
        for run_id in [r for r in tracked if r not in state["queue"] and r not in state["active"]]:
            del tracked[run_id]                      # collected (or replaced): its round has arrived or never will
        inflight = Counter(tracked.values())
        rounds = self.reference_rounds(name)
        return {w: max(0, config.MAX_CONFIRM_RUNS - rounds[w] - inflight.get(w, 0)) for w in config.WORKLOADS}

    def reference_short(self):
        """True while a level-3 decision has to wait for rounds of the reference."""
        arm = self.reference_arm()
        return bool(arm) and min(self.reference_rounds(arm[0]).values()) < config.MAX_CONFIRM_RUNS

    def queue_reference(self, missing):
        """Queue rounds of the reference, {workload: count}; nothing for an empty or all-zero mapping."""
        arm = self.reference_arm()
        if not arm:
            return []
        name, spec = arm
        wanted = {w: n for w, n in missing.items() if n > 0}
        if not wanted:
            # Nothing to ask for: every round still missing is already in flight. This path is taken on
            # every pass while a candidate waits for those rounds. It once went on to max() of an empty
            # mapping, five passes in a row within half a minute, and the candidate (c0132, the first to
            # pass level 2 against the pinned reference, 2026-12-01) was set aside as "stuck".
            return []
        state = self.state
        if not state.get("reference_note"):
            state["reference_note"] = True
            text = "参照 %s 原有 %d 轮，补测到 %d 轮后再做第 3 级的判定：3 轮均值的抽样误差约 2%%，只够给各档排名。平时只在机器空闲时排，候选等到它时把剩余轮次直接排进队列" % (
                name, min(self.reference_rounds(name).values()), config.MAX_CONFIRM_RUNS)
            state.setdefault("operator_notes", []).append(dict(at=time.strftime("%Y-%m-%dT%H:%M:%S"), text=text))
            self.d.alert(text, level="warn")
        policy = copy.deepcopy(spec["policy"])
        if spec.get("heavy_spread") and "launch" not in policy:
            policy["launch"] = dict(heavy_spread=spec["heavy_spread"])
        ids = []
        for index in range(max(wanted.values())):
            for workload, count in wanted.items():      # round by round: no workload waits for another's twelve
                if index < count:
                    run_id = self.d.new_run(workload, name, "factory", policy=policy, exclusive=True)
                    state.setdefault("reference_runs", {})[run_id] = workload
                    self.log("reference_round_queued", arm=name, workload=workload, run=run_id,
                             rounds=self.reference_rounds(name)[workload] + index + 1, target=config.MAX_CONFIRM_RUNS)
                    ids.append(run_id)
        return ids

    def fill_reference(self):
        """What the reference still lacks, queued now: a candidate at level 3 is waiting for it."""
        self.queue_reference(self.reference_missing())

    def tick_reference(self):
        """With the machine otherwise idle, one more round of the reference while it is a factory arm.

        Stage 0 measures three rounds of each factory arm, enough to rank the arms. Three rounds of
        spread5 on 408 lay 0.9% apart where 2–3% is the usual round-to-round spread, so the mean carried a
        sampling error of about 2%: each of the first nine candidates to reach level 3 in the first real
        run (2026-11-30 to 12-01) read 0.3–3.3% worse than it on 408, and nowhere else so consistently.
        A level-3 decision waits for MAX_CONFIRM_RUNS rounds of the reference (``at_confirm``), and fills
        the rest of them at once when it has to; before that, rounds come only when nothing else waits.
        (In the first real run the trickle got about one run in eight: two hours bought five rounds.)
        """
        if self.state["phase"] != "run" or self.d.busy():
            return
        missing = self.reference_missing()
        if not any(missing.values()):
            return
        rounds = self.reference_rounds(self.reference_arm()[0])
        order = list(config.WORKLOADS)
        # The workload with the fewest rounds first, so the shortest questions are answered first.
        fewest = min((w for w in missing if missing[w]), key=lambda w: (rounds[w], order.index(w)))
        self.queue_reference({fewest: 1})

    # ------------------------------------------------------------ open

    def step_open(self):
        gen = self.state["gen"]
        if not gen.get("opened"):
            gen.update(n=gen["n"] + 1, opened=True, llm=[], param=[], promoted=None, passed2=False)
        generation = gen["n"]
        write_baseline_digest(self.d)
        write_factory_digest(self.d)
        write_champion_digest(self.d)
        write_run_digests(self.d, generation)
        # One candidate per proposal group; the groups work at the same time, from different lenses.
        for lab in config.LABS[:config.PROPOSAL_GROUPS]:
            gen["llm"].append(self.new_candidate(kind="llm", lab=lab, gen=generation, tier=open_tier_of(self.state),
                                                 status="drafting"))
        gen["step"] = "propose"

    # ------------------------------------------------------------ propose

    def step_propose(self):
        gen = self.state["gen"]
        waiting = False
        for lab, cand_id in zip(config.LABS, gen["llm"]):
            cand = self.cand(cand_id)
            if cand["status"] != "drafting":
                continue
            task = "proposer_g%d_%s" % (gen["n"], lab)
            folder = "candidates/%s" % cand_id
            status = self.ensure(task, "proposer", ["candidates/%s/**" % cand_id], roles.PROPOSER_SHELL + self.read_shell,
                                 lambda task=task, lab=lab, cand_id=cand_id, folder=folder: self.proposer_book(task, lab, cand_id, folder),
                                 max_attempts=1, timeout_min=config.TIMEOUT_MIN["proposer"])
            if status == "wait":
                waiting = True
                continue
            card, errors = gates.load_card(self.cand_dir(cand_id))
            if status == "ok" and card is not None:
                cand.update(status="drafted", card=card)
            else:
                why = self.state["tasks"].get(task, {}).get("error", "") if status != "ok" else "；".join(errors)
                cand["gateway_failure"] = status in ("error", "timeout")
                self.reject(cand_id, "提案未完成：%s" % (why or "没有交出 card.json"))
        # A proposal that is delivered is gated and screened at once, while the other group is still writing:
        # the replay queue does not wait for it (section 6.1). Until now it stood idle until the last group
        # finished, and the idle check below reported it.
        self.advance_kind("llm")
        self.advance_kind("param")
        if not waiting:
            if gen["llm"] and all(self.cand(c).get("gateway_failure") for c in gen["llm"]):
                self.state["gateway_failures"] = self.state.get("gateway_failures", 0) + 1
            else:
                self.state["gateway_failures"] = 0
            if self.state["gateway_failures"] >= GATEWAY_FAILURE_GENERATIONS:
                self.d.needs_human("连续 %d 代没有一个提案任务跑完：网关或 opencode 可能不可用" % self.state["gateway_failures"])
                return
            self.state["gen"]["step"] = "pipeline"

    def proposer_book(self, task, lab, cand_id, folder):
        generation = self.state["gen"]["n"]
        context = write_context(self.d, generation, lab)
        inputs = [("digest/code_map.md", "代码地图与冻结校验的硬约束（必读）"), ("digest/params.md", "参数登记表与 policy.json 的形状（必读）"),
                  (context, "本代上下文：排行榜、经验、机制地图"), ("digest/gen_%d/run_digests.md" % generation, "逐负载数字"),
                  ("digest/factory.md", "出厂参考：各档的取值与成绩，可以在它之上改"), ("digest/champion.md", "当前冠军"),
                  ("digest/baseline.md", "基线与噪声带"), ("base/dynamo_vllm_cpu_sim/sim", "冻结基线代码（只读）")]
        outputs = [(folder + "/card.json", "候选卡（JSON，字段见下）"), (folder + "/CARD.md", "给人看的说明"),
                   (folder + "/policy.json", "要下发的开关与配置键取值（必交，哪怕是只改取值的候选）"),
                   (folder + "/overlay/**", "改规则时放替换的包内文件：直接按包内路径放，例如 overlay/sim/stack/read_admission.py；"
                    "不要再套一层 dynamo_vllm_cpu_sim/，你也没有删除权限，放错了改不回来"),
                   (folder + "/tests/test_*.py", "改了代码时必须有的 unittest，其中要有文件名含 scale 的尺度不变性测试")]
        notes = ["card.json 的字段：name、tier（整数，0 表示只用核心范围）、mechanism（signal/action/timing/feedback 四个列表，标签见上下文的机制地图）、"
                 "params（对象，键是 policy.json 里的点路径；数值参数给 value/min/max，枚举和布尔参数给 value/choices）、"
                 "causal、signature（列表，每项 workload/metric/direction）、failure、protection。",
                 "tier 不是停滞阶梯的级数：只用核心范围写 0；覆盖层改了第二梯队某一项的文件时，写这一项的序号——"
                 "1 是逐层预取深度（sim/stack/layerwise.py、layer_storage.py），2 是等待队列的基础排序（sim/priority.py、"
                 "sim/stack/edf_priority.py、budget_priority.py 与配置键 request_ordering、policy）。没放开的那几项不能写。"
                 "第 25 代两个提案都改了预取深度：一个把 tier 写成 4，另一个的自测冒烟按核心范围下发，都没有跑成。",
                 "signature 每项：workload 只能是 408、540、synthetic720、synthetic770、coldchat540 或 *；metric 只能是这些名字之一，"
                 "不要带小节前缀（写 overload_s，不写 overload.overload_s；写 denied，不写 permits.denied_count）：%s；direction 只能是 down、up 或 flat。"
                 % "、".join(config.SIGNATURE_METRICS),
                 "交付前必须运行 `python tune.py gate %s`：它离线检查静态门禁，把问题列出来。改到它说「通过」再结束；门禁不过的候选直接淘汰，没有修订机会。" % cand_id,
                 "policy.json 只设登记表里的键和三个开关，取值在登记范围内。新增代码里的常数也要从 admission 配置读取，并先在 digest/params.md 登记不了的，写死前想清楚。",
                 "新增代码里不要出现 class_id、负载名、os.environ、open() 等被禁内容；确实需要的行在行尾写 `# tuning-allow: 理由`。",
                 "最多申请一次 `python tune.py smoke %s 408`，结果在 candidates/%s/smoke_agent.json。" % (cand_id, cand_id),
                 "时间预算：你有 45 分钟，只有一次机会。先用 20 分钟交出一个完整、能通过门禁的版本（card.json、policy.json 齐全；改了代码再加 overlay 与 tests），"
                 "有余力再完善。宁可简单而完整，不要复杂而残缺。",
                 "overlay 里的文件从 base/dynamo_vllm_cpu_sim/ 复制对应的原文件再改，其余内容保持不变；受保护的函数（代码地图第 4 节）一个字都不要动。",
                 "开着带宽账本的轮次，判重和许可规则只能用配置键改（代码地图第 3 节第 11、12 条）。",
                 "上下文里有「已试过的候选」一表：每个候选改了什么、相对参照对象的成绩、为什么淘汰。先读它。已经淘汰过的取值或方向不要再提，"
                 "除非你能说明这次为什么不同；在某个负载上大幅变差的方向尤其不要重复。"]
        return roles.task_book(self.ws / "tasks" / task, "提案（第 %d 代，提案组 %s，候选 %s）" % (generation, lab, cand_id),
                               "提出一个候选策略，写入 candidates/%s/。它要比参照对象更好，并且在五个负载上都通用。" % cand_id, inputs, outputs, notes)

    # ------------------------------------------------------------ pipeline

    def step_pipeline(self):
        # A proposal that was still being written when this step began is picked up here.
        if any(self.cand(cand_id)["status"] == "drafting" for cand_id in self.members("llm")):
            self.step_propose()
        again = True
        while again:
            again = False
            for cand_id in self.members():
                if self.advance(cand_id):
                    again = True
        if not self.active():
            self.state["gen"]["step"] = "close"

    def advance(self, cand_id):
        """Move one candidate forward. True when its status changed.

        A step that raises is confined to its candidate. The first time the red team rejected one,
        the step raised on every pass and the other two proposals of the generation stood still with it.
        """
        cand = self.cand(cand_id)
        status = cand["status"]
        handler = getattr(self, "at_" + status, None)
        if not handler:
            return False
        try:
            return handler(cand_id)
        except Exception as error:  # noqa: BLE001 - logged with its trace; the other candidates go on
            cand["step_errors"] = cand.get("step_errors", 0) + 1
            self.log("candidate_step_error", cand=cand_id, status=status, error=repr(error),
                     trace=traceback.format_exc()[-2000:], count=cand["step_errors"])
            if cand["step_errors"] >= 5:
                cand.update(resume_status=status, status="stuck", stuck_code=flow_digest(),
                            reason="流程在处理它（%s）时连续出错：%r" % (status, repr(error)[:300]))
                self.d.alert("候选 %s 被搁置：流程处理它时连续 5 次出错（%r）" % (cand_id, error), level="error")
                return True
            return False

    def advance_kind(self, kind):
        """Move the candidates of one kind forward while the model works on the other."""
        again = True
        while again:
            again = False
            for cand_id in self.members(kind):
                if self.advance(cand_id):
                    again = True

    def at_drafted(self, cand_id):
        cand = self.cand(cand_id)
        cand.update(status="ready", policy=gates.load_policy(self.cand_dir(cand_id)))
        return True

    def at_ready(self, cand_id):
        """The static gate, then (for code) unit tests and one smoke replay, then level 1."""
        cand = self.cand(cand_id)
        folder = self.cand_dir(cand_id)
        moved = normalize_overlay(folder)
        if moved:
            self.log("overlay_normalized", cand=cand_id, moves=moved[:30])
        result = gates.static_gate(folder, self.d.base_dir, open_tier_of(self.state), self.capabilities())
        if not result.passed:
            cand["gate"] = result.as_dict()
            write_json(folder / "gate.json", cand["gate"])
            return self.reject(cand_id, "静态门禁未通过：%s" % "；".join(result.issues[:5]))
        if not cand.get("card"):
            card, _ = gates.load_card(folder)
            cand["card"] = card
        cand["policy"] = gates.load_policy(folder)
        code = any(rel.endswith(".py") for rel in result.files)
        if not code:
            # Settings an earlier candidate already ran with: the answer is known, the replay is wasted.
            # (Generation 18 of the first real run proposed quantile=0.8 a third time.)
            twin = self.same_settings(cand_id)
            if twin:
                return self.reject(cand_id, "取值与已经跑过的候选 %s 完全相同，不再回放。那一次：%s" % (twin["id"], (twin.get("reason") or twin.get("status") or "")[:200]))
        if code and not cand.get("tests_passed"):
            with self.d._wsl_lock:
                passed, detail = wsl.candidate_tests(folder, cand.get("tier", 0))
            (folder / "unittest.txt").write_text(detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False), encoding="utf-8")
            if passed != "pass":
                return self.reject(cand_id, "单测没有通过（%s），见 candidates/%s/unittest.txt" % (passed, cand_id))
            cand["tests_passed"] = True
        gates.write_manifest(folder)
        cand["gate"] = result.as_dict()
        write_json(folder / "gate.json", cand["gate"])
        self.log("candidate_gated", cand=cand_id, allow_lines=result.allow_lines[:10])
        cand["status"] = "smoke" if code else "screen"
        if code:
            # The official smoke replays exactly what passed the gate. A smoke the proposer asked
            # for earlier may predate its last edits, so it does not count.
            for workload in SMOKE_WORKLOADS:
                cand["runs"].get(workload, {}).pop("smoke", None)
            self.enqueue(cand_id, "smoke", 1, workloads=list(SMOKE_WORKLOADS))
        else:
            self.enqueue_level1(cand_id)
        return True

    def enqueue_level1(self, cand_id):
        """Level 1: one round per workload. A parameter candidate asks for one workload at a time, so a
        proposal that becomes ready meanwhile waits for one replay, not five. Nothing new is asked while
        one of its rounds is still waiting: in the first real run the pipeline loop asked for all five
        within one pass."""
        cand = self.cand(cand_id)
        if cand["kind"] == "param":
            if any(cand["queued"].get(queued_key("screen", w)) for w in config.WORKLOADS):
                return
            missing = [w for w in config.WORKLOADS if not (cand["runs"].get(w) or {}).get("screen")]
            if missing:
                self.enqueue(cand_id, "screen", config.LEVEL1_RUNS, workloads=missing[:1])
        else:
            self.enqueue(cand_id, "screen", config.LEVEL1_RUNS)

    def same_settings(self, cand_id):
        """An earlier, finished candidate whose policy is exactly this one's, or None."""
        return param_search.settings_twin(self.state, self.cand(cand_id).get("policy"), skip=cand_id)

    def at_smoke(self, cand_id):
        cand = self.cand(cand_id)
        rows = {workload: (cand["runs"].get(workload) or {}).get("smoke") or [] for workload in SMOKE_WORKLOADS}
        if cand.get("run_failed"):
            reason, cand["run_failed"] = cand["run_failed"], ""
            return self.reject(cand_id, "冒烟回放失败：%s" % reason[:600])
        for workload, items in rows.items():
            if not items and not cand.get("queued", {}).get(queued_key("smoke", workload)):
                self.enqueue(cand_id, "smoke", 1, workloads=[workload])
        if not all(rows.values()):
            return False
        results = {workload: read_json(self.ws / "runs" / items[0]["run"] / "result.json") for workload, items in rows.items()}
        events = {workload: int((((result.get("digest") or {}).get("admission_events") or {}).get("total")) or 0)
                  for workload, result in results.items()}
        near = ["%s 上 %d 条" % (workload, total) for workload, total in events.items() if total >= EVENT_LIMIT]
        if near:
            return self.reject(cand_id, "账本事件总数接近上限（10000 条，超过后校验以 KeyError 失败）：%s。带宽账本或快照选队至少开一个，"
                                        "或者压低事件量。见 digest/code_map.md 第 3 节第 15 条。" % "、".join(near))
        first = results[config.SMOKE_WORKLOAD]
        write_json(self.cand_dir(cand_id) / "smoke.json", dict(summary=first["summary"], digest=first["digest"], admission_events=events))
        cand["status"] = "screen"
        self.enqueue(cand_id, "screen", config.LEVEL1_RUNS)
        return True

    def at_screen(self, cand_id):
        """Level 1 on one round, level 2 on two."""
        cand = self.cand(cand_id)
        if cand.get("run_failed"):
            reason, cand["run_failed"] = cand["run_failed"], ""
            return self.reject(cand_id, "筛选阶段回放失败：%s" % reason[:600])
        reference, incumbent = reference_series(self.state)
        if not cand.get("level1_done"):
            if not self.complete(cand_id, "screen", config.LEVEL1_RUNS):
                self.enqueue_level1(cand_id)
                return False
            results = evaluator.workload_result(reference, series(cand.get("runs"), "screen"))
            raw = self.state.get("noise_bands") or {}
            bands = {w: {m: value * config.LEVEL1_NOISE_MULTIPLE for m, value in row.items()} for w, row in raw.items()}
            bad = evaluator.clearly_worse(results, bands)
            cand.update(level=1, score=evaluator.total_score(results),
                        level1=dict(reference=incumbent, results=results, rejected=level1_wording(bad, raw)))
            if bad:
                return self.reject(cand_id, "第 1 级淘汰（参照 %s）：%s" % (
                    incumbent or "默认策略", "；".join(level1_wording(bad, raw))[:600]))
            cand["level1_done"] = True
            self.log("candidate_passed_level", cand=cand_id, level=1, reference=incumbent)
            self.enqueue(cand_id, "screen", config.SCREEN_RUNS)
            return True
        if not self.complete(cand_id, "screen", config.SCREEN_RUNS):
            return False
        results = evaluator.workload_result(reference, series(cand.get("runs"), "screen"))
        ok, why = evaluator.screen_pass(results)
        cand.update(score=evaluator.total_score(results), screen=why)
        if not ok:
            return self.reject(cand_id, "第 2 级淘汰（参照 %s）：%s" % (incumbent or "默认策略", why))
        cand.update(status="confirm", level=2)
        self.state["gen"]["passed2"] = True
        self.log("candidate_passed_level", cand=cand_id, level=2, reference=incumbent)
        self.enqueue(cand_id, "confirm", config.CONFIRM_RUNS)
        # The stress suite: one round everywhere first, a second round where a regression shows.
        self.enqueue(cand_id, "attack", 1, workloads=list(config.STRESS_SPECS), stress=True)
        return True

    def attack_complete(self, cand):
        """Every stress workload has one round, and two where the first round regressed."""
        have = {name: len([r for tags in (cand.get("runs") or {}).values() for r in (tags.get("attack") or []) if r.get("stress") == name])
                for name in (cand.get("attack_specs") or [])}
        if not have or min(have.values()) < 1:
            return False, have
        stress = stress_results(self.state, cand)
        flagged = [name for name, row in stress.items() if row["regresses"] and have.get(name, 0) < config.ATTACK_RUNS]
        return not flagged, have

    def at_confirm(self, cand_id):
        """Level 3: five rounds against the incumbent, the baseline and the best factory arm, plus the stress suite."""
        cand = self.cand(cand_id)
        if cand.get("run_failed"):
            reason, cand["run_failed"] = cand["run_failed"], ""
            return self.reject(cand_id, "确认阶段回放失败：%s" % reason[:600])
        attack = list(cand.get("attack_specs") or [])
        if attack:
            done, have = self.attack_complete(cand)
            if not done:
                # A second round where the first one regressed; nothing more happens until it arrives.
                if min(have.values()) >= 1:
                    flagged = [name for name, row in stress_results(self.state, cand).items() if row["regresses"]]
                    self.enqueue(cand_id, "attack", config.ATTACK_RUNS, workloads=flagged, stress=True)
                return False
        # Round for round with the candidate: the decision waits for the reference's rounds, and asks for
        # what is missing now (``tick_reference`` trickles them in while nobody waits).
        if self.reference_short():
            self.fill_reference()
            return False
        if not self.confirm_rounds_complete(cand):
            return False
        target = cand.get("confirm_target", config.CONFIRM_RUNS)
        base = baseline_series(self.state)
        reference, incumbent = reference_series(self.state)
        mine = series(cand.get("runs"), "confirm")
        vs_light = evaluator.workload_result(base, mine)
        vs_ref = evaluator.workload_result(reference, mine)
        best = best_factory(self.state)
        vs_factory = evaluator.workload_result(factory_series(self.state, best["arm"]), mine) if best else vs_light
        cand.update(results=vs_light, results_ref=vs_ref, results_factory=vs_factory, incumbent=incumbent,
                    score=evaluator.total_score(vs_light))
        ok_light, why_light = evaluator.both_better(vs_light)
        decision = evaluator.decide_promotion(vs_ref)
        cand["decision"] = decision
        weaker = evaluator.regressing(vs_factory)
        if not (ok_light and decision["promote"]) or weaker:
            # More rounds (section 4: "差距小于噪声时自动加轮，最多 15 轮") only for a candidate that
            # already looks better and merely lacks confidence. One that looks worse, or that regresses
            # somewhere, is not helped by more rounds.
            promising = (not weaker and (decision["score"] or 0) > 0 and (evaluator.total_score(vs_light) or 0) > 0
                         and not decision["regressions"] and not evaluator.regressing(vs_light))
            # The workloads that are still uncertain are those that would get runs under the next target;
            # asked at the current target every workload is complete and none is ever listed. The previous
            # run passed the current target, so its "up to 15 rounds" never once came into play.
            following = min(config.MAX_CONFIRM_RUNS, target + 5)
            uncertain = evaluator.needs_more_runs(vs_ref, reference, cand["runs"], following)
            if promising and target < config.MAX_CONFIRM_RUNS and uncertain:
                cand["confirm_target"] = following
                cand["confirm_more"] = sorted(set(cand.get("confirm_more") or []) | set(uncertain))
                self.enqueue(cand_id, "confirm", cand["confirm_target"], workloads=uncertain)
                return True
            reasons = []
            if not ok_light:
                reasons.append("相对默认策略：" + why_light)
            reasons.extend("相对参照对象 %s：%s" % (incumbent or "默认策略", text) for text in decision["reasons"])
            if weaker:
                reasons.append("相对出厂参考 %s 有超出噪声的回退：%s" % (best["cand"]["card"]["name"], "、".join(weaker)))
            return self.reject(cand_id, "第 3 级淘汰：" + "；".join(reasons))
        stress = stress_results(self.state, cand)
        cand["stress"] = stress
        bad = sorted(name for name, row in stress.items() if row["regresses"])
        if bad:
            return self.reject(cand_id, "压力负载上回退：%s" % "、".join(bad))
        cand.update(status="review", level=3)
        self.log("candidate_passed_level", cand=cand_id, level=3, reference=incumbent)
        return True

    def at_review(self, cand_id):
        """Before a champion is replaced: the red team looks once, then its attack workload runs."""
        cand = self.cand(cand_id)
        folder = "candidates/%s" % cand_id
        if not cand.get("review_done"):
            task = "redteam_%s" % cand_id
            status = self.ensure(task, "redteam", ["reviews/%s/**" % cand_id], self.read_shell,
                                 lambda: roles.task_book(
                                     self.ws / "tasks" / task, "冠军前审查（候选 %s）" % cand_id,
                                     "这个候选通过了三级评价，即将取代现任冠军。先看配置和代码，再看说法。找出它不通用的地方和作弊路径，给出判定和一个攻击负载。",
                                     [(folder + "/policy.json", "取值（先看这个）"), (folder + "/overlay", "代码（有就先看这个）"),
                                      ("base/dynamo_vllm_cpu_sim/sim", "冻结基线代码"), (folder + "/tests", "单测（如果有）"),
                                      (folder + "/card.json", "候选卡（看完代码再看）"), (folder + "/CARD.md", "说明"),
                                      ("digest/code_map.md", "硬约束"), ("runs", "它每一轮回放的结果：runs/<编号>/result.json")],
                                     [("reviews/%s/review.json" % cand_id, "JSON：cheat_paths、case_specific、risks、zero_findings、verdict（pass/fix/reject）、required_fixes、"
                                       "attack（name 取压力负载名：%s）、why" % "、".join(config.STRESS_SPECS))],
                                     ["判定 fix 时，required_fixes 必须具体到文件和位置。这一轮没有修订环节，fix 等于淘汰，你的修改点会交给下一代。"]),
                                 max_attempts=2)
            if status == "wait":
                return False
            cand["review_done"] = True
            verdict = self.read_review(cand_id) if status == "ok" else None
            if verdict is None:
                # A reviewer that could not run must not hold a valid candidate for ever: say so and go on.
                cand["review"] = dict(verdict="unavailable", why=self.state["tasks"].get(task, {}).get("error", "没有给出判定"))
                self.d.alert("红队审查没有给出判定，候选 %s 按已跑的压力套继续：%s" % (cand_id, cand["review"]["why"])[:200], level="warn")
                return True
            cand["review"] = verdict
            if verdict["verdict"] == "reject":
                findings = verdict.get("case_specific") or verdict.get("cheat_paths") or verdict.get("risks") or ["见 review.json"]
                self.note_review(cand_id, "否决", findings)
                return self.reject(cand_id, "红队否决：%s" % "；".join(finding_text(item)[:240] for item in findings[:4])[:900])
            if verdict["verdict"] == "fix":
                fixes = verdict.get("required_fixes") or ["按 review.json 修改"]
                self.note_review(cand_id, "要求修改", fixes)
                return self.reject(cand_id, "红队要求修改，本轮不修订：%s" % "；".join(finding_text(item)[:240] for item in fixes[:4])[:900])
            attack = verdict.get("attack")
            if attack:
                self.enqueue(cand_id, "attack", config.ATTACK_RUNS, workloads=[attack["name"]], stress=True)
            return True
        if cand.get("run_failed"):
            reason, cand["run_failed"] = cand["run_failed"], ""
            return self.reject(cand_id, "攻击负载回放失败：%s" % reason[:600])
        if not self.confirm_rounds_complete(cand):
            return False
        done, _have = self.attack_complete(cand)
        attack = (cand.get("review") or {}).get("attack")
        if not done or (attack and not self.complete(cand_id, "attack", config.ATTACK_RUNS, stress=True, workloads=[attack["name"]])):
            return False
        stress = stress_results(self.state, cand)
        cand["stress"] = stress
        bad = sorted(name for name, row in stress.items() if row["regresses"])
        if bad:
            return self.reject(cand_id, "压力负载上回退：%s" % "、".join(bad))
        pairs = {}
        for w in config.WORKLOADS:
            mine = [r["run"] for r in cand["runs"][w]["confirm"]]
            base = self.state["baseline"][w]["light"]
            pairs[w] = dict(cand=_mean_digest(digests_of(self.d, mine)), ref=_mean_digest(digests_of(self.d, base["runs"])),
                            cand_summary=_mean_summary(self.d, mine), ref_summary=_mean_summary(self.d, base["runs"]))
        kept, missed = gates.signature_check(cand["card"], pairs)
        cand["signature"] = dict(kept=kept, missed=missed)
        if missed:
            return self.reject(cand_id, "未解释收益：承诺的数据特征没有出现（%s）" % "；".join(missed)[:400])
        ok, report = leave_one_out(self.state, cand_id)
        cand["leave_one_out"] = dict(ok=ok, report=report)
        if not ok:
            return self.reject(cand_id, "留一法未通过：去掉某个负载后掉出前三")
        # The champion may have changed while this candidate was being reviewed (two candidates of one
        # generation can both get here). It has to beat the one in place now, on the runs it already has.
        reference, incumbent = reference_series(self.state)
        if incumbent != cand.get("incumbent"):
            vs_ref = evaluator.workload_result(reference, series(cand.get("runs"), "confirm"))
            decision = evaluator.decide_promotion(vs_ref)
            cand.update(decision=decision, incumbent=incumbent, results_ref=vs_ref)
            if not decision["promote"]:
                return self.reject(cand_id, "冠军已更替为 %s，相对它未通过：%s" % (incumbent, "；".join(decision["reasons"])))
        self.promote(cand_id)
        return True

    def note_review(self, cand_id, verdict, items):
        """What the red team asked for goes to the next proposers."""
        for item in (items or [])[:6]:
            self.state["meta"].setdefault("review_notes", []).append("%s（%s）：%s" % (cand_id, verdict, finding_text(item)[:300]))
        self.state["meta"]["review_notes"] = (self.state["meta"].get("review_notes") or [])[-40:]

    def read_review(self, cand_id):
        path = self.ws / "reviews" / cand_id / "review.json"
        if not path.exists():
            return None
        try:
            review = roles.parse_json(path.read_text(encoding="utf-8"))
        except ValueError:
            return None
        if not isinstance(review, dict) or review.get("verdict") not in ("pass", "fix", "reject"):
            return None
        attack = review.get("attack")
        review["attack"] = attack if isinstance(attack, dict) and attack.get("name") in config.STRESS_SPECS else None
        review["zero_findings"] = bool(review.get("zero_findings"))
        return review

    def promote(self, cand_id):
        cand = self.cand(cand_id)
        for record in self.state["candidates"].values():
            if record.get("status") == "champion":
                record["status"] = "retired"
        cand["status"] = "champion"
        self.state["champion"] = cand_id
        self.state["champion_history"].append(dict(id=cand_id, gen=cand["gen"], score=cand.get("score"), at=time.time()))
        self.state["gen"]["promoted"] = cand_id
        self.state["stagnation"] = 0
        self.state["stall"] = 0
        self.log("promoted", cand=cand_id, score=cand.get("score"))
        write_champion_digest(self.d)
        from .gitops import record_champion
        try:
            record_champion(self.d, cand_id)
        except Exception as error:  # noqa: BLE001
            self.d.alert("冠军 %s 已产生，但登记到仓库失败，收尾时重试：%r" % (cand_id, error), level="warn")

    # ------------------------------------------------------------ end of a generation

    def step_close(self):
        from .report import Dashboard, scored
        gen = self.state["gen"]
        generation = gen["n"]
        write_generation_report(self.d)
        # The stall counts generations in which no candidate got past level 2.
        if not gen.get("passed2"):
            self.state["stall"] = self.state.get("stall", 0) + 1
        else:
            self.state["stall"] = 0
        self.update_map()
        self.update_ladder()
        best = max([row["score"] for row in scored(self.state, with_factory=False) if row["score"] is not None] or [0])
        self.state.setdefault("history", []).append(dict(gen=generation, at=time.time(), runs=self.state["runs_total"],
                                                         promoted=gen.get("promoted"), best_score=best,
                                                         stall=self.state["stall"]))
        folder = self.ws / "generations" / ("gen_%d" % generation)
        try:
            Dashboard(self.d).render()
            folder.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.ws / "dashboard" / "index.html", folder / "dashboard.html")
            from .gitops import record_generation
            record_generation(self.d, generation)
        except Exception as error:  # noqa: BLE001
            self.d.alert("第 %d 代小结没有提交到分支，下次一并推送：%r" % (generation, error), level="warn")
        self.cleanup()
        # Five generations in a row without a candidate past level 2: the meta-strategist reviews once,
        # before the next generation opens (section 6.1).
        stalled = self.state["stall"] >= config.STALL_GENERATIONS
        self.state["gen"] = dict(n=generation, step="meta" if stalled else "open", opened=False)
        if stalled:
            self.d.alert("连续 %d 代没有候选通过第 2 级，元策略师复盘一次" % self.state["stall"], level="warn")
            self.d.log("stall_reached", stall=self.state["stall"], generation=generation)

    def read_amendment(self, generation):
        """The stall review's JSON for ``generation``: (value, ''), or (None, why) when it cannot be read."""
        try:
            return roles.parse_json((self.ws / "meta" / "amendments" / ("stall_%d.json" % generation)).read_text(encoding="utf-8")), ""
        except (OSError, ValueError) as error:
            return None, str(error)

    def step_meta(self):
        """The stall review: the meta-strategist updates the lessons once, then the search goes on.

        A review whose file cannot be read is asked for again, once, with the parser's complaint: the
        role has no shell and cannot check its own JSON. If that fails too, the stall counter stays at
        the trigger level, so the review is attempted again after the next generation. (The first real
        review, 2026-11-30, was lost to one trailing comma and the counter was reset anyway.)
        """
        gen = self.state["gen"]
        generation = gen["n"]
        report = "generations/gen_%d/report.md" % generation
        output = "meta/amendments/stall_%d.json" % generation
        task = "meta_stall_%d" % generation
        status = self.ensure(task, "meta", ["meta/amendments/**"], self.read_shell,
                             lambda: self.meta_book(task, generation, report, output, []), max_attempts=2,
                             session=self.state["meta"].get("session"))
        if status == "wait":
            return
        amendment, error = self.read_amendment(generation)
        if amendment is None and status == "ok":
            fix = task + "_fix"
            status = self.ensure(fix, "meta", ["meta/amendments/**"], self.read_shell,
                                 lambda: self.meta_book(fix, generation, report, output, [
                                     "上一次写进这个文件的内容读不出来：%s。重写整个文件。" % error[:300],
                                     "文件必须是严格的 JSON：不要尾逗号，不要注释，不要单引号，字符串里不要换行符以外的控制字符。"]),
                                 max_attempts=1, session=self.state["tasks"].get(task, {}).get("session_id"))
            if status == "wait":
                return
            amendment, error = self.read_amendment(generation)
        if not isinstance(amendment, dict):
            self.d.alert("停滞复盘没有给出可读取的结果，停滞计数保持不变，下一代收尾时再复盘一次：%s" % error[:200], level="warn")
            self.d.log("stall_review_failed", generation=generation, status=status, error=error[:300])
            self.state["stall"] = config.STALL_GENERATIONS
            self.state["gen"] = dict(n=generation, step="open", opened=False)
            return
        applied = apply_amendment_values(self.state, amendment, generation,
                                         session=(self.state["tasks"].get(task) or {}).get("session_id"))
        self.state["stall"] = 0
        self.state["gen"] = dict(n=generation, step="open", opened=False)
        self.d.log("stall_review_done", generation=generation, status=status, **applied)

    def meta_book(self, task, generation, report, output, extra_notes):
        notes = ["不能改评价规则、范围清单、基线定义。", "每条经验都要引用证据。", "重点提示要具体到参数和方向。",
                 "输出文件必须是严格的 JSON（不要尾逗号、注释、单引号）；你没有 shell，写之前在脑子里逐项核对括号和引号。"]
        return roles.task_book(
            self.ws / "tasks" / task, "停滞复盘（第 %d 代之后）" % generation,
            "连续 %d 代没有候选通过第 2 级评价。更新经验教训、假设库和下一代的重点提示，让搜索本身变得更好。" % self.state["stall"],
            [(report, "最近一代的报告"), ("digest/gen_%d/context_A.md" % generation, "本代开始时的上下文、已试过的候选与机制地图"),
             ("digest/factory.md", "出厂参考"), ("digest/params.md", "参数登记表"),
             ("digest/code_map.md", "代码地图：策略的位置与硬约束"),
             ("generations", "之前各代的报告：generations/gen_<n>/report.md")],
            [(output, "JSON：lessons_md、hypotheses（列表：family/status/priority/note）、proposer_hints、why_stalled（一两句）")],
            notes + list(extra_notes))

    def write_meta_files(self):
        write_meta_files(self.ws, self.state)

    def write_meta_files(self):
        meta = self.state["meta"]
        (self.ws / "meta" / "lessons.md").write_text(meta.get("lessons_md") or "（还没有）", encoding="utf-8")
        write_json(self.ws / "meta" / "hypotheses.json", meta.get("hypotheses") or [])

    def update_map(self):
        for cand_id in self.members():
            mechanism = (self.cand(cand_id).get("card") or {}).get("mechanism") or {}
            for signal in mechanism.get("signal") or []:
                for action in mechanism.get("action") or []:
                    for timing in mechanism.get("timing") or []:
                        for feedback in mechanism.get("feedback") or []:
                            cell = "%s/%s/%s/%s" % (signal, action, timing, feedback)
                            if cell in config.MECHANISM_CELLS:
                                self.state["map"].setdefault(cell, [])
                                if cand_id not in self.state["map"][cell]:
                                    self.state["map"][cell].append(cand_id)

    def update_ladder(self):
        if not self.state["gen"].get("promoted"):
            self.state["stagnation"] += 1
        if self.state["stagnation"] >= config.STAGNATION_GENERATIONS and self.state["ladder"] < len(config.LADDER) - 1:
            self.state["ladder"] += 1
            self.state["stagnation"] = 0
            self.d.alert("连续 %d 代冠军未更替，停滞阶梯升到第 %d 级：%s" % (
                config.STAGNATION_GENERATIONS, self.state["ladder"], config.LADDER[self.state["ladder"]]), level="warn")
            self.d.log("ladder_up", ladder=self.state["ladder"])
        open_cells = sum(1 for cell in config.MECHANISM_CELLS if not self.state["map"].get(cell))
        if open_cells == 0:
            self.state["exhausted_streak"] = self.state.get("exhausted_streak", 0) + 1
        else:
            self.state["exhausted_streak"] = 0
        if self.state["exhausted_streak"] >= 3 and not (self.ws / "meta" / "exhaustion.md").exists():
            (self.ws / "meta" / "exhaustion.md").write_text(
                "# 枯竭档案\n\n机制地图上没有未试的格子。这只是信息，系统不会因此停止。\n\n"
                + "\n".join("| %s | %s |" % (cell, "、".join(ids)) for cell, ids in sorted(self.state["map"].items())) + "\n",
                encoding="utf-8")
            self.d.log("exhaustion_dossier")

    def cleanup(self):
        """Keep the WSL run directories of the champion and the five best candidates; delete the rest."""
        keep = set()
        ranked = sorted(self.state["candidates"].items(), key=lambda kv: -(kv[1].get("score") if kv[1].get("score") is not None else -9))
        for cand_id, record in ranked[:5] + ([(self.state["champion"], self.cand(self.state["champion"]))] if self.state.get("champion") else []):
            for tags in (record.get("runs") or {}).values():
                for rows in tags.values():
                    keep.update(row["run"] for row in rows)
        for workload in (self.state.get("factory") or {}).values():
            for data in workload.values():
                keep.update(data.get("runs") or [])
        with self.d._wsl_lock:
            self.state["env"]["disk"] = wsl.cleanup_runs(keep)


def _mean_summary(daemon, run_ids):
    rows = [read_json(daemon.ws / "runs" / run_id / "result.json")["summary"] for run_id in run_ids]
    return {key: statistics.mean(row[key] for row in rows) for key in ("mean_ttft_s", "makespan_s")}



def apply_amendment_values(state, amendment, generation=None, session=None):
    """Put a stall review (lessons, hypotheses, hints) into the state. Returns what changed."""
    meta = state["meta"]
    if session:
        meta["session"] = session
    before = {key: json.loads(json.dumps(meta.get(key))) for key in ("lessons_md", "hypotheses", "proposer_hints")}
    changed = []
    if isinstance(amendment.get("lessons_md"), str) and amendment["lessons_md"].strip():
        meta["lessons_md"] = amendment["lessons_md"][:20000]
        changed.append("lessons_md")
    if isinstance(amendment.get("hypotheses"), list):
        meta["hypotheses"] = [h for h in amendment["hypotheses"] if isinstance(h, dict) and "family" in h][:80]
        changed.append("hypotheses")
    if isinstance(amendment.get("proposer_hints"), str):
        meta["proposer_hints"] = amendment["proposer_hints"][:4000]
        changed.append("proposer_hints")
    meta.setdefault("amendments", []).append(dict(gen=generation, at=time.time(), before=before, stall=True))
    return dict(changed=changed, hypotheses=len(meta["hypotheses"]))


def write_meta_files(ws, state):
    """meta/lessons.md and meta/hypotheses.json, from the state."""
    meta = state["meta"]
    (Path(ws) / "meta").mkdir(parents=True, exist_ok=True)
    (Path(ws) / "meta" / "lessons.md").write_text(meta.get("lessons_md") or "（还没有）", encoding="utf-8")
    write_json(Path(ws) / "meta" / "hypotheses.json", meta.get("hypotheses") or [])

class Finalizer:
    """After the user asks to stop: a fresh interleaved confirmation, the merge, the report, exit."""

    def __init__(self, daemon):
        self.d = daemon
        self.state = daemon.state

    def step(self):
        # ``final`` starts as an empty dict in the initial state; setdefault then found a dict without "step"
        # and raised KeyError on every pass, so the daemon stood in "stopping" for good.
        final = self.state.get("final")
        if not isinstance(final, dict) or not final.get("step"):
            final = self.state["final"] = dict(final or {}, step="confirm", queued=bool((final or {}).get("queued")))
        champion = self.state.get("champion")
        if final["step"] == "confirm":
            if champion and not final["queued"]:
                folder = self.d.ws / "candidates" / champion
                cand = self.state["candidates"][champion]
                for index in range(config.FINAL_RUNS):
                    for workload in config.WORKLOADS:
                        self.d.new_run(workload, "light", "final", exclusive=True)
                        self.d.new_run(workload, "candidate", "final", cand=champion, overlay=folder / "overlay",
                                       policy=read_json(folder / "policy.json"), max_tier=cand.get("tier", 0),
                                       exclusive=True)
                final["queued"] = True
            if self.d.busy():
                return
            final["step"] = "merge"
        if final["step"] == "merge" and champion:
            from .gitops import merge_champion
            try:
                merge_champion(self.d, champion)
            except Exception as error:  # noqa: BLE001
                self.d.alert("合入仓库失败：%r" % error, level="error")
            final["step"] = "report"
        final["step"] = "report"
        (self.d.ws / "FINAL_REPORT.md").write_text(self.report(), encoding="utf-8")
        self.d.log("final_report_written")
        self.state["phase"] = "stopped"

    def report(self):
        lines = ["# 收尾报告", "", "时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"), "",
                 "冠军：%s" % (self.state.get("champion") or "无（没有候选通过全部门禁）"), ""]
        champion = self.state.get("champion")
        if champion:
            cand = self.state["candidates"][champion]
            lines += ["机制：%s" % (cand.get("card") or {}).get("name", ""), "", "因果链：%s" % (cand.get("card") or {}).get("causal", ""), "",
                      "policy.json：", "", "```json", json.dumps(cand.get("policy") or {}, ensure_ascii=False, indent=2), "```", ""]
            lines += ["第二梯队用到的部分：%s" % ("、".join(self.tier_name(t) for t in sorted(config.TIER2_RUNG) if t <= int(cand.get("tier", 0))) or "无"), ""]
            rows = [[config.WORKLOADS[w]["title"]] + [
                "%.3f（%s）" % (statistics.mean(x[key] for x in cand["runs"][w]["final"]),
                                "%.1f%%" % (100 * evaluator.improvement(evaluator.stats([r[key] for r in self.d.state["baseline"][w]["light"][key_col]]),
                                                                                    evaluator.stats([x[key] for x in cand["runs"][w]["final"]]))))
                for key, key_col in (("ttft", "ttft"), ("makespan", "makespan"))] if w in cand.get("runs", {}) and cand["runs"][w].get("final")
                else [config.WORKLOADS[w]["title"], "无数据", "无数据"] for w in config.WORKLOADS]
            lines += ["| 负载 | 最终 平均TTFT s（相对默认） | 最终 完成时间 s（相对默认） |", "|---|---|---|"]
            lines += ["| %s | %s | %s |" % tuple(row) for row in rows]
            lines += ["", "压力负载结果与留一法记录在工作区 state.json 的该候选条目里。", ""]
        lines += ["共 %d 轮运行（成功 %d，失败 %d）。历史冠军：%s。" % (
            self.state["runs_total"], self.state["runs_ok"], self.state["runs_failed"],
            " → ".join("%s（第 %d 代）" % (h["id"], h["gen"]) for h in self.state.get("champion_history") or []) or "无"), ""]
        return "\n".join(lines)

    @staticmethod
    def tier_name(tier):
        from . import scope
        return scope.TIER2[tier]["name"]
