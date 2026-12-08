#!/usr/bin/env bash
# Run one version against a frozen prefill trace on the four-worker CPU stack.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "Usage: bash scripts/prefill_pairing/run.sh VERSION TRACE.jsonl[.gz] NEW_OUTPUT_DIR" >&2
    exit 2
fi
version=$1
case "$version" in
    v0|v1|v2|v2.2.1|v2.2.2|v2.3|v2.4.1|v2.5.0) ;;
    *) echo "Unknown prefill pairing version: $version" >&2; exit 2 ;;
esac
here=$(cd "$(dirname "$0")" && pwd)
dv=$(cd "$here/../../dynamo_vllm_cpu_sim" && pwd)
py=${DV_PYTHON:-$dv/.venv/bin/python}
server=$(realpath -e "${DYNAMO_PYTHON_DIR:-$HOME/.cache/dynamo-server-sim/build-1.2/python}")
upstream=$(realpath -e "${DV_UPSTREAM:-$dv/upstream}")
trace=$(realpath -e "$2")
mkdir -p "$(dirname "$3")"
mkdir "$3"
out=$(realpath "$3")
h="$out/harness"
mkdir "$h"
cp -R "$dv/scripts" "$dv/sim" "$dv/patched" "$h/"
ln -s "$upstream" "$h/upstream"
for path in configs minimax_prefill source-fingerprints.json; do ln -s "$dv/$path" "$h/$path"; done
"$py" "$h/scripts/apply_ascend_patch.py"
patch --batch --fuzz=0 -s -d "$h" -p1 < "$here/runtime.patch"
stack="$h/sim/stack"
cp "$here/minimax_prefill_batch.py" "$h/sim/timing_models/"
cp "$here/slot_audit.py" "$stack/"
export SIM_PAIRING_VERSION="$version" SIM_PAIRING_AUDIT=0 SIM_PREFILL_SHORT_BATCH=0
export SIM_PREFILL_ANCHOR=oldest-heavy SIM_HEAVY_THRESHOLD=queue-p75-floor SIM_PREFILL_HINT_PROFILE=recompute
case "$version" in
    v0|v1) cp "$here/$version/"*.py "$stack/" ;;
    *) cp "$here/v2/"*.py "$here/minimal_pairing.py" "$stack/" ;;
esac
if [[ $version != v0 ]]; then cp "$here/hint_profile.py" "$stack/"; fi
case "$version" in
    v2.2.1) export SIM_PREFILL_LIGHT_ORDER=fit-strict-once ;;
    v2.2.2) export SIM_PREFILL_LIGHT_ORDER=fit-strict ;;
    v2.3|v2.4.1) export SIM_PREFILL_LIGHT_ORDER=fit-strict-aging SIM_PREFILL_SHORT_BATCH=1 ;;
    v2.5.0) export SIM_PREFILL_LIGHT_ORDER=fit-strict-fcfs SIM_PREFILL_SHORT_BATCH=1 ;;
esac
case "$version" in v2.2.*|v2.3|v2.4.1|v2.5.0) cp "$here/v22/pairing_v2.py" "$stack/";; esac
if [[ $trace == *.gz ]]; then
    gzip -dc "$trace" > "$out/trace.jsonl"
    trace="$out/trace.jsonl"
fi
export PYTHONHASHSEED=0 HF_HUB_OFFLINE=1 VLLM_PLUGINS='' TMPDIR=/tmp
export DYN_TCP_RPC_HOST=127.0.0.1 DYN_TCP_REQUEST_TIMEOUT=60 DYN_TFS_CONTROL_TIMEOUT_MS=3000
export DYN_ROUTER_QUEUE_THRESHOLD=100 SIM_REPLAY_MAX_CONNECTIONS=1024 SIM_REPLAY_HTTP_TIMEOUT_S=600
export SIM_TFS_LABELS="$out/hints.json"
cd "$h"
if [[ $version != v0 ]]; then
    PYTHONPATH="$h" "$py" "$here/tfs_labels.py" "$trace" "$here/config.json" "$SIM_TFS_LABELS"
fi
echo "$version -> $out/run"
"$py" scripts/run_tfs_stack.py --config "$here/config.json" --trace "$trace" \
    --workers 4 --mode immediate --no-idle-bypass --server-dynamo "$server" --output "$out/run"
