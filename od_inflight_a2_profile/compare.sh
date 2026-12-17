#!/usr/bin/env bash
set -euo pipefail
pkg=$(cd "$(dirname "$0")" && pwd)
bench=benchmark_tools_20261116/benchmark.py
mode=inflight
if [[ "${1:-}" == "--original" ]]; then
  mode=original
  shift
fi
out=$(mktemp -d "$PWD/benchmark_tools_20261116/results/od_${mode}_XXXXXX")
echo "COMPARE=$out"
python3 -u "$bench" replay "$@" --label "${mode}_fcfs" --output "$out/fcfs"
python3 "$pkg/verify.py" "$out/fcfs" fcfs
python3 -u "$bench" replay "$@" --prefill-pairing v2.5.0 --label "${mode}_v250" --output "$out/v250"
python3 "$pkg/verify.py" "$out/v250" v2.5.0 --mode "$mode"
echo "COMPARE=$out"
