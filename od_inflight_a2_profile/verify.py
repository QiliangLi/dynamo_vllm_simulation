"""Check replay completion and the A2 feedback path for this run only."""

import argparse
import json
from pathlib import Path


def verify(folder, policy, logs=Path("/tmp"), mode="inflight"):
    summary = json.loads((folder / "replay/summary.json").read_bytes())
    run = summary["run_id"]
    ok = summary["groups"]["ALL"]["succeeded"]
    n = summary["original_planned_count"]
    print(f'{policy} trace={summary["trace_id"]} run={run} completed={ok}/{n}')
    if not n or ok != n or summary["status"] != "complete":
        raise SystemExit("Incomplete replay. See replay/summary.md.")
    if policy == "fcfs":
        return
    total_bytes = 0
    for w in range(4):
        steps = reads = 0
        with (logs / f"tfs_read_{w}.log").open("rb") as f:
            for line in f:
                if run.encode() not in line or b"prefill_pairing_step" not in line:
                    continue
                row = json.loads(line)
                if row.get("event") != "prefill_pairing_step" or row.get("run_id") != run:
                    continue
                if row["pairing_version"] != policy or row.get("fixed_Bps") is not None:
                    raise SystemExit(f"w{w} unexpected version or fixed budget")
                steps += 1
                reads += row["demand_Bps"] > 0
                total_bytes += row["read_bytes"]
        if not steps:
            raise SystemExit(f"w{w} missing scheduling records")
        ranks = set()
        if reads and mode == "inflight":
            marker = f"[OD_INFLIGHT] GET_OK run={run} worker={w} rank=".encode()
            with (logs / "dynamo-logs" / f"worker{w}.log").open("rb") as f:
                for line in f:
                    if marker in line:
                        ranks.add(int(line.partition(marker)[2][:1]))
                        if ranks == {0, 1}:
                            break
            if ranks != {0, 1}:
                raise SystemExit(f"w{w} missing inflight GET confirmation, ranks={sorted(ranks)}")
        print(f"w{w} steps={steps} read_steps={reads} GET ranks={sorted(ranks)}")
    if not total_bytes:
        raise SystemExit("No reads scheduled. Check OD hits and prepare --reindex-od-hits.")
    print(f"Scheduled KV {total_bytes / 1e9:.2f} GB. Policy confirmed. GET check={mode == 'inflight'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("policy", choices=["fcfs", "v2.5.0"])
    parser.add_argument("--mode", choices=["original", "inflight"], default="inflight")
    args = parser.parse_args()
    verify(args.folder, args.policy, mode=args.mode)
