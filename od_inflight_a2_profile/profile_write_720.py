"""Run the 720 FCFS workload with manual capture restricted to the replay phase."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dump", choices=("off", "on"), default="on")
    args = parser.parse_args()
    root = Path.cwd()
    tool = root / "benchmark_tools_20261116"
    if not (tool / "benchmark.py").is_file():
        parser.error("请在 drt_dev 目录内运行")
    sys.path.insert(0, str(tool))
    import benchmark

    base = root / "temp/worker_trace"
    base.mkdir(parents=True, exist_ok=True)
    cap = Path(tempfile.mkdtemp(prefix=f"fcfs720_put_{args.dump}_", dir=base))
    print(f"CAPTURE={cap}", flush=True)
    timeline = [sys.executable, str(Path(__file__).with_name("timeline.py"))]
    phase = benchmark.phase

    def capture_phase(out, name, *rest, **kwargs):
        if name != "replay":
            return phase(out, name, *rest, **kwargs)
        subprocess.run([*timeline, "start", str(cap)], check=True)
        try:
            return phase(out, name, *rest, **kwargs)
        finally:
            subprocess.run([*timeline, "stop", str(cap)], check=True)

    # Wrap the client entry point only in this process. No changes to the
    # reusable replay seed, HTTP payload, pacing or server configuration.
    benchmark.phase = capture_phase
    sys.argv = [str(tool / "benchmark.py"), "run", "--benchmark", "mooncake_synthetic_720_30s",
                "--prepare-concurrency", "2", "--concurrency", "720", "--force-light",
                "--replay-phase2-dump", args.dump, "--label", f"fcfs_720_put_{args.dump}"]
    benchmark.main()
    print(f"CAPTURE={cap}", flush=True)


if __name__ == "__main__":
    main()
