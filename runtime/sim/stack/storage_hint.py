"""Storage hint from Dynamo annotations to vLLM sampling_params.extra_args."""
import base64
import json

from sim.stack.read_admission import POLICIES

PREFIX = "storage_hint_v1:"


def validate_hint(value):
    fields = {
        "version", "is_heavy_read", "estimated_remote_read_bytes", "threshold_version"
    }
    experiment = {"run_id", "policy", "pressure_Bps"}
    if not isinstance(value, dict) or set(value) not in (fields, fields | experiment):
        raise ValueError("invalid storage_hint fields")
    if "run_id" in value and (not isinstance(value["run_id"], str) or not value["run_id"]
            or not isinstance(value["policy"], str) or value["policy"] not in POLICIES
            or type(value["pressure_Bps"]) is not int
            or value["pressure_Bps"] < 0):
        raise ValueError("invalid storage_hint experiment")
    if type(value["version"]) is not int or value["version"] != 1:
        raise ValueError("unsupported storage_hint version")
    if type(value["is_heavy_read"]) is not bool:
        raise ValueError("is_heavy_read must be boolean")
    for key in ("estimated_remote_read_bytes", "threshold_version"):
        if type(value[key]) is not int or value[key] < 0:
            raise ValueError(f"{key} must be a nonnegative integer")
    return dict(value)


def validate_http_metadata(body):
    nvext = body.get("nvext")
    if nvext is not None and not isinstance(nvext, dict):
        raise ValueError("nvext must be an object")
    annotations = (nvext or {}).get("annotations")
    if annotations is not None and not isinstance(annotations, list):
        raise ValueError("annotations must be a list")
    annotations = annotations or []
    if any(not isinstance(a, str) or a.startswith(PREFIX) for a in annotations):
        raise ValueError("caller cannot supply the gateway storage hint")


def attach_http_hint(body, hint):
    validate_http_metadata(body)
    result = dict(body)
    nvext = dict(result.get("nvext") or {})
    annotations = list(nvext.get("annotations") or [])
    data = json.dumps(validate_hint(hint), separators=(",", ":")).encode()
    annotations.append(PREFIX + base64.urlsafe_b64encode(data).decode())
    nvext["annotations"] = annotations
    result["nvext"] = nvext
    return result


def hint_from_request(request):
    values = [a[len(PREFIX):] for a in request.get("annotations", [])
              if isinstance(a, str) and a.startswith(PREFIX)]
    if len(values) != 1 or len(values[0]) > 2048:
        raise ValueError("exactly one storage_hint annotation is required")
    return validate_hint(json.loads(base64.b64decode(values[0], altchars=b"-_", validate=True)))
