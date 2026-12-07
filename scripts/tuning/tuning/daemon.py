"""The orchestrator core: durable state, the run queue, stage 0 and control.

One object, ``Daemon``, owns the state document and advances it in small steps.
Every step is idempotent: after a crash the next call looks at the state and the
files on disk and continues where things stopped. The daemon never stops on its
own. It stops when the user asks (a STOP file), and it suspends itself only for
safety reasons that need a human.
"""
import hashlib
import os
import re
import subprocess
import threading
import time
import traceback
from pathlib import Path

from . import config, evaluator, gates, llm, roles, wsl
from .store import Store, read_json, write_json

FROZEN_FILES = ("evaluator.py", "config.py", "scope.py", "gates.py")
POLL_S = 5
PORT_FILES = ["scripts/benchmark_runtime.py", "scripts/run_tfs_stack.py",
              "scripts/validate_prefill_integration.py", "sim/stack/admission_service.py"]
STRESS_ROOT = wsl.WSL_ROOT + "/stress"
INFRA_TAGS = ("baseline", "control", "probe", "factory", "stress_baseline", "final")
WSL_REASONS = ("host_out_of_memory", "wsl_unavailable", "not_launched", "timed out", "wsl_low")
CANDIDATE_TAGS = ("smoke", "screen", "confirm", "attack", "final")
RESTART_EXIT = 3   # a planned restart: the supervisor starts the daemon again a minute later
# The Dynamo build with the heavy-read spread (--heavy-spread); the plain build is run_tuning.py's default.
HEAVY_SPREAD_SERVER = "~/.cache/dynamo-server-sim/build-heavy-spread/python"
STRATEGY_PATCHES = ("bandwidth_central", "bandwidth_scheduler", "snapshot_central", "snapshot_scheduler")


def queued_key(tag, workload):
    """Key of a candidate's outstanding-replay counter. The state is JSON: a tuple key
    here crashed the daemon the first time a candidate's replay was collected."""
    return "%s|%s" % (tag, workload)


def failure_reason(result):
    """Why a replay failed, down to the exception that stopped it.

    The runner reports ``replay exited with 1``; the last line of its log tail names the error
    (a candidate's first real failure read ``KeyError`` in the checker's load-observation join).
    The next generation reads these reasons, so they have to say what broke.
    """
    error = str(result.get("error", "")).strip()
    lines = [line.strip() for line in str(result.get("log_tail", "")).splitlines() if line.strip()]
    tail = next((line for line in reversed(lines) if line not in error), "")
    # The frame under the exception: "KeyError: ..." alone does not say which check refused the replay.
    frame = next((match.groupdict() for line in reversed(lines) for match in [FRAME.search(line)] if match), None)
    where = "%s:%s %s: " % (frame["path"].rsplit("/", 1)[-1], frame["line"], frame["func"]) if frame else ""
    return ("%s | %s%s" % (error, where, tail[-200:])) if tail else error


FRAME = re.compile(r'File "(?P<path>[^"]+)", line (?P<line>\d+), in (?P<func>\w+)')


STRESS_BASELINE_RUNS = 3
TFS_REFERENCE_FAILURES = 2   # plain TFS fails on workloads with more ledger events than the ingress keeps


def now():
    return time.time()


def iso(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "-"


def model_family(models):
    """The family of the models a task really ran on: 'glm', or the other family's name.

    ``models`` is what ``llm.session_models`` read from opencode: {"<provider>/<id>#<variant>": messages}.
    The provider is the user's gateway and is called "kimi" for every model it carries, GLM included, so
    only the model id decides. Without a record the task is marked unverified and counted as GLM.
    """
    names = [key.split("#")[0].rsplit("/", 1)[-1].lower() for key in (models or {})]
    if not names or all("glm" in name for name in names):
        return "glm"
    other = next(name for name in names if "glm" not in name)
    return other.split("-")[0].split(".")[0] or "other"


def frozen_hashes_of(package_dir):
    return {name: hashlib.sha256((Path(package_dir) / name).read_bytes()).hexdigest() for name in FROZEN_FILES}


def frozen_hashes():
    return frozen_hashes_of(Path(__file__).parent)


def initial_state(base_commit):
    return dict(
        version=2, created=now(), base_commit=base_commit, frozen=frozen_hashes(),
        phase="stage0", resume_phase="stage0", needs_human="",
        parallel=1, stage0=dict(step="baseline", queued=False), capabilities=sorted(("bandwidth", "snapshot")),
        queue=[], active={}, run_seq=0, runs_total=0, runs_ok=0, runs_failed=0, light_failed_streak=0,
        since_control=0, drift_strikes=0, baseline={}, tfs_unavailable={}, factory={}, factory_missing=[],
        stress_baseline={}, stress={}, noise_bands={}, candidates={}, champion=None, champion_history=[],
        gen=dict(n=0, step="open"), map={}, ladder=0, stagnation=0, stall=0, gateway_failures=0, tasks={},
        meta=dict(lessons_md="", hypotheses=[], proposer_hints="", review_notes=[], session=None, amendments=[]),
        tokens={}, env={}, alerts=[], final={}, dashboard={}, runs_by_kind=dict(llm=0, param=0))


def open_tier(state):
    """Highest tier-2 scope tier currently open, from the ladder rung (section 2)."""
    rung = int(state.get("ladder") or 0)
    return max([tier for tier, at in config.TIER2_RUNG.items() if rung >= at] or [0])


def launch_of(policy):
    """The --heavy-spread value a policy asks for: "off", "5", "10", "100" or None when it says nothing."""
    launch = (policy or {}).get("launch")
    value = launch.get("heavy_spread") if isinstance(launch, dict) else None
    return value if value in ("5", "10", "100") else None


class Daemon:
    def __init__(self, root):
        self.ws = Path(root).resolve()
        self.store = Store(self.ws)
        self.state = self.store.load()
        for name in ("candidates", "runs", "digest", "meta", "tasks", "control", "dashboard", "reviews",
                     "judgements", "audits", "crossval", "generations"):
            (self.ws / name).mkdir(parents=True, exist_ok=True)
        self.threads = {}
        self._errors = 0
        self._same = ("", 0)   # the last error and how many passes in a row it repeated
        self._health = (0.0, None)
        self._keep = None
        self._probe_at = 0.0
        self._wsl_lock = threading.Lock()
        self.base_dir = self.ws / "base"

    # ------------------------------------------------------------ bookkeeping

    def save(self):
        self.state["last_beat"] = now()
        self.store.save(self.state)

    def log(self, event, **fields):
        self.store.append(dict(fields, kind=event))

    def health(self):
        if self._health[1] is None or now() - self._health[0] > 30:
            self._health = (now(), wsl.health())
            self.state["env"]["health"] = dict(ok=self._health[1]["ok"], reason=self._health[1]["reason"], at=iso(now()))
        return self._health[1]

    def control(self):
        control = self.ws / "control"
        if (control / "STOP").exists():
            return "stop"
        if (control / "RESUME").exists():
            return "resume"
        if (control / "PAUSE").exists():
            return "pause"
        return "go"

    def alert(self, text, level="info"):
        self.state["alerts"] = (self.state.get("alerts") or [])[-19:] + [dict(at=iso(now()), text=text, level=level)]

    def needs_human(self, reason):
        """Suspend for something only a person can settle. ``control resume`` (the 继续 script) returns
        to the phase that was interrupted."""
        self.state.update(phase="needs_human", needs_human=reason, needs_human_phase=self.state.get("phase"),
                          needs_human_at=iso(now()))
        self.log("needs_human", reason=reason)
        (self.ws / "NEEDS_HUMAN.md").write_text(
            "# 需要人工处理\n\n时间：%s\n\n原因：%s\n\n处理后：双击「继续」，或运行 `python tune.py control resume`。"
            "它会让守护进程回到中断前的阶段。要停下来的话双击「停止并收尾」。\n" % (iso(now()), reason), encoding="utf-8")

    def take_resume(self):
        """Leave ``needs_human``, or a pause, when ``control/RESUME`` stands there. True when it did.

        This is the only way out of needs_human. It used not to exist: the daemon only answered "go" in
        the paused state, ignored the file its notice told the user to delete, and stood still until it
        was killed (the third defect of the previous run).
        """
        path = self.ws / "control" / "RESUME"
        if not path.exists():
            return False
        path.unlink(missing_ok=True)
        phase = self.state["phase"]
        if phase == "needs_human":
            back = self.state.get("needs_human_phase")
            if back not in ("stage0", "run", "paused", "stopping"):
                back = "run"
            self.alert("已从「需要人工处理」恢复：%s" % self.state.get("needs_human", ""))
            if back != "paused":
                self.state["resume_phase"] = back
            self.state.update(phase=back, needs_human="", gateway_failures=0)
            self.state.pop("needs_human_phase", None)
            (self.ws / "NEEDS_HUMAN.md").unlink(missing_ok=True)
            self.log("resumed_from_needs_human", phase=back)
            return True
        if phase == "paused":
            self.state["phase"] = self.state.get("resume_phase") or "run"
            self.log("resumed", phase=self.state["phase"])
            return True
        return False

    def verify_frozen(self):
        """Section 11. Refuse to evaluate anything if a frozen file changed since start-up."""
        current = frozen_hashes()
        pinned = self.state.get("frozen") or {}
        if pinned and pinned != current:
            changed = sorted(k for k in current if pinned.get(k) != current[k])
            raise SystemExit("frozen files changed: %s (planned upgrade: python tune.py control unfreeze)" % changed)

    def note_error(self, error):
        """Count a failed pass. True when the daemon should stop and ask for a person.

        Forty failed passes of any kind used to be the only threshold; with a backoff that grows to
        five minutes that is two hours of standing still. The same error ten passes in a row (about
        nine minutes) is not going to clear by itself, so that asks at once.
        """
        self._errors += 1
        text = repr(error)
        self._same = (text, self._same[1] + 1) if text == self._same[0] else (text, 1)
        return self._errors >= 40 or self._same[1] >= 10

    def register_frozen_at_start(self):
        """Honour control/UNFREEZE before the check: the request is the operator's explicit consent."""
        path = self.ws / "control" / "UNFREEZE"
        if not path.exists():
            return False
        path.unlink(missing_ok=True)
        before = self.state.get("frozen")
        self.state["frozen"] = frozen_hashes()
        self.log("unfreeze", at_start=True, before=before, after=self.state["frozen"])
        return True

    def planned_exit(self):
        """Why the daemon should stop now, so that the supervisor starts it again a minute later.

        Returns 'unfreeze', 'restart' or None. Both requests are files in control/ and wait for a moment
        when no model task is running: killing a task loses its work (a proposal runs for half an hour
        or more). The loop asks here before it enters any step that could start one.

        ``unfreeze`` registers the frozen files as they are on disk. The daemon does it itself rather
        than a command writing the state file, because this process overwrites that file every few
        seconds with what it holds in memory.
        """
        if any(thread.is_alive() for thread in self.threads.values()):
            return None
        control = self.ws / "control"
        if (control / "UNFREEZE").exists():
            (control / "UNFREEZE").unlink(missing_ok=True)
            before = self.state.get("frozen")
            self.state["frozen"] = frozen_hashes()
            self.log("unfreeze", before=before, after=self.state["frozen"])
            return "unfreeze"
        if (control / "RESTART").exists():
            (control / "RESTART").unlink(missing_ok=True)
            return "restart"
        return None

    # ------------------------------------------------------------ the loop

    def resume_stuck(self):
        """After a start with new code, a candidate the flow set aside gets another try.

        "stuck" means the flow itself raised on a candidate five passes in a row: a defect in the flow,
        not in the candidate. A deploy restarts the daemon, so a start whose code differs from the code
        that set the candidate aside (``stuck_code``) puts it back where it was. If the defect is still
        there it is set aside again five passes later; a relaunch after a crash changes nothing. Without
        this the first candidate to pass level 2 against the pinned reference stayed set aside for good
        (c0132, 2026-12-01 22:35, with its five rounds and the stress suite done).
        """
        from .search import flow_digest
        code = flow_digest()
        back = []
        for cand in (self.state.get("candidates") or {}).values():
            if cand.get("status") == "stuck" and cand.get("resume_status") and cand.get("stuck_code") != code:
                cand.update(status=cand["resume_status"], reason="")
                cand.pop("step_errors", None)
                cand.pop("stuck_code", None)
                back.append(cand["id"])
        if back:
            self.alert("新代码启动：把被流程搁置的候选放回原处，再走一次（%s）" % "、".join(back), level="warn")
            self.log("stuck_resumed", cands=back)

    def loop(self):
        self.register_frozen_at_start()
        self.verify_frozen()
        self.log("daemon_start", pid=os.getpid())
        (self.ws / "daemon.pid").write_text(str(os.getpid()))
        self.resume_stuck()
        while True:
            try:
                command = self.control()
                phase = self.state["phase"]
                if command == "stop" and phase not in ("stopping", "stopped"):
                    self.state["phase"] = "stopping"
                    self.log("stop_requested")
                phase = self.state["phase"]
                if phase == "stopped":
                    break
                if command == "resume":
                    self.take_resume()
                elif command == "pause" and phase not in ("paused", "stopping", "stopped", "needs_human"):
                    self.state.update(resume_phase=phase, phase="paused")
                    self.log("paused", phase=phase)
                elif command == "go" and phase == "paused":
                    self.state["phase"] = self.state.get("resume_phase") or "run"
                    self.log("resumed", phase=self.state["phase"])
                phase = self.state["phase"]
                reason = None if phase == "stopping" else self.planned_exit()
                if reason:
                    # A task that has just finished is already recorded; the next daemon picks its result up.
                    self.save()
                    self.log("planned_restart", reason=reason, phase=phase, gen=self.state["gen"]["n"],
                             step=self.state["gen"].get("step"))
                    raise SystemExit(RESTART_EXIT)
                if phase == "stopping":
                    from .search import Finalizer
                    Finalizer(self).step()
                elif phase not in ("paused", "needs_human"):
                    self.pump_runs()
                    if self.state["phase"] == "stage0":
                        self.stage0()
                    elif self.state["phase"] == "run":
                        from .search import Search
                        Search(self).step()
            except SystemExit:
                raise
            except Exception as error:  # noqa: BLE001 - the loop must survive any single failure
                if self.note_error(error):
                    self.needs_human("内部错误反复出现，没有自行恢复：%s" % repr(error)[:300])
                self.log("daemon_error", error=repr(error), trace=traceback.format_exc()[-3000:],
                         streak=self._errors, same=self._same[1])
                time.sleep(min(300, 10 * self._errors))
            else:
                self._errors = 0
            self.reap_threads()
            try:
                self.keepalive()
                self.check_liveness()
                self.take_requests()
                if now() - self.state["env"].get("disk_at", 0) > 900:
                    self.state["env"]["disk_at"] = now()
                    self.state["env"]["disk"] = wsl.disk_used()
            except Exception as error:  # noqa: BLE001
                self.log("housekeeping_error", error=repr(error))
            try:
                from .report import Dashboard
                Dashboard(self).render()
            except Exception as error:  # noqa: BLE001
                self.log("dashboard_error", error=repr(error), trace=traceback.format_exc()[-1500:])
            try:
                self.save()
            except Exception as error:  # noqa: BLE001 - keep the in-memory state and try again next turn
                self.log("state_save_error", error=repr(error))
                time.sleep(20)
            time.sleep(POLL_S)
        self.log("daemon_stop")

    # ------------------------------------------------------------ LLM threads

    def start_task(self, task_id, role, task_md, write_paths, shell, **options):
        """Launch one agent in the background. ``state['tasks'][task_id]`` tracks it."""
        record = self.state["tasks"].setdefault(task_id, dict(attempts=0))
        record.update(status="running", role=role, started=now(), attempts=record["attempts"] + 1, error="")

        def work():
            try:
                outcome = llm.run_task(self.ws, task_id, role, task_md, write_paths, shell, **options)
            except Exception as error:  # noqa: BLE001
                outcome = dict(status="error", error=repr(error), tokens={}, steps=0, tool_calls=0,
                               session_id=None, duration_s=0.0, text="")
            record = self.state["tasks"].get(task_id, {})
            record.update(status=outcome["status"], finished=now(), duration_s=outcome["duration_s"],
                          error=outcome.get("error", ""), session_id=outcome.get("session_id"),
                          steps=outcome["steps"], tool_calls=outcome["tool_calls"])
            # Section 11. Nothing an agent wrote outside its task may survive it.
            try:
                from . import guard
                undone = guard.restore(self.ws)
                if undone:
                    record["guard_restored"] = [path for _, path in undone][:30]
                    self.log("guard_restored", task=task_id, paths=record["guard_restored"])
                    self.alert("任务 %s 改动了受保护的内容，已还原：%s" % (task_id, "、".join(record["guard_restored"][:5])), level="warn")
                self.refresh_digests()
                own = next((p.split("/")[1] for p in write_paths if p.startswith("candidates/")), None)
                for other in guard.tampered_candidates(self.state, self.ws, own):
                    if self.state["candidates"][other].get("status") not in ("champion",):
                        self.state["candidates"][other].update(status="rejected", reason="它的文件被任务 %s 改动" % task_id)
                        self.alert("候选 %s 的文件被任务 %s 改动，已作废" % (other, task_id), level="warn")
            except Exception as error:  # noqa: BLE001
                self.log("guard_error", task=task_id, error=repr(error))
            # Count the tokens under the model that really ran (read back from opencode's record), not under
            # the model the role was supposed to get. opencode's own default is not a GLM model.
            models = outcome.get("models")
            record["models"] = models
            family = model_family(models)
            bucket = self.state["tokens"].setdefault(family, dict(input=0, output=0, reasoning=0, calls=0))
            for key in ("input", "output", "reasoning"):
                bucket[key] += (outcome.get("tokens") or {}).get(key, 0)
            bucket["calls"] += 1
            if models:
                # Several models in one task is not expected; the one with the most messages carries the tokens.
                used = self.state["tokens"].setdefault("by_model", {})
                row = used.setdefault(max(models, key=models.get), dict(calls=0, input=0, output=0, reasoning=0))
                row["calls"] += 1
                for key in ("input", "output", "reasoning"):
                    row[key] += (outcome.get("tokens") or {}).get(key, 0)
            else:
                record["model_unverified"] = True
            if family != "glm":
                self.alert("任务 %s 实际跑在 %s 的模型上，不是 GLM：%s" % (task_id, family, "、".join(models or ["（opencode 没有记录）"])),
                           level="error")
                self.log("non_glm_model", task=task_id, role=role, models=models)
            by_role = self.state["tokens"].setdefault("by_role", {})
            role_bucket = by_role.setdefault(role, dict(input=0, output=0, calls=0))
            for key in ("input", "output"):
                role_bucket[key] += (outcome.get("tokens") or {}).get(key, 0)
            role_bucket["calls"] += 1
            self.log("llm_task", task=task_id, role=role, status=outcome["status"],
                     duration_s=outcome["duration_s"], tokens=outcome.get("tokens"), error=outcome.get("error", ""),
                     models=models)
            self.save()

        thread = threading.Thread(target=work, daemon=True)
        self.threads[task_id] = thread
        thread.start()

    def refresh_digests(self):
        """Rewrite the two digests the agents read, from the state.

        ``digest/baseline.md`` and ``digest/champion.md`` are the daemon's own: the baseline grows
        with every control run, the champion appears at the first promotion. They are not tracked,
        so the guard's revert leaves them alone, and rewriting them here is what overwrites anything
        an agent may have put into them. (Tracked, the guard reverted the champion to "none" after
        the next task.)
        """
        from .report import write_baseline_digest, write_champion_digest
        if any(bucket.get("light") for bucket in self.state["baseline"].values()):
            write_baseline_digest(self)
        write_champion_digest(self)

    def reap_threads(self):
        for task_id, thread in list(self.threads.items()):
            if not thread.is_alive():
                del self.threads[task_id]

    def task_state(self, task_id):
        """'running' only while a live thread owns the task; a stale record after a restart is 'lost'."""
        record = self.state["tasks"].get(task_id)
        if not record:
            return "none"
        thread = self.threads.get(task_id)
        if record.get("status") == "running":
            return "running" if thread and thread.is_alive() else "lost"
        return record["status"]

    # ------------------------------------------------------------ keeping WSL alive

    def keepalive(self):
        """Hold one WSL session open for as long as the daemon runs.

        WSL stops a distribution that has no attached session, whatever runs inside it, and
        that kills the replay in progress. A sleeping session costs nothing and keeps it up.
        """
        if self._keep is not None and self._keep.poll() is None:
            return
        if self._keep is not None:
            self.log("wsl_keepalive_restarted", code=self._keep.returncode)
        elif self._keep is None and not getattr(self, "_keep_cleaned", False):
            self._keep_cleaned = True
            self.drop_orphan_sessions()
        try:
            self._keep = subprocess.Popen(wsl.KEEPALIVE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:  # noqa: BLE001
            self._keep = None
            self.log("wsl_keepalive_failed", error=repr(error))

    def drop_orphan_sessions(self):
        """Clean up after a previous daemon instance.

        Keep-alive WSL sessions it left would pile up after restarts. An opencode agent it started
        would keep writing into a candidate directory that a relaunched task is writing too.
        """
        orphans = (
            ("Name='wsl.exe'", "*sleep*infinity*"),
            ("Name='opencode.exe'", "*--title tuning-*"),
        )
        for selector, pattern in orphans:
            command = ("Get-CimInstance Win32_Process -Filter \"%s\" | Where-Object { "
                       "$_.CommandLine -like '%s' -and -not (Get-Process -Id $_.ParentProcessId -ErrorAction SilentlyContinue) } | "
                       "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (selector, pattern))
            try:
                subprocess.run(["powershell.exe", "-NoProfile", "-Command", command], capture_output=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def check_liveness(self):
        """A replay whose runner vanished (WSL restarted, process killed) must not wait for its timeout."""
        active = self.state["active"]
        if not active or now() - self._probe_at < 60:
            return
        self._probe_at = now()
        with self._wsl_lock:
            alive = wsl.running_runs()
        if alive is None:
            return
        for run_id in sorted(active):
            if run_id in alive or now() - active[run_id]["started"] < 45:
                continue
            if (self.ws / "runs" / run_id / "result.json").exists():
                continue
            del active[run_id]
            self.alert("一轮回放的运行器消失了（WSL 重启或进程被杀），已记失败并补跑：%s" % run_id, level="warn")
            self.collect(run_id, dict(status="failed", error="runner vanished: WSL restarted or the process was killed"))

    # ------------------------------------------------------------ helper requests

    def take_requests(self):
        """Smoke replays that an agent asked for through ``python tune.py smoke``."""
        folder = self.ws / "requests"
        if not folder.exists():
            return
        for path in sorted(folder.glob("smoke_*.json")):
            if path.name.endswith(".started.json"):
                continue  # the receipt this method writes for the waiting agent
            try:
                request = read_json(path)
            except ValueError:
                path.unlink()
                continue
            source = self.ws / "candidates" / request["cand"]
            # The scope that is open, not the core alone: the runner refuses overlay files above the tier it
            # is given, and the first proposal to touch the second tier (c0109, 2026-12-01) lost both of
            # its smoke attempts, and with them the candidate, to "outside the open scope".
            run_id = self.new_run(request["workload"], "candidate", "smoke", cand=request["cand"], gen=self.state["gen"]["n"],
                                  overlay=source / "overlay" if (source / "overlay").exists() else None,
                                  policy=request.get("policy"), max_tier=open_tier(self.state))
            write_json(path.with_name(path.stem + ".started.json"), dict(run=run_id))
            path.unlink()
            # An agent is waiting on this one: in the search phase it goes ahead of the queue.
            # Stage 0 keeps its own order so its measurements stay untouched.
            queue = self.state["queue"]
            if self.state["phase"] == "run" and run_id in queue:
                queue.remove(run_id)
                queue.insert(0, run_id)
        self.take_manual_candidates()
        self.take_manual_amendments()
        self.take_reference_pin()

    def take_reference_pin(self):
        """``requests/reference_arm.json``: ``{"arm": "spread5", "note": "..."}`` names the factory arm a
        candidate is measured against while there is no champion (``Search.reference_arm``). The flow
        pins the leading arm the first time it needs one; this is a person's say over that pin. In the
        first real run the leading arm changed twice in an afternoon while its rounds came in.
        """
        path = self.ws / "requests" / "reference_arm.json"
        if not path.exists():
            return
        try:
            request = read_json(path)
            arm = request["arm"]
            if arm not in config.FACTORY_ARMS or arm not in (self.state.get("factory") or {}):
                raise KeyError(arm)
        except (ValueError, KeyError, TypeError) as error:
            self.alert("requests/reference_arm.json 没有受理（%r）。要写成 {\"arm\": \"出厂档名\", \"note\": \"...\"}，档名见 digest/factory.md"
                       % (error,), level="error")
            path.unlink()
            return
        if self.state.get("reference_arm") != arm:
            self.state["reference_runs"] = {}           # rounds of the old arm still in flight are not the new arm's
        self.state["reference_arm"] = arm
        note = "参照钉在出厂档 %s%s" % (arm, "：" + request["note"] if request.get("note") else "")
        self.state.setdefault("operator_notes", []).append(dict(at=iso(now()), text=note))
        self.log("reference_pinned", arm=arm, by="request")
        self.alert(note, level="warn")
        path.unlink()

    def take_manual_amendments(self):
        """A stall review a person drops into ``requests/amendment_*.json``.

        ``{"file": "meta/amendments/stall_11.json", "note": "..."}``: the file is read with the lenient
        parser and its lessons, hypotheses and hints go into the state, like the flow's own review. For
        a review whose output the daemon could not read at the time (the first real one, 2026-11-30).
        """
        folder = self.ws / "requests"
        if not folder.exists():
            return
        for path in sorted(folder.glob("amendment_*.json")):
            try:
                request = read_json(path)
                source = (self.ws / str(request["file"])).resolve()
                if not source.is_relative_to(self.ws.resolve()):
                    raise ValueError("file must be inside the workspace")
                amendment = roles.parse_json(source.read_text(encoding="utf-8"))
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.alert("手工放入的复盘没有读出来：%r" % error, level="error")
                self.log("manual_amendment_refused", error=repr(error))
                path.unlink()
                continue
            from .search import apply_amendment_values, write_meta_files
            applied = apply_amendment_values(self.state, amendment, generation=self.state["gen"]["n"])
            write_meta_files(self.ws, self.state)
            self.log("manual_amendment", file=str(request.get("file")), note=str(request.get("note", ""))[:200], **applied)
            self.alert("已应用手工放入的复盘：%s" % str(request.get("note") or request.get("file"))[:120])
            path.unlink()

    def take_manual_candidates(self):
        """Values-only candidates a person drops into ``requests/candidate_*.json``.

        The dry run of docs/新策略自动调优任务说明 section 8 needs one with a known answer (every switch
        off, which must behave like plain TFS), and the operator may want to try a setting by hand. The
        file: {"name": ..., "policy": {...}}; it joins the open generation like a parameter candidate and
        waits, unread, until a generation is open. The same gates apply as to any candidate.
        """
        folder = self.ws / "requests"
        if not folder.exists():
            return
        for path in sorted(folder.glob("candidate_*.json")):
            try:
                request = read_json(path)
            except ValueError:
                path.unlink()
                continue
            gen = self.state["gen"]
            if self.state["phase"] != "run" or not gen.get("opened"):
                return   # kept until a generation is open
            from . import param_search, scope
            from .search import Search
            policy = request.get("policy") if isinstance(request, dict) and isinstance(request.get("policy"), dict) else {}
            issues = ([] if policy else ["policy 不能为空"]) + gates.check_values(policy, self.capabilities())
            issues += scope.check_launch(policy) + gates.check_param_only(policy)
            name = str((request or {}).get("name") or "手工候选")[:80]
            if issues:
                self.alert("手工候选「%s」没有受理：%s" % (name, "；".join(issues)[:300]), level="error")
                self.log("manual_candidate_refused", name=name, issues=issues)
                path.unlink()
                continue
            search = Search(self)
            moves = param_search.moves_of(policy)
            child = search.new_candidate(kind="param", lab=None, gen=gen["n"], tier=0, status="ready", parent=None,
                                         policy=policy, card=param_search.card_for(name, moves), moves=moves, base=None,
                                         base_name=name, manual=True)
            dest = search.cand_dir(child)
            write_json(dest / "policy.json", policy)
            write_json(dest / "card.json", self.state["candidates"][child]["card"])
            gates.write_manifest(dest)
            gen.setdefault("param", []).append(child)
            self.log("manual_candidate", cand=child, name=name, policy=policy)
            self.alert("手工候选「%s」已加入第 %d 代：%s" % (name, gen["n"], child))
            path.unlink()

    # ------------------------------------------------------------ run queue

    def new_run(self, workload, arm, tag, cand=None, gen=0, stress=None, workers=4, overlay=None,
                policy=None, max_tier=0, exclusive=False, group=None, timeout_s=1500, strategy=None):
        """Queue one replay. Returns the run id; the launch happens in pump_runs.

        ``strategy`` says whether the harness carries the four strategy patches. Candidates and the
        factory arms always do; light and plain TFS are the entry's own arms. The runner picks the Dynamo
        build with the heavy-read spread when the policy's launch section asks for one.
        """
        self.state["run_seq"] += 1
        run_id = "r%05d" % self.state["run_seq"]
        folder = self.ws / "runs" / run_id
        folder.mkdir(parents=True, exist_ok=True)
        spec = dict(run_id=run_id, workload=workload, arm=arm, tag=tag, cand=cand, gen=gen, stress=stress,
                    exclusive=bool(exclusive), group=group, created=now(), timeout_s=timeout_s)
        if stress:
            root = "%s/%s" % (STRESS_ROOT, stress)
            remote = dict(input_dir=root + "/input", bench_dir=root + "/bench")
        else:
            bench = config.WORKLOADS[workload]["bench"]
            remote = dict(bench=bench, bench_dir="%s/benchmark/%s" % (wsl.REPO, bench))
        remote.update(
            run_id=run_id, arm=arm, out="%s/runs/%s" % (wsl.WSL_ROOT, run_id), export_dir=wsl.to_wsl(folder),
            base_manifest=wsl.BASE_MANIFEST, port_files=PORT_FILES, port_offset=0, workers=int(workers),
            max_tier=int(max_tier), timeout_s=int(timeout_s), overlay=wsl.to_wsl(overlay) if overlay else None,
            policy=policy or None,
            strategy=bool(strategy if strategy is not None else (arm == "candidate" or tag == "factory")),
            heavy_spread=launch_of(policy))
        spec["remote"] = remote
        write_json(folder / "spec.json", spec)
        self.state["queue"].append(run_id)
        self.state["runs_total"] += 1
        if cand:
            kind = (self.state["candidates"].get(cand) or {}).get("kind", "llm")
            self.state["runs_by_kind"][kind if kind in ("llm", "param") else "llm"] += 1
        self.log("run_queued", run=run_id, workload=workload, arm=arm, tag=tag, cand=cand)
        return run_id

    def capabilities(self):
        return frozenset(self.state.get("capabilities") or ("bandwidth", "snapshot"))

    def drop_tfs_reference(self, workload, reason):
        """Plain TFS cannot finish on this workload (the ingress keeps the last 10000 ledger events and the
        checker needs the first ones). Stop asking for it; the reference is not needed for anything."""
        self.state.setdefault("tfs_unavailable", {})[workload] = reason
        drop = []
        for run_id in list(self.state["queue"]):
            spec = read_json(self.ws / "runs" / run_id / "spec.json")
            if spec["arm"] == "tfs" and spec["tag"] == "baseline" and spec["workload"] == workload:
                self.state["queue"].remove(run_id)
                self.state["runs_total"] -= 1
                drop.append(run_id)
        self.alert("普通 TFS 在 %s 上跑不出有效轮次，不再测它：%s" % (config.WORKLOADS[workload]["title"], reason[:200]), level="warn")
        self.log("tfs_reference_dropped", workload=workload, reason=reason[:300], dropped=drop)

    def pump_runs(self):
        """Collect what finished, then launch what may run now."""
        state = self.state
        active = state["active"]
        for run_id in sorted(active):
            result_path = self.ws / "runs" / run_id / "result.json"
            if result_path.exists():
                try:
                    result = read_json(result_path)
                except ValueError:
                    continue
                del active[run_id]
                self.collect(run_id, result)
            elif now() - active[run_id]["started"] > active[run_id]["timeout"]:
                del active[run_id]
                with self._wsl_lock:
                    wsl.kill(run_id)
                self.collect(run_id, dict(status="failed", error="run timed out"))

        queue = state["queue"]
        while queue:
            if any(item.get("exclusive") for item in active.values()):
                return
            spec = read_json(self.ws / "runs" / queue[0] / "spec.json")
            launch, exclusive = [queue[0]], bool(spec.get("exclusive"))
            if spec.get("group"):
                launch = [rid for rid in queue
                          if (read_json(self.ws / "runs" / rid / "spec.json").get("group") == spec["group"])][:config.PARALLEL]
            level = int(state.get("parallel") or 1)
            if exclusive and active:
                return
            if spec.get("group") and active:
                return
            if not exclusive and not spec.get("group") and len(active) >= level:
                return
            health = self.health()
            if not health["ok"]:
                state["env"].setdefault("waiting_since", iso(now()))
                state["env"]["waiting_reason"] = health["reason"]
                return
            state["env"].pop("waiting_since", None)
            used = sorted(item["slot"] for item in active.values())
            for run_id in launch:
                queue.remove(run_id)
                slot = 0
                while slot in used:
                    slot += 1
                used.append(slot)
                path = self.ws / "runs" / run_id / "spec.json"
                spec = read_json(path)
                spec["remote"]["port_offset"] = slot * wsl.PORT_STEP
                spec["slot"] = slot
                write_json(path, spec)
                remote_path = path.with_name("remote.json")
                write_json(remote_path, spec["remote"])
                with self._wsl_lock:
                    ok, detail = wsl.launch(run_id, remote_path)
                if ok:
                    active[run_id] = dict(slot=slot, started=now(), timeout=spec["remote"]["timeout_s"] + 240,
                                          exclusive=exclusive, group=spec.get("group"), workload=spec["workload"],
                                          tag=spec["tag"], cand=spec.get("cand"))
                    self.log("run_started", run=run_id, slot=slot, workload=spec["workload"], tag=spec["tag"], cand=spec.get("cand"))
                elif any(key in str(detail) for key in WSL_REASONS if key != "not_launched"):
                    # WSL could not take it: keep it and wait for the environment.
                    queue.insert(0, run_id)
                    self.log("run_launch_failed", run=run_id, detail=str(detail)[:300])
                    return
                else:
                    # The runner died at once; twice means the run itself is broken.
                    failures = state.setdefault("launch_fail", {})
                    failures[run_id] = failures.get(run_id, 0) + 1
                    self.log("run_launch_failed", run=run_id, detail=str(detail)[:400])
                    if failures[run_id] < 2:
                        queue.insert(0, run_id)
                    else:
                        self.collect(run_id, dict(status="failed", error="runner exited at once: %s" % str(detail)[-600:]))

    def collect(self, run_id, result):
        """Account for one finished run everywhere it matters."""
        state = self.state
        spec = read_json(self.ws / "runs" / run_id / "spec.json")
        done = result.get("status") == "done"
        state["runs_ok" if done else "runs_failed"] += 1
        summary = result.get("summary") or {}
        self.log("run_finished", run=run_id, status=result.get("status"), workload=spec["workload"], tag=spec["tag"],
                 cand=spec.get("cand"), ttft=summary.get("mean_ttft_s"), makespan=summary.get("makespan_s"),
                 error=result.get("error", ""), detail="" if done else failure_reason(result)[-240:])
        state["dashboard"]["last_run"] = dict(run=run_id, workload=spec["workload"], tag=spec["tag"], cand=spec.get("cand"),
                                              status=result.get("status"), at=iso(now()), error=result.get("error", ""))
        cand = state["candidates"].get(spec.get("cand")) if spec.get("cand") else None
        if cand is not None and spec["tag"] in CANDIDATE_TAGS:
            # State is JSON on disk: keys must be strings.
            key = queued_key(spec["tag"], spec["workload"])
            cand.setdefault("queued", {})[key] = max(0, cand["queued"].get(key, 0) - 1)
        if not done:
            if spec["tag"] in INFRA_TAGS:
                if spec["arm"] == "light":
                    state["light_failed_streak"] += 1
                    if state["light_failed_streak"] >= 10:
                        self.needs_human("连续 10 轮默认策略运行失败：%s" % failure_reason(result)[:400])
                # Baselines, factory arms and stress runs are the reference for everything: replace a lost
                # one, twice at most.
                key = "%s|%s|%s|%s" % (spec["tag"], spec["arm"], spec["workload"], spec.get("stress"))
                retries = state.setdefault("infra_retry", {})
                retries[key] = retries.get(key, 0) + 1
                if spec["arm"] == "tfs" and spec["tag"] == "baseline":
                    fails = state.setdefault("tfs_fail", {})
                    fails[spec["workload"]] = fails.get(spec["workload"], 0) + 1
                    if fails[spec["workload"]] >= TFS_REFERENCE_FAILURES:
                        self.drop_tfs_reference(spec["workload"], failure_reason(result))
                        return
                if retries[key] <= 2 and spec["tag"] != "control":
                    self.new_run(spec["workload"], spec["arm"], spec["tag"], gen=spec.get("gen", 0), stress=spec.get("stress"),
                                 workers=spec["remote"].get("workers", 4), exclusive=spec.get("exclusive", False),
                                 group=spec.get("group"), policy=spec["remote"].get("policy"),
                                 strategy=spec["remote"].get("strategy"), timeout_s=spec.get("timeout_s", 1500))
            elif cand is not None:
                name = "%s|%s" % (spec["tag"], spec["workload"])
                cand["fail"][name] = cand.get("fail", {}).get(name, 0) + 1
                if cand["fail"][name] >= 2:
                    cand["run_failed"] = "%s %s：%s" % (spec["workload"], spec["tag"], failure_reason(result))
                else:
                    self.requeue(spec, cand["id"])
            return
        if spec["arm"] == "light":
            state["light_failed_streak"] = 0
        if spec["tag"] in ("baseline", "control") and not spec.get("stress"):
            bucket = state["baseline"].setdefault(spec["workload"], {}).setdefault(
                spec["arm"], dict(ttft=[], makespan=[], runs=[]))
            bucket["ttft"].append(summary["mean_ttft_s"])
            bucket["makespan"].append(summary["makespan_s"])
            bucket["runs"].append(run_id)
        elif spec["tag"] == "factory":
            data = state["factory"].setdefault(spec["arm"], {}).setdefault(
                spec["workload"], dict(ttft=[], makespan=[], runs=[]))
            data["ttft"].append(summary["mean_ttft_s"])
            data["makespan"].append(summary["makespan_s"])
            data["runs"].append(run_id)
        elif spec["tag"] == "stress_baseline":
            light = state["stress_baseline"].setdefault(spec["stress"], dict(light=dict(ttft=[], makespan=[], runs=[])))["light"]
            light["ttft"].append(summary["mean_ttft_s"])
            light["makespan"].append(summary["makespan_s"])
            light["runs"].append(run_id)
        elif spec["tag"] == "final" and spec["arm"] == "light":
            final = state.setdefault("final", {}).setdefault("light", {}).setdefault(spec["workload"], dict(ttft=[], makespan=[]))
            final["ttft"].append(summary["mean_ttft_s"])
            final["makespan"].append(summary["makespan_s"])
        elif cand is not None and spec["tag"] in CANDIDATE_TAGS:
            runs = cand.setdefault("runs", {}).setdefault(spec["workload"], {})
            runs.setdefault(spec["tag"], []).append(dict(run=run_id, ttft=summary["mean_ttft_s"], makespan=summary["makespan_s"],
                                                         stress=spec.get("stress")))
        if spec["tag"] == "control":
            self.check_control(spec["workload"], summary["mean_ttft_s"], summary["makespan_s"])
        if spec["tag"] in ("screen", "confirm", "attack"):
            state["since_control"] += 1
            if state["since_control"] >= config.CONTROL_EVERY and state["phase"] == "run":
                state["since_control"] = 0
                workloads = list(config.WORKLOADS)
                self.new_run(workloads[state["runs_ok"] % len(workloads)], "light", "control", gen=state["gen"]["n"])

    def requeue(self, spec, cand_id):
        """One replacement for a failed candidate replay; a second failure stops the candidate."""
        folder = self.ws / "candidates" / cand_id
        cand = self.state["candidates"][cand_id]
        key = queued_key(spec["tag"], spec["workload"])
        cand.setdefault("queued", {})[key] = cand["queued"].get(key, 0) + 1
        self.new_run(spec["workload"], spec["arm"], spec["tag"], cand=cand_id, gen=spec.get("gen", cand.get("gen", 0)),
                     stress=spec.get("stress"), workers=spec["remote"].get("workers", 4),
                     overlay=folder / "overlay" if (folder / "overlay").exists() else None,
                     policy=spec["remote"].get("policy"), max_tier=spec["remote"].get("max_tier", 0),
                     exclusive=spec.get("exclusive", False), group=spec.get("group"),
                     strategy=spec["remote"].get("strategy"), timeout_s=spec.get("timeout_s", 1500))

    def check_control(self, workload, ttft, makespan):
        light = self.state["baseline"].get(workload, {}).get("light")
        if not light or len(light["ttft"]) < 3:
            return
        outside = evaluator.control_ok(dict(ttft=light["ttft"], makespan=light["makespan"]), ttft, makespan)
        if not outside:
            self.state["drift_strikes"] = 0
            return
        self.state["drift_strikes"] += 1
        self.alert("对照运行偏离基线 3 个标准差：%s（%s）" % (workload, "、".join(outside)), level="warn")
        self.log("drift", workload=workload, ttft=ttft, makespan=makespan, strikes=self.state["drift_strikes"])
        if self.state["drift_strikes"] >= 2:
            self.state["drift_strikes"] = 0
            self.state.setdefault("baseline_archives", []).append(dict(at=iso(now()), data=self.state["baseline"]))
            for workload in config.WORKLOADS:
                for _ in range(5):
                    self.new_run(workload, "light", "baseline", gen=self.state["gen"]["n"])
            self.alert("确认环境漂移，正在重测默认策略基线（25 轮）", level="warn")
            self.log("rebaseline")

    def busy(self):
        return bool(self.state["queue"] or self.state["active"])

    # ------------------------------------------------------------ stage 0

    def stage0(self):
        """Baselines, the factory arms, the stress suite, the noise bands
        (docs/新策略自动调优任务说明-20261128.md, section 8).

        Rounds of every workload follow each other, so that a slow drift of the machine does not land
        on one workload or one arm. Replays are measured one at a time; there are no parallel probes.
        """
        import copy
        from .report import params_markdown, write_baseline_digest, write_bounds, write_factory_digest
        state, step = self.state, self.state["stage0"]
        if step["step"] == "baseline":
            if not step.get("queued"):
                for index in range(max(config.BASELINE_LIGHT_RUNS, config.BASELINE_TFS_RUNS)):
                    for workload in config.WORKLOADS:
                        if index < config.BASELINE_LIGHT_RUNS:
                            self.new_run(workload, "light", "baseline")
                        if index < config.BASELINE_TFS_RUNS and workload not in state.get("tfs_unavailable", {}):
                            self.new_run(workload, "tfs", "baseline")
                step["queued"] = True
                self.log("stage0_baseline_queued", light=config.BASELINE_LIGHT_RUNS, tfs=config.BASELINE_TFS_RUNS)
            enough = all(len(state["baseline"].get(w, {}).get("light", {}).get("ttft", [])) >= config.BASELINE_LIGHT_RUNS
                         for w in config.WORKLOADS)
            if enough and not self.busy():
                step["step"] = "factory"
            return
        if step["step"] == "factory":
            if not step.get("capabilities_checked"):
                step["capabilities_checked"] = True
                if wsl.heavy_spread_available():
                    state["capabilities"] = sorted(set(state.get("capabilities") or []) | {"heavy_spread"})
                self.log("capabilities", capabilities=state["capabilities"])
            # Each step has a flag of its own. The factory step first read the baseline step's ``queued``,
            # found it set, queued nothing and went on: the first real run started its search with no
            # factory reference at all (2026-11-30). The previous run lost a phase the same way.
            if not step.get("factory_queued"):
                for arm, spec in config.FACTORY_ARMS.items():
                    if spec.get("needs") and spec["needs"] not in self.capabilities():
                        continue
                    policy = copy.deepcopy(spec["policy"])
                    if spec.get("heavy_spread"):
                        policy["launch"] = dict(heavy_spread=spec["heavy_spread"])
                    for _ in range(config.FACTORY_RUNS):
                        for workload in config.WORKLOADS:
                            self.new_run(workload, arm, "factory", policy=policy)
                step["factory_queued"] = True
                self.log("stage0_factory_queued", runs=config.FACTORY_RUNS)
            if self.busy():
                return
            state["factory_missing"] = []
            for arm, spec in config.FACTORY_ARMS.items():
                if spec.get("needs") and spec["needs"] not in self.capabilities():
                    state["factory_missing"].append(dict(arm=arm, why="本机没有带重读分散的 Dynamo 构建"))
                    continue
                short = [config.WORKLOADS[w]["title"] for w in config.WORKLOADS
                         if len((state["factory"].get(arm, {}).get(w, {}).get("ttft") or [])) < 2]
                if short:
                    state["factory_missing"].append(dict(arm=arm, why="这些负载上没有足够的有效轮次：%s" % "、".join(short)))
            if not state["factory"]:
                self.alert("出厂参考一轮都没有测成，候选将只与默认策略比较，没有「不弱于出厂」这道检查", level="error")
            step["step"] = "stress"
            return
        if step["step"] == "stress":
            if not step.get("built"):
                ok, detail = self.build_stress()
                if not ok:
                    self.alert("压力负载没有生成：%s" % str(detail)[-200:], level="error")
                step.update(built=True, ok=ok)
            if step.get("ok"):
                # Three baseline runs per stress workload, asked for once. One that fails every
                # time simply ends without a baseline and is left out of the attack suite.
                asked = state.setdefault("stress_asked", {})
                for name, spec in config.STRESS_SPECS.items():
                    have = len(state["stress_baseline"].get(name, {}).get("light", {}).get("ttft") or [])
                    for _ in range(max(0, STRESS_BASELINE_RUNS - max(asked.get(name, 0), have))):
                        self.new_run(name, "light", "stress_baseline", stress=name, workers=spec.get("workers", 4))
                    asked[name] = max(STRESS_BASELINE_RUNS, asked.get(name, 0))
            if self.busy():
                return
            step["step"] = "bounds"
            return
        if step["step"] == "bounds":
            write_bounds(self)
            write_baseline_digest(self)
            write_factory_digest(self)
            (self.ws / "digest" / "params.md").write_text(params_markdown(self.capabilities()), encoding="utf-8")
            if state.get("candidates"):
                # Stage 0 re-entered while a generation was under way (the factory reference has to be
                # measured before anything is promoted): go back to that generation, do not start over.
                state.update(phase="run", resume_phase="run")
                self.log("stage0_done", capabilities=sorted(self.capabilities()), stress_built=state["stress"].get("built", False),
                         factory_missing=state["factory_missing"], tfs_unavailable=sorted(state.get("tfs_unavailable", {})),
                         resumed_generation=state["gen"]["n"])
                self.alert("出厂参考补测完成，回到第 %d 代" % state["gen"]["n"])
                return
            state.update(phase="run", gen=dict(n=0, step="open"))
            self.log("stage0_done", capabilities=sorted(self.capabilities()), stress_built=state["stress"].get("built", False),
                     factory_missing=state["factory_missing"], tfs_unavailable=sorted(state.get("tfs_unavailable", {})))

    def build_stress(self):
        with self._wsl_lock:
            rc, out, err, reason = wsl.call("cd %s && %s scripts/tuning/wsl/stress_gen.py --out %s\n"
                                            % (wsl.REPO, wsl.PY, STRESS_ROOT), timeout=2400)
        ok = rc == 0 and "STRESS_OK" in out
        self.state["stress"] = dict(built=ok, detail=(out + err)[-800:], at=iso(now()))
        self.log("stress_built", ok=ok, detail=(out + err)[-500:])
        return ok, (out + err)[-800:]
