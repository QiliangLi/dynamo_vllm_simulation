#!/usr/bin/env bash
# Run from drt_dev. Pass the same arguments as benchmark.py replay except --output.
set -euo pipefail
pkg=$(cd "$(dirname "$0")" && pwd)
bench=benchmark_tools_20261116/benchmark.py
if [[ ! -f "$bench" || $# == 0 ]]; then
    echo "From drt_dev: bash $0 --seed /path/to/replay_seed.json [replay options]" >&2
    exit 2
fi
for arg in "$@"; do
    if [[ "$arg" == --output || "$arg" == --output=* ]]; then
        echo "Omit --output. The replay will use CAPTURE/run." >&2
        exit 2
    fi
done
read -r -a workers <<< "${OD_PROFILE_WORKERS:-0 1 2 3}"
mkdir -p temp/worker_trace
cap=$(mktemp -d "$PWD/temp/worker_trace/od_profile_XXXXXXXX")
echo "CAPTURE=$cap"
python3 "$pkg/timeline.py" start "$cap" --workers "${workers[@]}"
stop_capture() {
    python3 "$pkg/timeline.py" stop "$cap"
}
trap stop_capture EXIT
python3 -u "$bench" replay "$@" --output "$cap/run"
trap - EXIT
stop_capture
echo "CAPTURE=$cap"
