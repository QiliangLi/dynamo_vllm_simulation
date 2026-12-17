"""Derive its effective TFS config."""
import argparse
import json
import os
from pathlib import Path
import stat
import tempfile


def config_path(source, mode):
    from tfs_runtime.config import validate

    data = json.loads(source.read_text())
    data["admission"]["idle_bypass"] = mode == "on"
    # Both explicit A/B arms use the same layerwise reference model. Serial
    # with one startup preserves the old bulk read-plus-compute formula.
    if data.get("kv_transfer_mode", "bulk") == "bulk":
        data["kv_transfer_mode"] = "layer_serial"
        data.setdefault("layerwise", {})["startup"] = "once"
        data["storage"].update(bandwidth_policy="max_min_fair",
                               max_min_read_representation="grouped")
    validate(data)
    dest = source.with_name(f"{source.stem}.idle-{mode}.json")
    with tempfile.NamedTemporaryFile("w", dir=source.parent, delete=False) as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.chmod(f.name, stat.S_IMODE(source.stat().st_mode))
    os.replace(f.name, dest)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    config = sub.add_parser("config")
    config.add_argument("source", type=Path)
    config.add_argument("mode", choices=("on", "off"))
    args = parser.parse_args()
    print(config_path(args.source, args.mode))
