"""Read V2.3 per-batch counters for one replay."""
import json
from pathlib import Path
import sys


out = Path(sys.argv[1]) / "replay"
summary = json.loads((out / "summary.json").read_bytes())
run = summary["run_id"]
for worker in range(4):
    steps = short_batches = short_admitted = aging_picks = aging_updates = 0
    with Path(f"/tmp/tfs_read_{worker}.log").open("rb") as stream:
        for line in stream:
            if run.encode() not in line or b"prefill_pairing_step" not in line:
                continue
            row = json.loads(line)
            if row.get("event") != "prefill_pairing_step" or row.get("run_id") != run:
                continue
            if row.get("pairing_version") != "v2.3":
                raise SystemExit(f"worker{worker}: unexpected version {row.get('pairing_version')!r}")
            steps += 1
            short_batches += row["short_batch"]
            short_admitted += row["short_admitted"]
            aging_picks += row["aging_picks"]
            aging_updates += row["aging_updates"]
    if not steps:
        raise SystemExit(f"worker{worker}: no V2.3 events for {run}")
    print(f"worker{worker}: steps={steps} short_batches={short_batches} "
          f"short_requests={short_admitted} aging_picks={aging_picks} aging_updates={aging_updates}")
all_requests = summary["groups"]["ALL"]
print(f"{run}: completed={all_requests['succeeded']}/{summary['original_planned_count']}")
