#!/usr/bin/env bash
set -euo pipefail

exec python3 - "$@" <<'PY'
import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import signal
import sys
import time


PID_DIRS = (
    Path("/tmp/dynamo-pids"),
)
SERVICE = re.compile(r"frontend|central|worker[0-9]+")
WORKER_CHILD = re.compile(r"(?:VLLM::)?(?:EngineCore|DPCoordinator|Worker)(?:_[A-Za-z0-9]+)*")


@dataclass(frozen=True)
class Process:
    pid: int
    pgid: int
    sid: int
    state: str
    start_ticks: int

    @property
    def identity(self):
        return self.pid, self.start_ticks


def read_process(pid):
    try:
        data = (Path("/proc") / str(pid) / "stat").read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = data.rpartition(")")[2].split()
    return Process(pid, int(fields[2]), int(fields[3]), fields[0], int(fields[19]))


def live_group(pgid):
    members = []
    for entry in Path("/proc").iterdir():
        if entry.name.isascii() and entry.name.isdecimal():
            proc = read_process(int(entry.name))
            if proc and proc.pgid == pgid and proc.state not in ("Z", "X"):
                members.append(proc)
    return members


def process_details(pid):
    proc = Path("/proc") / str(pid)
    argv = [os.fsdecode(arg) for arg in (proc / "cmdline").read_bytes().split(b"\0") if arg]
    env = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0")
               if b"=" in item)
    return argv, env


def verify_group(pid, name, members, pidfile_mtime, boot_time, ticks_per_second):
    if pid in (os.getpgrp(), os.getsid(0)) or any(p.sid != pid for p in members):
        raise ValueError("PID file does not identify an independent service session")
    leader = next((p for p in members if p.pid == pid), None)
    if leader is not None:
        argv, env = process_details(pid)
        if name == "central":
            # Console entry point: exec tfs12-central, normally with a Python shebang.
            matches_command = bool(argv) and (
                Path(argv[0]).name == "tfs12-central"
                or (Path(argv[0]).name.startswith("python") and len(argv) > 1
                    and Path(argv[1]).name == "tfs12-central")
            )
        else:
            module = "dynamo.frontend" if name == "frontend" else "dynamo.vllm"
            has_module = any(argv[i:i + 2] == ["-m", module] for i in range(len(argv)))
            matches_command = bool(argv) and Path(argv[0]).name.startswith("python") and has_module
        if (not matches_command
                or env.get(b"DYNAMO_ROLE", name.encode()) != name.encode()):
            raise ValueError(f"PID {pid} does not match {name}: {argv}")
        started = boot_time + leader.start_ticks / ticks_per_second
        if started > pidfile_mtime + 2:
            raise ValueError(f"PID {pid} started after its PID file was written")
        return

    # A leader may already have been killed through npu-smi. Check the surviving session.
    anchor = False
    for member in members:
        argv, env = process_details(member.pid)
        role = env.get(b"DYNAMO_ROLE")
        if role == name.encode():
            anchor = True
            continue
        if role is not None or name in ("frontend", "central"):
            raise ValueError(f"Cannot attribute orphan PID {member.pid} to {name}")
        title = argv[0].strip() if argv else ""
        if WORKER_CHILD.fullmatch(title):
            anchor = True
        elif any(arg.startswith("from multiprocessing.resource_tracker import main") for arg in argv):
            anchor |= bool(env.get(b"ASCEND_RT_VISIBLE_DEVICES"))
        elif (len(argv) == 3 and Path(argv[0]).name.startswith("python")
              and argv[1] == "-c"
              and argv[2].startswith("from multiprocessing.forkserver import main;")):
            pass  # Known helper; still require an identifiable worker in this session.
        elif not any(arg.startswith("from multiprocessing.spawn import spawn_main") for arg in argv):
            raise ValueError(f"Unknown process in orphan group {pid}: PID {member.pid} {argv}")
    if not anchor:
        raise ValueError(f"Orphan group {pid} has no identifiable {name} process")


def wait_for_group(pid, members, timeout):
    end = time.monotonic() + timeout
    while True:
        current = live_group(pid)
        if not current:
            return current
        previous = {p.identity for p in members}
        if not previous.intersection(p.identity for p in current):
            raise ValueError(f"Group {pid} changed identity while stopping")
        if time.monotonic() >= end:
            return current
        members = current
        time.sleep(0.25)


def send_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def stop(path, args, boot_time, ticks_per_second):
    name = path.stem
    with path.open(encoding="ascii") as stream:
        value = stream.read(128).strip()
        original = os.fstat(stream.fileno())
    if not re.fullmatch(r"[1-9][0-9]{0,9}", value) or int(value) <= 1:
        raise ValueError(f"Invalid PID in {path}: {value!r}")
    pid = int(value)
    leader = read_process(pid)
    if leader and leader.state not in ("Z", "X") and (leader.pgid != pid or leader.sid != pid):
        raise ValueError(f"PID {pid} is alive outside its expected service session")
    members = live_group(pid)
    if members:
        verify_group(pid, name, members, original.st_mtime, boot_time, ticks_per_second)
        print(f"{name}: PGID={pid} PIDs={','.join(str(p.pid) for p in members)} ({path})", flush=True)
        if args.dry_run:
            return
        send_group(pid, signal.SIGTERM)
        remaining = wait_for_group(pid, members, args.timeout)
        if remaining:
            print(f"{name}: SIGTERM timed out, sending SIGKILL to PGID={pid}", flush=True)
            send_group(pid, signal.SIGKILL)
            remaining = wait_for_group(pid, remaining, 3)
        if remaining:
            raise RuntimeError(f"Live processes remain: {[p.pid for p in remaining]}")
        print(f"{name}: stopped", flush=True)
    else:
        print(f"{name}: no live group for PID={pid} ({path})", flush=True)
    if not args.dry_run:
        try:
            current = path.stat()
            if os.path.samestat(original, current) and original.st_mtime_ns == current.st_mtime_ns:
                path.unlink()
        except FileNotFoundError:
            pass


def main():
    parser = argparse.ArgumentParser(description="Stop the Dynamo frontend, recorded workers and TFS central in this container.")
    parser.add_argument("target", nargs="?", default="all", help="all, frontend, central or worker<N>")
    parser.add_argument("--pid-dir", type=Path, action="append",
                        help="PID directory to use. Defaults to both project PID directories.")
    parser.add_argument("--timeout", type=int, default=10, help="Seconds to wait after SIGTERM")
    parser.add_argument("--dry-run", action="store_true", help="Show verified targets without stopping them")
    args = parser.parse_args()
    if (args.target != "all" and not SERVICE.fullmatch(args.target)) or args.timeout < 0:
        parser.error("Expected all, frontend, central or worker<N> and a nonnegative timeout")
    directories = dict.fromkeys(p.resolve() for p in (args.pid_dir or PID_DIRS))
    files = [path for directory in directories for path in directory.glob("*.pid")
             if SERVICE.fullmatch(path.stem) and (args.target == "all" or path.stem == args.target)]
    # Keep central available while workers shut down and release their admission state.
    files.sort(key=lambda p: (0, 0) if p.stem == "frontend" else
               (2, 0) if p.stem == "central" else (1, int(p.stem.removeprefix("worker"))))
    if not files:
        print(f"No {args.target} PID files in: {', '.join(map(str, directories))}", file=sys.stderr)
        return 1
    with Path("/proc/stat").open() as stream:
        boot_time = next(int(line.split()[1]) for line in stream if line.startswith("btime "))
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    failed = False
    for path in files:
        try:
            stop(path, args, boot_time, ticks_per_second)
        except (OSError, ValueError, RuntimeError) as exc:
            failed = True
            print(f"{path.stem}: {exc}", file=sys.stderr, flush=True)
    return int(failed)


sys.exit(main())
PY
