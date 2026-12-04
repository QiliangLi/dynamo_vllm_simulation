"""V2.2.2 with short zero-read batches and light-request aging."""
from itertools import chain, islice

from .pairing_versions import VersionedBatch, eligible
from .prefill_pairing import WINDOW, pair_run


LIGHT_AGING_ROUNDS = 4


class V23Batch(VersionedBatch):
    def __init__(self, scheduler, running, scheduled_tokens, run):
        super().__init__(scheduler, running, scheduled_tokens, run, "v2.3")
        self.short_ids = None
        self.fcfs_head = None
        self.overtaken = {}
        self.bypassed = []
        self.aged_pick = False
        self.decision_counts = dict(short_batch=False, short_admitted=0,
                                    aging_picks=0, aging_updates=0)

    def choose(self, queue, budget):
        self.selected_light = False
        self.aged_pick = False
        self.bypassed = []
        if self.short_ids is not None:
            return next((r for r in islice(queue, WINDOW)
                         if r.request_id in self.short_ids and self.profile(r).first_tokens <= budget),
                        None)
        if self.first_pick and not self.shapes:
            request = self.start_short_batch(queue, budget)
            if request is not None:
                return request
        if self.fcfs_head is None:
            slots = self.scheduler.max_num_running_reqs - len(self.scheduler.running)
            waiting = chain(self.scheduler.skipped_waiting, self.scheduler.waiting)
            self.fcfs_head = {r.request_id for r in islice(waiting, slots)}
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
        blocked = self.scheduler._is_blocked_waiting_status
        aged = min((r for r, _ in candidates
                    if getattr(r, "_prefill_light_skipped_rounds", 0) >= LIGHT_AGING_ROUNDS
                    and not blocked(r.status)),
                   key=lambda r: r.arrival_time, default=None)
        chosen = aged if aged is not None else min(candidates, key=lambda pair: self.score(pair, budget))[0]
        self.aged_pick = aged is not None
        self.overtaken.pop(chosen.request_id, None)
        if aged is None:
            for r, _ in candidates:
                if r is chosen:
                    break
                if r.request_id in self.fcfs_head and not blocked(r.status):
                    self.bypassed.append(r)
        del self.lights[chosen.request_id]
        self.selected_light = True
        self.light_budget = budget
        return chosen

    def admitted(self, queue, request, computed_tokens, new_tokens, remote_tokens):
        if self.short_ids is not None:
            self.decision_counts["short_batch"] = True
            self.decision_counts["short_admitted"] += 1
        elif self.selected_light:
            self.decision_counts["aging_picks"] += self.aged_pick
            self.overtaken.update((r.request_id, r) for r in self.bypassed)
        super().admitted(queue, request, computed_tokens, new_tokens, remote_tokens)

    def finish_aging(self, scheduled_tokens):
        for rid, request in self.overtaken.items():
            if rid not in scheduled_tokens:
                request._prefill_light_skipped_rounds = getattr(request, "_prefill_light_skipped_rounds", 0) + 1
                self.decision_counts["aging_updates"] += 1
