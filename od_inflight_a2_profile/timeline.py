"""Control a lightweight capture on paired A2 workers."""
import argparse
import json
import os
from pathlib import Path
import tempfile
import time


def signal_workers(ctrl, folder, workers, action):
    for worker in workers:
        start = ctrl / f"worker{worker}.start"
        if action == "stop" and (
            not start.exists() or start.read_text(encoding="utf-8").strip() != str(folder)
        ):
            continue  # A late stop must not affect another capture.
        with tempfile.NamedTemporaryFile("w", dir=ctrl, encoding="utf-8", delete=False) as tmp:
            tmp.write(f"{folder}\n")
        Path(tmp.name).replace(ctrl / f"worker{worker}.{action}")


def recorded(folder, prefix, event):
    logs = list(folder.glob(f"{prefix}-p*.jsonl"))
    if not logs:
        return False
    if len(logs) != 1:
        raise SystemExit(f"{prefix} 有多个进程的采集文件，请检查 worker 是否重启或重复启动。")
    with logs[0].open("rb") as stream:
        if event == "close":
            # Only read the tail of a potentially large JSONL file.
            offset = max(0, stream.seek(0, 2) - 4096)
            stream.seek(offset)
            if offset:
                stream.readline()  # Ignore the partial first row.
            lines = stream.readlines()
            line = lines[-1] if lines else b""
        else:
            line = stream.readline()
    return line.endswith(b"\n") and json.loads(line).get("event") == event


def wait_logs(folder, workers, event, timeout):
    deadline = time.monotonic() + timeout
    pending = [name for w in workers for name in
               (f"compute-w{w}-r0", f"get-w{w}-r0", f"get-w{w}-r1")]
    while pending:
        pending = [name for name in pending if not recorded(folder, name, event)]
        if not pending:
            return
        if time.monotonic() >= deadline:
            raise SystemExit(f"等待 {event} 超时，缺少 {', '.join(pending)}。请检查 worker 日志。")
        time.sleep(0.2)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("start", "stop", "summary"):
        cmd = commands.add_parser(action)
        cmd.add_argument("folder", type=Path)
        if action != "summary":
            cmd.add_argument("--timeout", type=float, default=30, help="等待采集进程的秒数")
        if action == "start":
            cmd.add_argument("--workers", type=int, nargs="+", default=[0, 1, 2, 3])
    args = parser.parse_args(argv)
    folder = args.folder.resolve()
    session = folder / "timeline.json"
    if args.action == "start":
        workers = sorted(set(args.workers))
        ctrl = Path(os.environ.get("WORKER_TIMELINE_CTRL") or "/tmp/od_inflight_profile_ctrl").resolve()
        ctrl.mkdir(parents=True, exist_ok=True)
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            raise SystemExit(f"请使用空的采集目录。已有数据保留在 {folder}")
        for w in workers:
            start, stop = ctrl / f"worker{w}.start", ctrl / f"worker{w}.stop"
            if start.exists() and (not stop.exists() or start.stat().st_mtime_ns > stop.stat().st_mtime_ns):
                raise SystemExit(f"worker{w} 尚有采集任务，请先停止 {start.read_text(encoding='utf-8').strip()}")
        with session.open("x", encoding="utf-8") as f:
            json.dump(dict(workers=workers, ctrl=str(ctrl)), f)
        try:
            signal_workers(ctrl, folder, workers, "start")
            wait_logs(folder, workers, "open", args.timeout)
        except (SystemExit, KeyboardInterrupt, OSError, ValueError):
            signal_workers(ctrl, folder, workers, "stop")
            raise
        print(f"READY workers={workers} capture={folder}")
        return

    if not session.is_file():
        raise SystemExit(f"找不到 {session}，请使用 start 时的采集目录。")
    meta = json.loads(session.read_bytes())
    workers = meta["workers"]
    if args.action == "stop":
        signal_workers(Path(meta["ctrl"]), folder, workers, "stop")
        wait_logs(folder, workers, "close", args.timeout)
        print(f"CLOSED workers={workers} capture={folder}")
    from profile_stats import summarize
    summarize(folder, workers)


if __name__ == "__main__":
    main()
