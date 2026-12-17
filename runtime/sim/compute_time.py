"""按真实本轮形状估算执行时间。仅替换计时，不修改 Scheduler 或 KV 分配。"""

import math


def validate_compute(compute):
    mode = compute.get("mode", "linear")
    if mode not in ("linear", "prefill_fit"):
        raise ValueError(f"unknown compute.mode: {mode}")
    if mode == "linear":
        for key in ("step_overhead_s", "prefill_token_s", "decode_token_s"):
            value = compute.get(key)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise ValueError(f"bad compute.{key}")
        if compute["prefill_token_s"] <= 0:
            raise ValueError("prefill_token_s must be positive")
    return mode


def get_compute_time_model(compute):
    from sim.timing_models.compute_models import LinearComputeTimeModel
    mode=validate_compute(compute)
    if mode == 'prefill_fit':
        from sim.timing_models.minimax_compute import MiniMaxPrefillCompute
        return MiniMaxPrefillCompute(compute)
    return LinearComputeTimeModel(compute)
