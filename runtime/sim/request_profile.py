"""只根据已到达请求的公开字段建立冻结画像；时间秒、容量字节、带宽 B/s。"""

from copy import deepcopy
from dataclasses import dataclass
import math
from sim.compute_time import validate_compute


@dataclass(frozen=True)
class RequestProfile:
    request_id: str
    arrival_s: float
    class_id: str
    prompt_tokens: int
    estimated_remote_tokens: int
    estimated_read_bytes: int
    standalone_compute_s: float
    pressure_Bps: float
    reference_service_s: float
    deadline_s: float
    compute_time_source: str | None = None
    model_sha256: str | None = None


def normalize_config(config):
    """补齐旧配置的显式默认值，并在创建真实引擎前校验实验参数。"""
    c = deepcopy(config)
    if c.get('policy', 'fcfs') != 'fcfs' or c.get('request_ordering', 'fcfs') != 'fcfs':
        raise ValueError("V2.5.0 requires native FCFS waiting queues")
    c['request_ordering'] = 'fcfs'
    if "cache_model" in c and c["cache_model"] != "first_seen":
        raise ValueError("cache_model only supports first_seen")
    if c.get("cache_model") == "first_seen" and c.get("enable_prefix_caching",False):
        raise ValueError("first_seen requires enable_prefix_caching=false")
    c["storage"].setdefault("bandwidth_policy", "active_split")
    c["storage"].setdefault("shared_link_Bps", None)
    nominal = c["storage"]["disks"] * c["storage"]["disk_Bps"]
    link = c["storage"]["shared_link_Bps"]
    # Scalar admission reference only; never used as a pooled storage resource.
    reference = nominal if link is None else link
    a = {"mode": "immediate", "quantile": 0.75,
         "reference_bandwidth_Bps": reference,
         "release_on": "first_token", "aging_enabled": True,
         "aging_wait_s": 0.5, "aging_cooldown_s": 0.05, "feedback_delay_s": 0.0,
         "placement": "gateway", "classification": "dynamic",
         "retry_interval_wall_s": 0.002, "rpc_transport": "dynamo", "rpc_timeout_wall_s": 5.0,
         "idle_bypass": False}
    a.update(c.get("admission", {}))
    a.setdefault("dev_mode", False)
    if type(a["dev_mode"]) is not bool:
        raise ValueError("admission.dev_mode must be boolean")
    a.setdefault('profile_source', 'trace')
    if a['profile_source'] not in ('trace', 'dynamo_tier'):
        raise ValueError('unknown admission.profile_source')
    if a['profile_source'] == 'dynamo_tier' and (
            a['placement'] != 'scheduler' or c.get('router_mode') != 'kv'
            or c.get('cache_model') == 'first_seen'):
        raise ValueError('Dynamo tier profiles require kv router, scheduler admission and a real shared-pool lookup; first_seen request binding is unsupported')
    if a['rpc_transport'] not in ('dynamo','tcp','unix'):
        raise ValueError('admission.rpc_transport must be dynamo, tcp or unix')
    if (type(a['rpc_timeout_wall_s']) not in (int,float)
            or not math.isfinite(a['rpc_timeout_wall_s']) or a['rpc_timeout_wall_s'] <= 0):
        raise ValueError('admission.rpc_timeout_wall_s must be finite and positive')
    if a["mode"] != "tfs":
        raise ValueError("TFS ingress requires admission.mode=tfs")
    if a["release_on"] not in ("first_token", "load_done"):
        raise ValueError("release_on must be first_token or load_done")
    if a["placement"] not in ("gateway", "scheduler") or a["classification"] not in ("dynamic", "arrival"):
        raise ValueError("invalid admission placement or classification")
    if (not isinstance(a["retry_interval_wall_s"], (int, float))
            or not math.isfinite(a["retry_interval_wall_s"]) or a["retry_interval_wall_s"] < 0):
        raise ValueError("retry_interval_wall_s must be finite and nonnegative")
    if a["placement"] == "scheduler":
        if (a["classification"] != "arrival" or a["mode"] != "tfs"
                or a["release_on"] != "first_token" or a["aging_enabled"]):
            raise ValueError("scheduler admission v1 requires tfs/arrival/first_token/aging off")
        if c.get("scheduler", "upstream") != "upstream":
            raise ValueError("scheduler admission v1 supports the pinned upstream scheduler only")
    if type(a['idle_bypass']) is not bool:
        raise ValueError('admission.idle_bypass must be boolean')
    if a['idle_bypass']:
        raise ValueError("V2.5.0 requires idle_bypass off")
    for name in ("quantile", "reference_bandwidth_Bps", "aging_wait_s",
                 "aging_cooldown_s", "feedback_delay_s"):
        if not isinstance(a[name], (int, float)) or not math.isfinite(a[name]):
            raise ValueError(f"admission.{name} must be finite")
    if not 0 <= a["quantile"] <= 1 or a["reference_bandwidth_Bps"] <= 0:
        raise ValueError("bad quantile or reference bandwidth")
    if min(a["aging_wait_s"], a["aging_cooldown_s"], a["feedback_delay_s"]) < 0:
        raise ValueError("negative admission time")
    if not isinstance(a["aging_enabled"], bool):
        raise ValueError("aging_enabled must be boolean")
    if a["aging_enabled"] and a["aging_cooldown_s"] <= 0:
        raise ValueError("enabled aging needs positive cooldown")
    profile_mode = "prefill_fit_reference_v1" if c["compute"].get("mode") == "prefill_fit" else "linear_reference_v2"
    p = {"mode": profile_mode, "profile_token_budget": 8192,
         "slo_multiplier": 4.0}
    p.update(c.get("request_profile", {}))
    if p["mode"] != profile_mode:
        raise ValueError("request_profile.mode must match compute.mode")
    if (not isinstance(p["profile_token_budget"], int)
            or isinstance(p["profile_token_budget"], bool)
            or p["profile_token_budget"] <= 0):
        raise ValueError("profile_token_budget must be a positive integer")
    if not math.isfinite(p["slo_multiplier"]) or p["slo_multiplier"] <= 0:
        raise ValueError("slo_multiplier must be positive and finite")
    for name in ("workers", "block_size", "num_blocks", "max_model_len",
                 "max_num_seqs", "max_num_batched_tokens"):
        if not isinstance(c[name], int) or isinstance(c[name], bool) or c[name] <= 0:
            raise ValueError(f"{name} must be a positive integer")
    validate_compute(c["compute"])
    from sim.stack.layerwise import layer_spec
    layer_spec(c)
    for name in ("disks", "paths_per_disk", "disk_Bps",
                 "path_Bps", "kv_bytes_per_token"):
        if not math.isfinite(c["storage"][name]) or c["storage"][name] <= 0:
            raise ValueError(f"bad storage.{name}")
    if link is not None and (not math.isfinite(link) or link <= 0):
        raise ValueError("storage.shared_link_Bps must be positive or null")
    if (not math.isfinite(c["storage"]["read_latency_s"])
            or c["storage"]["read_latency_s"] < 0):
        raise ValueError("bad read_latency_s")
    c["admission"], c["request_profile"] = a, p
    from sim.stack.routing_accounting import normalize as normalize_routing_accounting
    normalize_routing_accounting(c)
    return c
