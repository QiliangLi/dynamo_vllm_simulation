"""Layer durations for the admission profile only."""
import math

MODES = ("bulk", "layer_serial", "layer_pipeline")


def transfer_mode(config):
    mode = config.get("kv_transfer_mode", "bulk")
    if mode not in MODES:
        raise ValueError("unknown kv_transfer_mode")
    return mode


def layer_spec(config):
    mode = transfer_mode(config)
    if mode == "bulk":
        return None
    if (config.get("enable_prefix_caching", False)
            or config["storage"].get("bandwidth_policy") != "max_min_fair"
            or config["storage"].get("max_min_read_representation", "grouped") != "grouped"):
        raise ValueError("layerwise requires prefix cache off and grouped max_min_fair")
    options = config.get("layerwise", {})
    layers = options.get("layers", 16 if config["compute"].get("mode") == "prefill_fit" else 1)
    if type(layers) is not int or layers < 1:
        raise ValueError("bad layer count")
    total = config["storage"]["kv_bytes_per_token"]
    if total != int(total) or int(total) % layers:
        raise ValueError("whole-prefix bytes/token must divide exactly into layers")
    startup = options.get("startup", "once")
    if startup not in ("once", "per_layer"):
        raise ValueError("layerwise.startup must be once or per_layer")
    return dict(layers=layers, bytes_per_token=int(total)//layers, startup=startup)


def layer_durations(timing, config):
    spec = layer_spec(config)
    count = spec["layers"]
    if timing["mode"] == "prefill_fit":
        result = [timing["duration_s"] / count] * count
    else:
        overhead = config["compute"]["step_overhead_s"]
        result = [(timing["duration_s"]-overhead)/count]*count
        result[0] += overhead
    assert math.isclose(math.fsum(result), timing["duration_s"], rel_tol=1e-12, abs_tol=1e-12)
    return result
