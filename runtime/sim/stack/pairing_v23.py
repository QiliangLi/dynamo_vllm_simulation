"""V2.5.0 short batches and FCFS light reads. Keep the A2 module and class names."""
from itertools import islice

from .pairing_versions import VersionedBatch, eligible
from .prefill_pairing import WINDOW, pair_run


class V23Batch(VersionedBatch):
    def __init__(self, scheduler, running, scheduled_tokens, run, version):
        super().__init__(scheduler, running, scheduled_tokens, run, version)
        self.short_ids = None
        # Existing A2 log readers expect both aging counters, always zero here.
        self.decision_counts = dict(short_batch=False, short_admitted=0,
                                    aging_picks=0, aging_updates=0, fcfs_light_admitted=0)

    def choose(self, queue, budget):
        self.selected_light = False
        if self.short_ids is not None:
            return next((r for r in islice(queue, WINDOW)
                         if r.request_id in self.short_ids and self.profile(r).first_tokens <= budget),
                        None)
        if self.first_pick and not self.shapes:
            request = self.start_short_batch(queue, budget)
            if request is not None:
                return request
        return super().choose(queue, budget)

    def start_short_batch(self, queue, budget):
        slots = self.scheduler.max_num_running_reqs - len(self.scheduler.running)
        if slots < 3:
            return None
        window = list(islice(queue, WINDOW))
        if any(pair_run(r) != self.run for r in window):
            return None
        picks, shapes = [], []
        blocked = self.scheduler._is_blocked_waiting_status
        for request in window:
            if request.num_prompt_tokens > 1536 or not eligible(request) or blocked(request.status):
                continue
            profile = self.profile(request)
            if profile.read_bytes or profile.first_compute_s > .060:
                continue
            if profile.first_tokens > budget:
                break
            picks.append(request)
            shapes.append((profile.cached_tokens, profile.first_tokens))
            budget -= profile.first_tokens
            if len(picks) == slots:
                break
        if len(picks) >= 3 and self.batch_duration(shapes) <= .120:
            self.short_ids = {r.request_id for r in picks}
            return picks[0]
        return None

    def pick_light(self, window, budget):
        candidates = [(r, self.lights[r.request_id]) for r in window if r.request_id in self.lights]
        candidates = [(r, p) for r, p in candidates if self.chunked or p.first_tokens <= budget]
        if not candidates:
            return None
        chosen = min(candidates, key=lambda pair: pair[0].arrival_time)[0]
        del self.lights[chosen.request_id]
        self.selected_light = True
        self.light_budget = budget
        return chosen

    def admitted(self, queue, request, computed_tokens, new_tokens, remote_tokens):
        if self.short_ids is not None:
            self.decision_counts["short_batch"] = True
            self.decision_counts["short_admitted"] += 1
        elif self.selected_light:
            self.decision_counts["fcfs_light_admitted"] += 1
        super().admitted(queue, request, computed_tokens, new_tokens, remote_tokens)
