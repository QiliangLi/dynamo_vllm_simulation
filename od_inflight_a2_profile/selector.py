# A2_OD_CUSTOMER_SELECTOR_V2
import os as _od_os

_od_mode = _od_os.environ.get("OD_INFLIGHT_ADAPT", "0")
if _od_mode in ("customer", "paired", "1"):
    _od_bundle = _od_os.path.join(_od_os.path.dirname(__file__), "_a2_customer")
    _od_upstream = _od_os.path.join(_od_bundle, "upstream")
    if _od_mode == "customer":
        # Never fall back to a server copy if an upstream dependency is absent.
        __path__[:] = [_od_upstream]
    else:
        __path__[:] = [_od_os.path.join(_od_bundle, "adapter"), _od_upstream,
                       _od_os.path.dirname(__file__)]
elif _od_mode != "0":
    raise ValueError("OD_INFLIGHT_ADAPT must be 0, customer, paired or 1")
