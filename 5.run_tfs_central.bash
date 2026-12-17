#!/usr/bin/env bash
# tfs-launch-switch-20261116-v1
__launch_tfs_mode=on
__launch_alpha="${DYN_WAITING_SCORE_FACTOR:-0.1}"
__launch_central_args=()
launch_idle_bypass=off
while (($#)); do
    case "$1" in
        --idle-bypass|--idle-bypass=*)
            if [[ "$1" == --idle-bypass ]]; then
                (( $# >= 2 )) || { echo "--idle-bypass requires off for this build" >&2; exit 2; }
                launch_idle_bypass="$2"; shift 2
            else
                launch_idle_bypass="${1#*=}"; shift
            fi
            case "$launch_idle_bypass" in
                off) ;;
                *) echo "--idle-bypass requires off for this build" >&2; exit 2 ;;
            esac ;;
        --alpha)
            if (($# < 2)); then echo "--alpha requires a value" >&2; exit 2; fi
            __launch_alpha="$2"; shift 2 ;;
        --alpha=*) __launch_alpha="${1#*=}"; shift ;;
        --dev) __launch_central_args+=(--dev); shift ;;
        --tfs)
            if (($# < 2)); then echo '--tfs requires on or off' >&2; exit 2; fi
            __launch_tfs_mode="$2"; shift 2 ;;
        --tfs=*) __launch_tfs_mode="${1#*=}"; shift ;;
        -h|--help) echo "Usage: bash ${BASH_SOURCE[0]} [--tfs on|off] [--idle-bypass off] [--alpha 0..1] [--dev] (defaults: on, alpha=0.1)"; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
case "$__launch_tfs_mode" in on|off) ;; *) echo '--tfs requires on or off' >&2; exit 2 ;; esac
python3 - "$__launch_alpha" <<'PYALPHA'
import math, sys
try:
    alpha = float(sys.argv[1])
    assert math.isfinite(alpha) and 0 <= alpha <= 1
except (ValueError, AssertionError):
    sys.exit("--alpha must be a finite number in [0,1]")
PYALPHA
if [[ $? != 0 ]]; then exit 2; fi

if [[ "$__launch_tfs_mode" == off ]]; then
    echo '[LAUNCH] TFS=off: central not started; existing processes are not stopped'
    exit 0
fi

# TFS-12 central admission service
# Start before the TFS frontend so it can connect to the native ingress
# control endpoint on 127.0.0.1:28766.

export GLOO_SOCKET_IFNAME="${GLOO_SOCKET_IFNAME:?Set GLOO_SOCKET_IFNAME to a local interface}"

# Runtime and paths inside the A2 container
DEV=$(cd "$(dirname -- "${BASH_SOURCE[0]}")" && pwd) || exit 1
cd "$DEV" || exit 1
export MODEL="${MODEL:-/home/LLM_Weight/MiniMax-M2.5-w8a8-QuaRot-l16}"
DYN_STAGE="${DYN_STAGE:-$DEV/.build/stage}"
DYN_COMPONENTS="${DYN_COMPONENTS:-$DEV/.build/dynamo/components/src}"
if [[ ! -f "$DYN_STAGE/dynamo/_core.abi3.so" || ! -f "$DYN_COMPONENTS/dynamo/vllm/tfs_metadata.py" ]]; then
    echo 'Check DYN_STAGE and DYN_COMPONENTS. See dynamo/README.md.' >&2
    exit 2
fi

# pin vllm version for vllm_ascend compatibility (avoids 'dev' version parse error)
export VLLM_VERSION=0.20.2
export HEAD_NODE_IP="${HEAD_NODE_IP:?Set HEAD_NODE_IP to the host IPv4 address}"
export NATS_SERVER="nats://${HEAD_NODE_IP}:4222"
export ETCD_ENDPOINTS="${HEAD_NODE_IP}:2379"

mkdir -p /tmp/dynamo-pids /tmp/dynamo-logs

export CONFIG="$DEV/runtime/configs/tfs12.example.json"

export RUN_DIR="/tmp/dynamo-run"
export DYN_TIER_PROFILE_TOKEN="${DYN_TIER_PROFILE_TOKEN:?Set the same token on central and frontend}"

mkdir -p "$RUN_DIR"

export DYN_DISCOVERY_BACKEND="etcd"
export DYN_EVENT_PLANE="zmq"
export DYN_REQUEST_PLANE_CODEC="msgpack"

# Native Dynamo ingress and the worker plugin
export PYTHONPATH="$DEV/runtime:$DYN_STAGE:$DYN_COMPONENTS:${PYTHONPATH:-}"
export DYN_NAMESPACE="${DYN_NAMESPACE:-tfs_native_20261116}"
unset DYN_NAMESPACE_PREFIX DYN_NAMESPACE_WORKER_SUFFIX
unset OD_TP_EVENT_TEST_SUPPRESS_RANK DYN_TFS_ADMISSION_INSTANCE_ID DYN_TFS_ADMISSION_LEDGER_EPOCH
unset DYN_TFS_NATIVE_INGRESS DYN_TFS_INGRESS_URL
unset DYN_TIER_PROFILE_URL DYN_TIER_PROFILE_SOURCE DYN_WAITING_SCORE_FACTOR DYN_WAITING_SCORE_READY
export TFS_NATIVE_INGRESS=1

# tfs-launch-switch-20261116-v1
echo "[LAUNCH] central TFS=on alpha=$__launch_alpha options=${__launch_central_args[*]:-normal}"

if [[ -n "$launch_idle_bypass" && "$__launch_tfs_mode" == on ]]; then
    cfg=$(python3 "$(dirname -- "${BASH_SOURCE[0]}")/idle_bypass_launch.py" config "$CONFIG" "$launch_idle_bypass") || exit 1
    export CONFIG="$cfg"
    echo "[LAUNCH] idle_bypass=$launch_idle_bypass config=$cfg"
fi

setsid bash -c '
echo $$ > /tmp/dynamo-pids/central.pid

exec tfs12-central "$@" \
    --config "$CONFIG" \
    --tokenizer "$MODEL" \
    --upstream http://127.0.0.1:8000 \
    --admission-endpoint dyn://tfs12.ledger.control \
    --event-log "$RUN_DIR/central.jsonl" \
    --ready-file "$RUN_DIR/admission.json" \
    --score-ready /tmp/dynamo_score.json
' tfs-central --alpha "$__launch_alpha" "${__launch_central_args[@]}" 2>&1 | tee -a /tmp/dynamo-logs/central.log &
