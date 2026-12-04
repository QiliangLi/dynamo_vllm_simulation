"""Build the ordinary TFS storage hints in planned arrival order, using server code."""
import json
from pathlib import Path
import sys

from sim.stack.read_admission import FrozenAdmission
from sim.stack.tier_profile import build_tier_profile


def main(trace, config, output):
    config = json.loads(config.read_bytes())
    rows = [json.loads(line) for line in trace.read_bytes().splitlines()]
    controller = FrozenAdmission(config["admission"])
    block_size = config["block_size"]
    labels = {}
    for row in sorted(rows, key=lambda r: r["arrival_s"]):
        rid, arrival = row["id"], row["arrival_s"]
        snapshot = dict(version=1, request_id=rid, prompt_tokens=len(row["prompt_token_ids"]),
                        block_size=block_size, disk_blocks=row["remote_prefix_tokens"] // block_size)
        profile = build_tier_profile(snapshot, config, rid, arrival)
        controller.on_arrivals([profile], arrival)
        labels[rid] = dict(**controller.hints[rid], pressure_Bps=profile.pressure_Bps,
                           threshold_Bps=controller.theta, model_sha256=profile.model_sha256)
    output.write_text(json.dumps(labels, indent=2) + "\n")
    print(f"TFS markers: {sum(v['is_heavy_read'] for v in labels.values())}/{len(labels)}", flush=True)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
