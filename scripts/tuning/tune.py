#!/usr/bin/env python
"""Entry point of the strategy tuning workflow (docs/新策略自动调优任务说明-20261128.md).

  python tune.py init --workspace D:\\Coding\\tfs-tuning-1128 [--repo PATH] [--skip-wsl]
  python tune.py daemon            run the orchestrator; returns only after a STOP
  python tune.py status            one screen of text
  python tune.py control pause | resume | stop | unfreeze | restart
                                    resume: also leaves the "needs human" state and returns to the phase
                                    it interrupted. unfreeze: register changed frozen files; restart:
                                    reload the deployed code. The daemon does those two itself at the first
                                    moment no model task runs.
  python tune.py gate CANDIDATE    (agents) the static gate, offline
  python tune.py test CANDIDATE    (agents) run a candidate's unit tests in WSL
  python tune.py smoke CANDIDATE WORKLOAD   (agents) ask for one replay and wait for it

The default workspace is the directory holding this file. The daemon commits its generation summaries
in a worktree of BRANCH; the user's checkout keeps its own branch.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from tuning import config, daemon as core, gates, param_search, report, roles, wsl  # noqa: E402
from tuning.store import Store, read_json, write_json  # noqa: E402

# The daemon commits generation summaries and champions in its own worktree of this branch; the user's
# checkout keeps lql_1128_opt (docs/新策略自动调优任务说明-20261128.md, P8).
BRANCH = "lql_1128_tuning"
# What the workspace freezes under base/: the package sources the candidates may change, the entry and
# its patches, the workflow's own WSL side, and the two design documents.
BASE_PATHS = ["dynamo_vllm_cpu_sim/sim", "dynamo_vllm_cpu_sim/scripts", "dynamo_vllm_cpu_sim/patched",
              "dynamo_vllm_cpu_sim/minimax_prefill", "scripts/four_worker", "scripts/run_4w25.sh",
              "scripts/tuning/wsl", "scripts/tuning/tuning", "docs/TFS自动调优工作流设计-20261125.md",
              "docs/新策略自动调优任务说明-20261128.md", "docs/四实例TFS策略入口.md"]
# The patches run_4w25.sh puts on a strategy harness, applied to base/ so that a candidate's overlay is
# a diff against the code it really runs on.
BASE_PATCHES = ["stack.patch", "bandwidth_central.patch", "bandwidth_scheduler.patch",
                "snapshot_central.patch", "snapshot_scheduler.patch"]
IGNORE = """runs/
candidates/
digest/gen_*/
digest/baseline.md
digest/champion.md
digest/factory.md
digest/params.md
tasks/
meta/
reviews/
judgements/
audits/
crossval/
generations/
requests/
tools/
control/
repo/
dashboard/
state.json*
ledger.jsonl*
daemon.log
daemon.pid
NEEDS_HUMAN.md
SUPERVISOR_STOPPED.txt
FINAL_REPORT.md
__pycache__/
*.pyc
.opencode/agents/
"""
SUPERVISOR = '''Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = base
fast = 0
Do While Not fso.FileExists(base & "\\control\\STOP")
    started = Timer
    code = shell.Run("""%s"" ""tune.py"" daemon", 0, True)
    If code = 0 Then Exit Do
    elapsed = Timer - started
    If elapsed < 0 Then elapsed = elapsed + 86400
    If elapsed < 120 Then fast = fast + 1 Else fast = 0
    If fast >= 5 Then
        Set note = fso.CreateTextFile(base & "\\SUPERVISOR_STOPPED.txt", True)
        note.WriteLine "The daemon exited within two minutes of starting five times in a row."
        note.WriteLine "The supervisor stopped restarting it. See daemon.log and ledger.jsonl."
        note.Close
        Exit Do
    End If
    WScript.Sleep 60000
Loop
'''


def workspace_of(args):
    return Path(getattr(args, "workspace", None) or HERE).resolve()


def write_cmd(path, text):
    """Write a batch file with exactly the line ends it was written with.

    cmd.exe reads CRLF; text mode on Windows would turn each CRLF into CR CR LF.
    """
    path.write_text(text, encoding="utf-8", newline="\n")


def frozen_mismatch(ws):
    """Frozen files whose deployed bytes differ from the hashes the workspace registered.

    The daemon refuses to start on such a difference, and the supervisor stops relaunching it after
    five quick exits. A deploy that changes a frozen file therefore has to be followed by
    ``control unfreeze`` before the daemon is next restarted, even when nothing restarts it at once.
    """
    ws = Path(ws)
    path = ws / "state.json"
    registered = json.loads(path.read_text(encoding="utf-8")).get("frozen") if path.exists() else None
    if not registered:
        return []
    return sorted(name for name in core.FROZEN_FILES
                  if registered.get(name) != hashlib.sha256((ws / "tuning" / name).read_bytes()).hexdigest())


def write_controls(ws, pythonw):
    """The supervisor loop and the batch files that start it, open the dashboard and control the daemon."""
    supervisor = SUPERVISOR % pythonw
    (ws / "守护.vbs").write_text(supervisor, encoding="utf-8")
    # The same script under an ASCII name: other launchers mangle non-ASCII paths.
    (ws / "supervisor.vbs").write_text(supervisor, encoding="utf-8")
    for name, action in (("暂停.cmd", "PAUSE"), ("停止并收尾.cmd", "STOP")):
        write_cmd(ws / name, '@echo off\r\nchcp 65001 >nul\r\ncd /d "%%~dp0"\r\nif not exist control mkdir control\r\n'
                   'type nul > control\\%s\r\necho 已记录：%s\r\ntimeout /t 3 >nul\r\n' % (action, action))
    write_cmd(ws / "继续.cmd", '@echo off\r\nchcp 65001 >nul\r\ncd /d "%%~dp0"\r\n'
               'if not exist control mkdir control\r\n'
               'if exist control\\PAUSE del control\\PAUSE\r\n'
               'type nul > control\\RESUME\r\n'
               'echo 已继续。守护进程每 5 秒检查一次；需要人工处理的状态也由它退出。\r\ntimeout /t 3 >nul\r\n')
    write_cmd(ws / "启动看板.cmd", '@echo off\r\ncd /d "%%~dp0"\r\nstart "" "dashboard\\index.html"\r\n')


def patch_base(base):
    """Apply the entry's patches to base/ with the local patch. True when every one applied cleanly."""
    exe = shutil.which("patch")
    if not exe:
        return False
    package = base / "dynamo_vllm_cpu_sim"
    for name in BASE_PATCHES:
        with open(base / "scripts" / "four_worker" / name, "rb") as stream:
            result = subprocess.run([exe, "-s", "--no-backup-if-mismatch", "-p1", "-d", str(package)],
                                    stdin=stream, capture_output=True)
        if result.returncode:
            return False
    return "fair_share_Bps" in (package / "sim" / "stack" / "read_admission.py").read_text(encoding="utf-8", errors="replace")


def patched_base_from_wsl(ws):
    """base/<package>/{scripts,sim,patched} := the harness the runner builds in WSL with the strategy
    patches: what a candidate's code really runs on, and what its overlay is diffed against."""
    base = ws / "base" / "dynamo_vllm_cpu_sim"
    script = """
set -e
root=%s
cd $root/repo
rm -rf $root/base_tree && mkdir -p $root/base_tree/input
$root/repo/dynamo_vllm_cpu_sim/.venv/bin/python - <<'PYEOF'
import sys
from pathlib import Path
sys.path.insert(0, "%s/scripts/tuning/wsl")
import run_tuning
run_tuning.build_harness(dict(arm="candidate", strategy=True), Path("%s/base_tree"), sys.executable)
PYEOF
tar -C $root/base_tree/harness -cf $root/base_tree/tree.tar scripts sim patched
echo BASE_TREE_OK
""" % (wsl.WSL_ROOT, wsl.REPO, wsl.WSL_ROOT)
    rc, out, err, reason = wsl.call(script, timeout=600)
    if rc != 0 or "BASE_TREE_OK" not in out:
        raise SystemExit("从 WSL 取打过补丁的冻结基线失败（%s %s）" % (reason, err[-300:]))
    # Through the file share rather than a pipe: wsl.exe prints a proxy notice that is not tar.
    archive = Path(r"\\wsl.localhost\%s%s\base_tree\tree.tar" % (wsl.DISTRO, wsl.WSL_ROOT.replace("/", "\\")))
    with tarfile.open(archive) as tar:
        members = [m for m in tar.getmembers() if m.name.split("/")[0] in ("scripts", "sim", "patched")]
        for name in ("scripts", "sim", "patched"):
            shutil.rmtree(base / name, ignore_errors=True)
        tar.extractall(base, members=members, filter="data")
    text = (base / "sim" / "stack" / "read_admission.py").read_text(encoding="utf-8", errors="replace")
    if "fair_share_Bps" not in text:
        raise SystemExit("冻结基线里没有策略补丁的内容（read_admission.py 缺 fair_share_Bps）")


# ---------------------------------------------------------------- init

def cmd_init(args):
    ws, repo = workspace_of(args), Path(args.repo).resolve()
    bad = config.non_glm_models()
    if bad:
        # docs/新策略自动调优任务说明-20261128.md, section 6.4: a model that is not GLM refuses to start.
        raise SystemExit("角色配置里有不是 GLM 的模型，拒绝部署：%s。Kimi 系列的额度已经用完。" % "、".join(bad))
    ws.mkdir(parents=True, exist_ok=True)
    for name in ("runs", "control", "dashboard", "requests", "digest", "meta", "tasks"):
        (ws / name).mkdir(exist_ok=True)
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    branch = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip()

    # 1. the orchestrator's own code, so the daemon never runs from the user's checkout
    (ws / "tuning").mkdir(exist_ok=True)
    for path in (HERE / "tuning").glob("*.py"):
        shutil.copy2(path, ws / "tuning" / path.name)
    shutil.copy2(HERE / "tune.py", ws / "tune.py")

    # 2. what the agents see
    (ws / "AGENTS.md").write_text(roles.WORKSPACE_RULES, encoding="utf-8")
    (ws / ".opencode" / "agents").mkdir(parents=True, exist_ok=True)
    write_json(ws / ".opencode" / "opencode.json", roles.OPENCODE_CONFIG)
    (ws / ".gitignore").write_text(IGNORE, encoding="utf-8")

    # 3. the frozen package sources, read-only for agents and the diff base of every overlay. They carry
    #    the stack patch and the four strategy patches: that is the code a candidate changes.
    base = ws / "base"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir()
    archive = subprocess.run(["git", "-C", str(repo), "-c", "core.autocrlf=false", "archive", "HEAD", "--format=tar", "--"]
                             + BASE_PATHS, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(base, filter="data")
    report.write_code_map(ws)
    (ws / "digest" / "params.md").write_text(report.params_markdown(), encoding="utf-8")
    # With WSL the base is taken from the harness the runner builds (below), so that it is exactly what a
    # candidate's code runs on. The local patch is the fallback for --skip-wsl.
    patched = patch_base(base) if args.skip_wsl else False

    # 4. state
    store = Store(ws)
    if not (ws / "state.json").exists():
        write_json(ws / "state.json", core.initial_state(commit))
        store.append(dict(kind="init", commit=commit, branch=branch))
    else:
        state = store.load()
        state["base_commit"] = commit
        write_json(ws / "state.json", state)
        store.append(dict(kind="reinit", commit=commit, branch=branch))

    # 5. the workspace is a git repository holding exactly the protected files. The commit
    #    comes last, after every file is written: the daemon's guard reverts any uncommitted
    #    change to a protected file after each model task, which would undo a fresh deploy.
    if not (ws / ".git").exists():
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
    # The guard restores a tracked file an agent touched with ``git checkout``. With the user's global
    # autocrlf=true that would rewrite it with CRLF; for a frozen file the hash check then refuses the
    # next start. The workspace repository keeps its files as stored.
    for key, value in (("user.name", "tuning-workflow"), ("user.email", "tuning@localhost"), ("core.autocrlf", "false")):
        subprocess.run(["git", "-C", str(ws), "config", key, value], check=True)

    # 6. a worktree of the tuning branch, so commits never touch the user's checkout
    if not (ws / "repo").exists():
        result = subprocess.run(["git", "-C", str(repo), "worktree", "add", str(ws / "repo"), BRANCH],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            print("警告：无法建立仓库工作树（%s）。冠军将只保存在工作区，不会提交。" % result.stderr.strip()[-200:])

    # 7. controls
    write_controls(ws, Path(sys.executable).with_name("pythonw.exe"))

    # 7b. the digests the daemon rewrites are not tracked: as tracked files the guard reverted each
    #     update to the committed version (the champion digest back to "none" after the next model task)
    subprocess.run(["git", "-C", str(ws), "rm", "-q", "--cached", "--ignore-unmatch", "digest/baseline.md", "digest/champion.md",
                    "digest/factory.md", "digest/params.md"], check=False, capture_output=True)

    # 7c. the base must be patched before it is committed: the guard restores tracked files after every
    #     model task, so a patch applied after the commit would be undone.
    wsl_done = False
    if not patched and not args.skip_wsl:
        wsl_setup(repo)
        wsl_done = True
        patched_base_from_wsl(ws)
        if wsl.heavy_spread_available():
            state = read_json(ws / "state.json")
            state["capabilities"] = sorted(set(state.get("capabilities") or ["bandwidth", "snapshot"]) | {"heavy_spread"})
            write_json(ws / "state.json", state)
        (ws / "digest" / "params.md").write_text(
            report.params_markdown(read_json(ws / "state.json").get("capabilities") or []), encoding="utf-8")
        patched = True
    if not patched:
        print("警告：base/ 没有打上策略补丁（本机没有 patch，或指定了 --skip-wsl）。候选的覆盖层会和运行器实际运行的代码不一致；"
              "不要用它评价候选。")

    # 8. commit everything that was written, so the tree the guard defends is the deployed one
    subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(ws), "commit", "-q", "-m", "workspace baseline %s" % commit[:10],
                    "--allow-empty"], check=True)

    if not args.skip_wsl and not wsl_done:
        wsl_setup(repo)
    changed = frozen_mismatch(ws)
    if changed:
        print("警告：冻结文件与工作区登记的哈希不同：%s。重启守护进程之前先运行 control unfreeze，否则它拒绝启动。"
              % "、".join(changed))
    print(json.dumps(dict(workspace=str(ws), commit=commit, branch=branch, frozen_changed=changed,
                          base_patched=patched), ensure_ascii=False))
    return 0


def wsl_setup(repo):
    """Import the branch into WSL as the frozen base and hash its harnesses."""
    print("导入仓库到 WSL（约 820 MB）…")
    rc, out, err, reason = wsl.call("rm -rf %(root)s/repo.new && mkdir -p %(root)s/repo.new %(root)s/runs %(root)s/tmp\n"
                                    % dict(root=wsl.WSL_ROOT), timeout=300)
    if rc != 0:
        raise SystemExit("WSL 不可用：%s %s" % (reason, err[-200:]))
    archive = subprocess.Popen(["git", "-C", str(repo), "-c", "core.autocrlf=false", "archive", "--format=tar", BRANCH],
                               stdout=subprocess.PIPE)
    env = dict(os.environ, WSL_UTF8="1")
    extract = subprocess.run(["wsl.exe", "-d", wsl.DISTRO, "--", "tar", "-xf", "-", "-C", wsl.WSL_ROOT + "/repo.new"],
                             stdin=archive.stdout, env=env)
    archive.stdout.close()
    archive.wait()
    if extract.returncode:
        raise SystemExit("导入失败")
    script = """
set -e
rm -rf %(root)s/repo && mv %(root)s/repo.new %(root)s/repo
cd %(root)s/repo
P=dynamo_vllm_cpu_sim
[ -e $P/.venv ] || ln -s /root/.local/share/dynamo-vllm-simulation/139b58d6a3fb/.venv $P/.venv
[ -e $P/upstream ] || ln -s /root/.local/share/dynamo-vllm-simulation/139b58d6a3fb/upstream $P/upstream
test -x $P/.venv/bin/python && echo venv_ok
test -d $P/upstream/vllm && echo upstream_ok || echo upstream_missing
$P/.venv/bin/python scripts/tuning/wsl/run_tuning.py --base-manifest %(root)s/base_manifest.json
echo WSL_SETUP_OK
""" % dict(root=wsl.WSL_ROOT)
    rc, out, err, reason = wsl.call(script, timeout=600)
    print(out.strip()[-600:], err.strip()[-300:])
    if "WSL_SETUP_OK" not in out:
        raise SystemExit("WSL 基线搭建失败（%s）" % reason)


# ---------------------------------------------------------------- agent helpers

def _card_tier(ws, cand_dir):
    card, _ = gates.load_card(cand_dir)
    state = read_json(ws / "state.json") if (ws / "state.json").exists() else {}
    return gates.card_tier(card or {}, core.open_tier(state))


def cmd_test(args):
    ws = workspace_of(args)
    cand_id = args.candidate
    if not cand_id.isalnum():
        print("候选编号只能是字母和数字")
        return 2
    cand_dir = ws / "candidates" / cand_id
    if not cand_dir.exists():
        print("没有这个候选目录：candidates/%s" % cand_id)
        return 2
    status, detail = wsl.candidate_tests(cand_dir, _card_tier(ws, cand_dir))
    print("单测结果：%s" % {"pass": "通过", "fail": "未通过", "missing": "没有测试", "error": "无法运行"}[status])
    print(detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False))
    with open(cand_dir / "helper.log", "a", encoding="utf-8") as stream:
        stream.write("%s test %s %s\n" % (time.strftime("%H:%M:%S"), cand_id, status))
    return 0 if status == "pass" else 1


def cmd_gate(args):
    """The static gate, offline: scope, protected functions, forbidden content, card, parameters, tests."""
    ws = workspace_of(args)
    cand_id = args.candidate
    if not cand_id.isalnum():
        print("候选编号只能是字母和数字")
        return 2
    cand_dir = ws / "candidates" / cand_id
    if not cand_dir.exists():
        print("没有这个候选目录：candidates/%s" % cand_id)
        return 2
    state = read_json(ws / "state.json") if (ws / "state.json").exists() else {}
    result = gates.static_gate(cand_dir, ws / "base", core.open_tier(state),
                              state.get("capabilities") or ["bandwidth", "snapshot"])
    # The flow does not replay settings that an earlier candidate already ran with. Said here, the
    # proposer can still change course; said at the gate in the flow, the candidate is simply out.
    # (Generation 21 of the first real run proposed the settings of c0045, a level-1 failure.)
    twin = None
    if result.passed and not any(rel.endswith(".py") for rel in result.files):
        twin = param_search.settings_twin(state, gates.load_policy(cand_dir), skip=cand_id)
    if twin:
        result.issues.append("取值与已经跑过的候选 %s 完全相同，这一组取值不再回放。那一次：%s"
                             % (twin["id"], (twin.get("reason") or twin.get("status") or "")[:300]))
    print("静态门禁：%s" % ("通过" if result.passed else "未通过"))
    for issue in result.issues:
        print("  问题：" + issue)
    for warning in result.warnings:
        print("  提醒：" + warning)
    if result.allow_lines:
        print("  带许可标记、将由红队复核的行：")
        for line in result.allow_lines:
            print("    " + line)
    with open(cand_dir / "helper.log", "a", encoding="utf-8") as stream:
        stream.write("%s gate %s %s\n" % (time.strftime("%H:%M:%S"), cand_id, "pass" if result.passed else "fail"))
    return 0 if result.passed else 1


def cmd_smoke(args):
    ws = workspace_of(args)
    cand_id, workload = args.candidate, args.workload
    if not cand_id.isalnum() or workload not in config.WORKLOADS:
        print("用法：python tune.py smoke <候选编号> <%s>" % "|".join(config.WORKLOADS))
        return 2
    cand_dir = ws / "candidates" / cand_id
    if not cand_dir.exists():
        print("没有这个候选目录：candidates/%s" % cand_id)
        return 2
    requests = ws / "requests"
    if len(list(requests.glob("smoke_%s_*.started.json" % cand_id))) >= 2:
        print("这个候选已经用过两次冒烟回放，不能再申请。")
        return 1
    stem = "smoke_%s_%d" % (cand_id, int(time.time()))
    policy = read_json(cand_dir / "policy.json") if (cand_dir / "policy.json").exists() else None
    write_json(requests / (stem + ".json"), dict(cand=cand_id, workload=workload, policy=policy, at=time.time()))
    print("已申请一次 %s 回放，等待编排器安排（守护进程必须在运行）…" % workload)
    deadline = time.time() + 1500
    run_id = None
    while time.time() < deadline:
        started = requests / (stem + ".started.json")
        if started.exists():
            run_id = read_json(started)["run"]
            break
        time.sleep(5)
    if not run_id:
        print("15 分钟内没有被受理。确认守护进程在运行，然后重试。")
        return 1
    print("已排队：%s" % run_id)
    while time.time() < deadline:
        path = ws / "runs" / run_id / "result.json"
        if path.exists():
            result = read_json(path)
            if result["status"] == "done":
                write_json(cand_dir / "smoke_agent.json", dict(run=run_id, workload=workload, summary=result["summary"], digest=result["digest"]))
                print("完成。平均 TTFT %.3f s，完成时间 %.3f s。明细在 candidates/%s/smoke_agent.json。" % (
                    result["summary"]["mean_ttft_s"], result["summary"]["makespan_s"], cand_id))
                return 0
            print("回放失败：%s\n%s" % (result.get("error"), (result.get("log_tail") or "")[-1500:]))
            return 1
        time.sleep(5)
    print("等待超时。")
    return 1


# ---------------------------------------------------------------- control

def cmd_daemon(args):
    ws = workspace_of(args)
    bad = config.non_glm_models()
    if bad:
        raise SystemExit("角色配置里有不是 GLM 的模型，拒绝启动：%s。Kimi 系列的额度已经用完。" % "、".join(bad))
    log = open(ws / "daemon.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log
    core.Daemon(ws).loop()
    return 0


def cmd_status(args):
    ws = workspace_of(args)
    state = read_json(ws / "state.json") if (ws / "state.json").exists() else {}
    d = core.Daemon(ws)
    d.state = state
    champion = state.get("candidates", {}).get(state.get("champion")) if state.get("champion") else None
    print("阶段：%s%s   第 %d 代（%s）   并行度 %d" % (
        state.get("phase"), ("  需要人工处理：" + state["needs_human"]) if state.get("needs_human") else "",
        state.get("gen", {}).get("n", 0), state.get("gen", {}).get("step"), state.get("parallel", 1)))
    print("冠军：%s %s" % (state.get("champion") or "无", (champion or {}).get("card", {}).get("name", "") if champion else ""))
    print("运行：%d 轮（成功 %d，失败 %d）  排队 %d  在跑 %d  WSL：%s" % (
        state.get("runs_total", 0), state.get("runs_ok", 0), state.get("runs_failed", 0), len(state.get("queue", [])),
        len(state.get("active", {})), "正常" if d.health()["ok"] else d.health()["reason"]))
    for row in (state.get("alerts") or [])[-5:]:
        print("  [%s] %s %s" % (row["level"], row["at"], row["text"]))
    waiting = [name for name in ("UNFREEZE", "RESTART") if (ws / "control" / name).exists()]
    if waiting:
        print("已登记、等模型任务结束：%s" % "、".join("登记冻结区新哈希" if name == "UNFREEZE" else "重启" for name in waiting))
    return 0


def cmd_control(args):
    ws = workspace_of(args)
    control = ws / "control"
    control.mkdir(exist_ok=True)
    if args.action == "pause":
        (control / "PAUSE").write_text("")
    elif args.action == "stop":
        (control / "STOP").write_text("")
    elif args.action == "resume":
        for name in ("PAUSE", "STOP"):
            (control / name).unlink(missing_ok=True)
        # A request, not a write of the state: the daemon returns from needs_human or from a pause when
        # it sees the file, and removes it. Deleting NEEDS_HUMAN.md here did nothing: the daemon never
        # looked at it.
        (control / "RESUME").write_text("")
        print("已继续。守护进程每 5 秒检查一次；如果它停在「需要人工处理」，会回到中断前的阶段。")
    elif args.action == "unfreeze":
        # A request, not a write: the daemon overwrites the state file every few seconds from memory,
        # so hashes written here while it runs would be lost, and it would refuse its next start.
        changed = frozen_mismatch(ws)
        (control / "UNFREEZE").write_text("")
        print("已登记。守护进程会在没有模型任务运行时登记冻结区的新哈希并重启" +
              ("（变化的文件：%s）" % "、".join(changed) if changed else "（当前没有不一致的文件）"))
    elif args.action == "restart":
        (control / "RESTART").write_text("")
        print("已登记。守护进程会在没有模型任务运行时自行重启，回放不受影响。")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--repo", default=str(HERE.parent.parent))
    init.add_argument("--skip-wsl", action="store_true")
    sub.add_parser("daemon")
    sub.add_parser("status")
    test = sub.add_parser("test")
    test.add_argument("candidate")
    gate = sub.add_parser("gate")
    gate.add_argument("candidate")
    smoke = sub.add_parser("smoke")
    smoke.add_argument("candidate")
    smoke.add_argument("workload")
    control = sub.add_parser("control")
    control.add_argument("action", choices=["pause", "resume", "stop", "unfreeze", "restart"])
    args = parser.parse_args()
    if args.command == "control":
        return cmd_control(args)
    return {"init": cmd_init, "daemon": cmd_daemon, "status": cmd_status, "test": cmd_test, "gate": cmd_gate, "smoke": cmd_smoke}[args.command](args)


if __name__ == "__main__":
    sys.exit(main() or 0)
