"""Validate the supported deployment boundary before launching services."""

from sim.request_profile import normalize_config


def validate(config):
    value = normalize_config(config)
    a = value["admission"]
    if a.get("profile_source") != "dynamo_tier" or a["placement"] != "scheduler":
        raise ValueError("TFS12 requires scheduler placement and dynamo_tier profiles")
    if a["mode"] != "tfs" or a["classification"] != "arrival":
        raise ValueError("TFS12 requires TFS with frozen arrival classification")
    if a["release_on"] != "first_token":
        raise ValueError("TFS12 requires release_on=first_token")
    if value.get("enable_prefix_caching", False):
        raise ValueError("TFS12 first acceptance requires local prefix caching disabled")
    if value.get("cache_model") == "first_seen":
        raise ValueError("TFS12 does not bind simulated cache hits")
    if not value["routing_accounting"]["enabled"]:
        raise ValueError("TFS12 requires the native waiting-score ledger")
    if value.get("wall_time_scale", 1) != 1:
        raise ValueError("real workers require wall_time_scale=1")
    if value["block_size"] not in (16, 128):
        raise ValueError("TFS12 supports the reference block size 16 and the MiniMax block size 128")
    if value["compute"].get("mode") == "prefill_fit":
        if (value["block_size"], value["max_model_len"],
                value["storage"]["kv_bytes_per_token"]) != (128, 98000, 65536):
            raise ValueError("MiniMax prefill_fit requires block_size=128, max_model_len=98000 and 65536 bytes per token")
    return value
