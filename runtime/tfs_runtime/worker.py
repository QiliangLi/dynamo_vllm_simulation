"""Install the fixed ReadGate in real vLLM processes, without executor mocks."""

import argparse
import atexit
import functools
import json
import os
import runpy
import sys
from pathlib import Path

from tfs_runtime.config import validate

_installing = False


def install():
    global _installing
    config_path = os.environ.get("DYN_TFS_CONFIG")
    if not config_path or _installing:
        return
    _installing = True
    try:
        from sim.stack.feedback import FeedbackClient
        from sim.stack.scheduler_admission import ReadGate, patch_schedule
        from tfs_runtime.scheduler_compat import prepare_schedule_patch
        from tfs_runtime.transport import install as install_transport
        from vllm.v1.core.sched.scheduler import Scheduler

        if Scheduler.__dict__.get("_tfs12_installed", False):
            return
        config = validate(json.loads(Path(config_path).read_text()))
        install_transport()
        worker = int(os.environ["DYN_TFS_WORKER_INDEX"])
        if not 0 <= worker < config["workers"]:
            raise ValueError("worker index outside the configured fleet")
        endpoint = os.environ["DYN_TFS_ADMISSION_ENDPOINT"]
        # patch_schedule checks both the exact source hash and the AST anchors.
        # A target vLLM with a different schedule implementation needs its own port.
        plan = prepare_schedule_patch(Scheduler, patch_schedule)
        patched = plan.method
        original_init, original_add = Scheduler.__init__, Scheduler.add_request

        @functools.wraps(original_init)
        def initialize(self, *args, **kwargs):
            vllm_config = kwargs.get("vllm_config", args[0] if args else None)
            plan.check_config(vllm_config)
            original_init(self, *args, **kwargs)
            plan.check_instance(self)
            if getattr(self.policy, "value", self.policy) != config["policy"]:
                raise ValueError("vLLM and TFS scheduling policies differ")
            if vllm_config is not None:
                if vllm_config.cache_config.block_size != config["block_size"]:
                    raise ValueError("vLLM and TFS block sizes differ")
                if vllm_config.cache_config.enable_prefix_caching:
                    raise ValueError("TFS12 requires local prefix caching disabled")
                if vllm_config.parallel_config.data_parallel_size != 1:
                    raise ValueError("TFS12 launcher currently maps one DP rank per worker index")
            from tfs_runtime.best_effort import RecoveringControlClient
            def connect():
                return FeedbackClient(
                    endpoint, worker,
                    timeout_s=float(os.environ.get('TFS_WORKER_CONTROL_TIMEOUT_S',
                                                   config["admission"]["rpc_timeout_wall_s"])),
                    instance_id=int(os.environ["DYN_TFS_ADMISSION_INSTANCE_ID"])
                        if os.environ.get("DYN_TFS_ADMISSION_INSTANCE_ID") else None,
                    ledger_epoch=os.environ.get("DYN_TFS_ADMISSION_LEDGER_EPOCH"))
            client = RecoveringControlClient(connect)
            atexit.register(client.close)
            self._read_gate = ReadGate(client,
                retry_interval=config["admission"]["retry_interval_wall_s"],
                log_path=os.environ.get("DYN_TFS_READ_LOG"),
                tier_kv_bytes_per_token=config["storage"]["kv_bytes_per_token"])

        @functools.wraps(original_add)
        def add_request(self, request):
            self._read_gate.hint(request)
            return original_add(self, request)

        Scheduler.__init__, Scheduler.add_request = initialize, add_request
        Scheduler.schedule = patched
        Scheduler._tfs12_installed = True
        os.environ["DYN_TFS_VLLM"] = "1"
        # The reference no-remote path uses this variable as its routing-score marker.
        os.environ["SIM_STACK_ROUTING_SCORE_READY"] = os.environ["DYN_TFS_SCORE_READY"]
    finally:
        _installing = False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--worker-index", required=True, type=int)
    parser.add_argument("--admission-endpoint", required=True)
    parser.add_argument("--score-ready", required=True, type=Path)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    os.environ.update(DYN_TFS_CONFIG=str(args.config.resolve()),
        DYN_TFS_WORKER_INDEX=str(args.worker_index),
        DYN_TFS_ADMISSION_ENDPOINT=args.admission_endpoint,
        DYN_TFS_SCORE_READY=str(args.score_ready.resolve()))
    # Child processes load the same general plugin. Keep the caller's other plugins.
    if "VLLM_PLUGINS" in os.environ:
        selected = [x for x in os.environ["VLLM_PLUGINS"].split(",") if x]
        os.environ["VLLM_PLUGINS"] = ",".join(dict.fromkeys([*selected, "tfs12"]))
    install()
    sys.argv = ["dynamo.vllm", *([*args.arguments][1:] if args.arguments[:1] == ["--"] else args.arguments)]
    runpy.run_module("dynamo.vllm", run_name="__main__")


if __name__ == "__main__":
    main()
