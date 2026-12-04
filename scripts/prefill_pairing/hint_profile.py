"""Use frozen Dynamo storage hints and maintain an exact FCFS-window P75."""
import json
import os
from pathlib import Path
from time import perf_counter_ns



def eligible(request):
    return not (request.num_preemptions or request.num_output_tokens or request.has_encoder_inputs)


class HintProfiles:
    def __init__(self, scheduler, profile_type):
        self.scheduler = scheduler
        self.profile_type = profile_type
        root = Path(os.environ["SIM_STACK_CONFIG"]).parent
        hints = json.loads(Path(os.environ["SIM_TFS_LABELS"]).read_text())
        ids = json.loads((root / "request_ids.json").read_text())
        self.bytes_by_id = {rid: hints[key]["estimated_remote_read_bytes"] for key, rid in ids.items()}
        self.profile_ns = self.threshold_ns = self.update_ns = self.profiles = self.steps = 0
        self.threshold_calls = self.schedule_ns = 0
        self.log = None
        if os.environ.get("SIM_PAIRING_AUDIT", "1") == "1":
            self.log = Path(os.environ["SIM_STACK_STEP_LOG"]).with_suffix(".hint.jsonl").open("w", buffering=1)
        self.oldest_heavy = os.getenv("SIM_PREFILL_ANCHOR") == "oldest-heavy"

    def profile(self, request):
        profile = getattr(request, "_prefill_batch_profile", None)
        if profile is not None:
            return profile
        if self.log:
            started = perf_counter_ns()
        scheduler = self.scheduler
        completed = request.num_computed_tokens
        read_bytes = 0 if completed else self.bytes_by_id[request.request_id.replace("-", "")[:32]]
        cached = completed + min(request.num_prompt_tokens - 1,
                                 read_bytes // scheduler._batch_bytes_per_token)
        remaining = request.num_prompt_tokens - cached
        limit = scheduler.max_num_scheduled_tokens
        first_tokens = min(limit, remaining)
        estimate = scheduler._batch_compute.estimate_step
        first_s = estimate([(cached, first_tokens)])["duration_s"]
        total_s = None
        if not self.oldest_heavy:
            total_s = first_s + sum(
                estimate([(cached + offset, min(limit, remaining - offset))])["duration_s"]
                for offset in range(limit, remaining, limit))
        profile = self.profile_type(cached, first_tokens, read_bytes, first_s, total_s,
                                    read_bytes / first_s if read_bytes else 0.0)
        request._prefill_batch_profile = profile
        if self.log:
            self.profiles += 1
            self.profile_ns += perf_counter_ns() - started
        return profile

    def audit(self):
        self.log.write(json.dumps(dict(profiles=self.profiles, steps=self.steps,
                                       profile_ns=self.profile_ns, threshold_ns=self.threshold_ns,
                                       threshold_calls=self.threshold_calls, update_ns=self.update_ns,
                                       schedule_ns=self.schedule_ns)) + "\n")


def install_hint_profiles(scheduler_class, profile_type):
    original_init = scheduler_class.__init__
    original_add = scheduler_class.add_request
    original_schedule = scheduler_class.schedule

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self._batch_hint_profiles = HintProfiles(self, profile_type)

    def add_request(self, request):
        if eligible(request):
            self._batch_hint_profiles.profile(request)
        return original_add(self, request)

    def schedule(self):
        profiles = self._batch_hint_profiles
        started = perf_counter_ns()
        output = original_schedule(self)
        if profiles.log and output.num_scheduled_tokens:
            profiles.schedule_ns += perf_counter_ns() - started
            profiles.steps += 1
            profiles.audit()
        return output

    scheduler_class.__init__ = init
    scheduler_class.add_request = add_request
    if os.environ.get("SIM_PAIRING_AUDIT", "1") == "1":
        scheduler_class.schedule = schedule
