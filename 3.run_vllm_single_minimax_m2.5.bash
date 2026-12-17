#!/usr/bin/env bash
# tfs-launch-switch-20261116-v1
__launch_tfs_mode=on
launch_idle_bypass=off
export launch_batch_size=8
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
        --batch-size|--bs|--batch-size=*|--bs=*)
            if [[ "$1" == *=* ]]; then
                launch_batch_size="${1#*=}"; shift
            else
                launch_batch_size="${2:-}"; shift
                if (($#)); then shift; fi
            fi
            if ! [[ "$launch_batch_size" =~ ^[1-9][0-9]*$ ]]; then
                echo "--batch-size requires a positive integer" >&2; exit 2
            fi ;;
        --tfs)
            if (($# < 2)); then echo '--tfs requires on or off' >&2; exit 2; fi
            __launch_tfs_mode="$2"; shift 2 ;;
        --tfs=*) __launch_tfs_mode="${1#*=}"; shift ;;
        -h|--help) echo "Usage: bash ${BASH_SOURCE[0]} [--tfs on|off] [--batch-size N (default 8)] [--idle-bypass off] (default: on)"; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
case "$__launch_tfs_mode" in on|off) ;; *) echo '--tfs requires on or off' >&2; exit 2 ;; esac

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

# rdma requirement
export LD_LIBRARY_PATH="${NIDS_LIB_DIR:?Set NIDS_LIB_DIR to the librdma directory}:${LD_LIBRARY_PATH:-}"
export PYTHONPATH="${NIDS_PYBIND_DIR:-/workspace/nids_product_pybind/build}:${PYTHONPATH:-}"
export RDMA_KV_ENDPOINT_CONFIG="${RDMA_CONFIG_DIR:-$DEV/test_config}/config3/rdma_endpoint.cfg"
export RDMA_KV_CONFIG="${RDMA_CONFIG_DIR:-$DEV/test_config}/config3/rdma_example.cfg"
# max-inflight throttled GET mode: 0=baseline, 1=sync throttled, 2=async throttled
for cfg in "$RDMA_KV_ENDPOINT_CONFIG" "$RDMA_KV_CONFIG"; do
    if [[ ! -f "$cfg" ]]; then echo "Missing site RDMA config: $cfg" >&2; exit 2; fi
done
export NIDS_GET_MODE=2
export NIDS_MAX_INFLIGHT=1024
# per-chunk IO timing collection (1=enable)
export NIDS_IO_TIMING_ENABLE=0
export NIDS_IO_TIMING_DIR=$DEV/temp/io_debug/8866
export NIDS_IO_DEBUG_LOG=$DEV/temp/io_debug/io_debug_8866.log
export NIDS_PROFILE_MARKS=0
export VLLM_TIMING_PROBE=0
export LAYER_TIMINGS_DIR=/tmp/layer_timings

export KV_QOS_SIDE=A

export HCCL_OP_EXPANSION_MODE="AIV"


# torch npu
export ASCEND_RT_VISIBLE_DEVICES=6,7
export TASK_QUEUE_ENABLE=1

mkdir -p /tmp/dynamo-pids /tmp/dynamo-logs

export DYN_DISCOVERY_BACKEND="etcd"
export DYN_EVENT_PLANE="zmq"
export DYN_REQUEST_PLANE_CODEC="msgpack"
export DYN_SYSTEM_PORT="${DYN_SYSTEM_PORT:-18203}"
export OD_INFLIGHT_ADAPT="${OD_INFLIGHT_ADAPT:-paired}"
export DYN_TFS_FEEDBACK_DIR="$DEV/temp/pairing_feedback"
export OD_LAYER_SUBMIT_BATCH_SIZE=1
export DYN_TFS_CONFIG="$DEV/runtime/configs/tfs12.example.json"
export DYN_TFS_WORKER_INDEX=3
export DYN_TFS_READ_LOG="/tmp/tfs_read_3.log"
export VLLM_PLUGINS="tfs12,ascend"

# Native Dynamo ingress and the worker plugin
export PYTHONPATH="$DEV/runtime:$DYN_STAGE:$DYN_COMPONENTS:${PYTHONPATH:-}"
export DYN_NAMESPACE="${DYN_NAMESPACE:-tfs_native_20261116}"
unset DYN_NAMESPACE_PREFIX DYN_NAMESPACE_WORKER_SUFFIX
unset OD_TP_EVENT_TEST_SUPPRESS_RANK DYN_TFS_ADMISSION_INSTANCE_ID DYN_TFS_ADMISSION_LEDGER_EPOCH
unset DYN_TFS_NATIVE_INGRESS DYN_TFS_INGRESS_URL
unset DYN_TIER_PROFILE_URL DYN_TIER_PROFILE_SOURCE DYN_WAITING_SCORE_FACTOR DYN_WAITING_SCORE_READY
unset TFS_NATIVE_INGRESS DYN_TIER_PROFILE_TOKEN
export DYN_TFS_ADMISSION_ENDPOINT=dyn://tfs12.ledger.control
export DYN_TFS_SCORE_READY=/tmp/dynamo_score.json
export SIM_STACK_ROUTING_SCORE_READY="$DYN_TFS_SCORE_READY"

# tfs-launch-switch-20261116-v1

if [[ "$__launch_tfs_mode" == off ]]; then
    for __launch_key in $(compgen -e); do
        case "$__launch_key" in
            DYN_TFS_*|DYN_TIER_PROFILE_*|DYN_WAITING_SCORE_*|SIM_STACK_*|TFS_NATIVE_INGRESS)
                unset "$__launch_key" ;;
        esac
    done
    __launch_plugins=()
    IFS=',' read -r -a __launch_all_plugins <<< "${VLLM_PLUGINS:-ascend}"
    for __launch_plugin in "${__launch_all_plugins[@]}"; do
        if [[ -n "$__launch_plugin" && "$__launch_plugin" != tfs12 ]]; then
            __launch_plugins+=("$__launch_plugin")
        fi
    done
    export VLLM_PLUGINS="$(IFS=,; echo "${__launch_plugins[*]}")"
else
    if [[ -z "${DYN_TFS_CONFIG:-}" || ! -f "$DYN_TFS_CONFIG" || ",$VLLM_PLUGINS," != *,tfs12,* ]]; then
        echo 'TFS=on requires existing DYN_TFS_CONFIG and tfs12 plugin' >&2; exit 2
    fi
fi
echo "[LAUNCH] TFS=$__launch_tfs_mode namespace=${DYN_NAMESPACE:-default}"

if [[ -n "$launch_idle_bypass" && "$__launch_tfs_mode" == on ]]; then
    cfg=$(python3 "$(dirname -- "${BASH_SOURCE[0]}")/idle_bypass_launch.py" config "$DYN_TFS_CONFIG" "$launch_idle_bypass") || exit 1
    export DYN_TFS_CONFIG="$cfg"
    echo "[LAUNCH] idle_bypass=$launch_idle_bypass config=$cfg"
fi

export A2_KV_TRANSFER_CONFIG='{"kv_connector":"OdKvStorageConnector","kv_role":"kv_producer","kv_connector_extra_config":{"pd_listen_host":"'"$HEAD_NODE_IP"'","pd_listen_port":36000,"enable_failure_escape":false,"scheduler_host":"127.0.0.1","scheduler_port":38000}}'

setsid bash -c '
echo $$ > /tmp/dynamo-pids/worker3.pid

exec python -m dynamo.vllm \
    --model "$MODEL" \
    --served-model-name minimax \
    --trust-remote-code \
    --tensor-parallel-size 2 \
    --max-num-seqs "$launch_batch_size" \
    --seed 1024 \
    --block-size 128 \
    --max-model-len 98000 \
    --max-num-batched-tokens 49152 \
    --enforce-eager \
    --additional-config '\''{"enable_cpu_binding":true,"enable_flashcomm1":false}'\'' \
    --model-loader-extra-config '\''{"enable_multithread_load":true,"num_threads":16}'\'' \
    --kv-transfer-config "$A2_KV_TRANSFER_CONFIG" \
    --kv-events-config '\''{"enable_kv_cache_events":true,"publisher":"zmq","endpoint":"tcp://*:5560","topic":""}'\'' \
    --no-enable-prefix-caching \
    --profiler-config '\''{"profiler":"torch","torch_profiler_dir":"./vllm_profile","torch_profiler_with_stack":true,"torch_profiler_record_shapes":true,"torch_profiler_with_memory":true}'\''
' 2>&1 | tee -a /tmp/dynamo-logs/worker3.log &
