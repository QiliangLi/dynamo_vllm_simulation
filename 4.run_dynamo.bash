#!/usr/bin/env bash
# tfs-launch-switch-20261116-v1
__launch_tfs_mode=on
__launch_alpha="${DYN_WAITING_SCORE_FACTOR:-0.1}"
while (($#)); do
    case "$1" in
        --alpha)
            if (($# < 2)); then echo "--alpha requires a value" >&2; exit 2; fi
            __launch_alpha="$2"; shift 2 ;;
        --alpha=*) __launch_alpha="${1#*=}"; shift ;;
        --tfs)
            if (($# < 2)); then echo '--tfs requires on or off' >&2; exit 2; fi
            __launch_tfs_mode="$2"; shift 2 ;;
        --tfs=*) __launch_tfs_mode="${1#*=}"; shift ;;
        -h|--help) echo "Usage: bash ${BASH_SOURCE[0]} [--tfs on|off] [--alpha 0..1] (defaults: on, alpha=0.1)"; exit 0 ;;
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

# TFS frontend env vars (router-mode kv requires these)
export DYN_TIER_PROFILE_TOKEN="${DYN_TIER_PROFILE_TOKEN:?Set the same token on central and frontend}"
export DYN_TIER_PROFILE_SOURCE="dynamo_tier"
export DYN_WAITING_SCORE_FACTOR="$__launch_alpha"
export DYN_WAITING_SCORE_READY="/tmp/dynamo_score.json"
export DYN_DISCOVERY_BACKEND="etcd"
export DYN_EVENT_PLANE="zmq"
export DYN_REQUEST_PLANE_CODEC="msgpack"

# Native Dynamo ingress and the worker plugin
export PYTHONPATH="$DEV/runtime:$DYN_STAGE:$DYN_COMPONENTS:${PYTHONPATH:-}"
export DYN_NAMESPACE="${DYN_NAMESPACE:-tfs_native_20261116}"
unset DYN_NAMESPACE_PREFIX DYN_NAMESPACE_WORKER_SUFFIX
unset OD_TP_EVENT_TEST_SUPPRESS_RANK DYN_TFS_ADMISSION_INSTANCE_ID DYN_TFS_ADMISSION_LEDGER_EPOCH
export DYN_FRONTEND_RUNTIME_DIR="$DYN_STAGE"
export DYN_TFS_NATIVE_INGRESS=1
export DYN_TFS_STREAM_TIMEOUT_S=300
export DYN_ROUTER_QUEUE_THRESHOLD=100
export DYN_TFS_INGRESS_URL=http://127.0.0.1:28766/internal/dynamo-ingress
export DYN_TIER_PROFILE_URL=http://127.0.0.1:28766/internal/dynamo-ingress/profile
export DYN_WAITING_SCORE_READY=/tmp/dynamo_score.json
unset TFS_NATIVE_INGRESS

# tfs-launch-switch-20261116-v1

if [[ "$__launch_tfs_mode" == off ]]; then
    for __launch_key in $(compgen -e); do
        case "$__launch_key" in
            DYN_TFS_*|DYN_TIER_PROFILE_*|DYN_WAITING_SCORE_*|SIM_STACK_*|TFS_NATIVE_INGRESS)
                unset "$__launch_key" ;;
        esac
    done
else
    if [[ "${DYN_TFS_NATIVE_INGRESS:-}" != 1 || -z "${DYN_TFS_INGRESS_URL:-}" || -z "${DYN_TIER_PROFILE_URL:-}" || -z "${DYN_TIER_PROFILE_TOKEN:-}" || -z "${DYN_WAITING_SCORE_FACTOR:-}" || -z "${DYN_WAITING_SCORE_READY:-}" ]]; then
        echo 'TFS=on requires complete native ingress and waiting-score settings' >&2; exit 2
    fi
fi
echo "[LAUNCH] TFS=$__launch_tfs_mode namespace=${DYN_NAMESPACE:-default} alpha=${DYN_WAITING_SCORE_FACTOR:-disabled}"

setsid bash -c '
echo $$ > /tmp/dynamo-pids/frontend.pid
exec python -m dynamo.frontend \
    --http-port 8000 \
    --router-mode kv \
    --active-decode-blocks-threshold None \
    --active-prefill-tokens-threshold None \
    --active-prefill-tokens-threshold-frac None \
    --tokenizer fastokens
' 2>&1 | tee -a /tmp/dynamo-logs/frontend.log &
