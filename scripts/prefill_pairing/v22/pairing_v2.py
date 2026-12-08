"""Fill prefill batches using v2's cached bandwidth and compute estimates."""
from itertools import chain, islice
import json
import os
from pathlib import Path

from sim.stack.hint_profile import eligible
from sim.stack.minimal_pairing import MinimalPrefillBatch
from sim.stack.prefill_batching import WINDOW


LIGHT_ORDER = os.environ["SIM_PREFILL_LIGHT_ORDER"]
AUDIT = Path(os.environ["SIM_STACK_STEP_LOG"]).with_suffix(".bandwidth.jsonl").open("w", buffering=1)
LIGHT_AGING_ROUNDS = 4
AGING = LIGHT_ORDER == "fit-strict-aging"
LIGHT_FCFS = LIGHT_ORDER == "fit-strict-fcfs"
SWITCHING_ORDERS = ("fit-strict", "fit-strict-aging", "fit-strict-fcfs")
SHORT_BATCH = os.getenv("SIM_PREFILL_SHORT_BATCH") == "1"
AGING_AUDIT = (Path(os.environ["SIM_STACK_STEP_LOG"]).with_suffix(".aging.jsonl").open("w", buffering=1)
               if AGING else None)


class PrefillBatchV2(MinimalPrefillBatch):
    def __init__(self, scheduler, running, scheduled_tokens):
        super().__init__(scheduler, running, scheduled_tokens)
        self.threshold = None
        self.selection = None
        self.reentered = False
        self.light_view = None
        self.marker = None
        self.resume_a = False
        self.short_ids = None
        if AGING:
            self.fcfs_head = None
            self.overtaken = {}

    def select_request(self, queue, token_budget):
        self.selection = None
        if SHORT_BATCH:
            if self.short_ids is not None:
                request = next((r for r in islice(queue, WINDOW)
                                if r.request_id in self.short_ids
                                and self.profile(r).first_tokens <= token_budget), None)
                if request is not None:
                    self.selection = ("short_batch_fill", self.read_bytes, self.compute_s)
                return request
            if self.first_pick and not self.shapes:
                request = self.start_short_batch(queue, token_budget)
                if request is not None:
                    return request
        if AGING and self.fcfs_head is None:
            slots = self.scheduler.max_num_running_reqs - len(self.scheduler.running)
            waiting = chain(self.scheduler.skipped_waiting, self.scheduler.waiting)
            self.fcfs_head = {r.request_id: i for i, r in enumerate(islice(waiting, slots))}
        if self.light_view is not None:
            return self.pick_light(len(queue), token_budget)
        head = queue.peek_request()
        if not eligible(head):
            return head

        candidates = [(request, self.profile(request)) for request in islice(queue, WINDOW)
                      if eligible(request)]
        if self.threshold is None:
            positive = sorted(profile.demand_Bps for _, profile in candidates if profile.demand_Bps > 0)
            p75 = positive[3 * (len(positive) - 1) // 4] if positive else float("inf")
            self.threshold = max(self.fair_share, p75)

        chunked = self.scheduler.scheduler_config.enable_chunked_prefill
        heavy, light = [], []
        for request, profile in candidates:
            if profile.first_tokens <= token_budget or chunked:
                group = heavy if profile.demand_Bps >= self.threshold else light
                group.append((request, profile))

        full = self.read_bytes >= self.compute_s * self.target_Bps and self.read_bytes > 0
        if not self.first_pick:
            self.reentered = self.resume_a
            self.resume_a = False
            if not full:
                for pair in sorted(heavy, key=lambda p: p[0].arrival_time):
                    if self.fits_bandwidth(pair, token_budget):
                        self.selection = ("fit_heavy", self.read_bytes, self.compute_s)
                        return pair[0]
            self.reentered = False
            self.enter_light_phase(queue, heavy)
            return self.pick_light(len(queue), token_budget)
        options = heavy or light
        if not options:
            return head
        request, _ = min(options, key=lambda pair: pair[0].arrival_time)
        reason = "first_heavy" if heavy else "first_light"
        self.selection = (reason, self.read_bytes, self.compute_s)
        return request

    def start_short_batch(self, queue, token_budget):
        slots = self.scheduler.max_num_running_reqs - len(self.scheduler.running)
        if slots < 3:
            return None
        picks, shapes = [], []
        for request in islice(queue, WINDOW):
            if request.num_prompt_tokens > 1536 or not eligible(request):
                continue
            if self.scheduler._is_blocked_waiting_status(request.status):
                continue
            profile = self.profile(request)
            if profile.read_bytes or profile.first_compute_s > .060:
                continue
            if profile.first_tokens > token_budget:
                break
            picks.append(request)
            shapes.append((profile.cached_tokens, profile.first_tokens))
            token_budget -= profile.first_tokens
            if len(picks) == slots:
                break
        if len(picks) >= 3 and self.batch_duration(shapes) <= .120:
            self.short_ids = {request.request_id for request in picks}
            self.selection = ("short_batch_start", self.read_bytes, self.compute_s)
            return picks[0]
        return None

    def enter_light_phase(self, queue, heavy):
        # A writes one immutable description. B never looks up the request.
        self.marker = None
        if heavy and LIGHT_ORDER in SWITCHING_ORDERS:
            r, p = min(heavy, key=lambda pair: (pair[1].demand_Bps, pair[0].arrival_time))
            self.marker = (r.request_id, p.cached_tokens, p.first_tokens, p.read_bytes)
        self.queue_size_at_entry = len(queue)
        self.light_view = {}
        # Within one scheduler step at most max_num_seqs admissions can move the window.
        for pos, request in enumerate(islice(queue, WINDOW + self.scheduler.scheduler_config.max_num_seqs)):
            if eligible(request):
                profile = self.profile(request)
                if profile.demand_Bps < self.threshold:
                    self.light_view[request.request_id] = (pos, request, profile)

    def pick_light(self, queue_size, budget):
        # A removed request was inside the visible window, so one more position is visible.
        cutoff = WINDOW + self.queue_size_at_entry - queue_size
        chunked = self.scheduler.scheduler_config.enable_chunked_prefill
        candidates = [(r,p) for pos,r,p in self.light_view.values()
                      if pos < cutoff and (chunked or p.first_tokens <= budget)]
        if not candidates:
            return None
        aged = None
        if AGING:
            aged = min((r for r, _ in candidates
                        if getattr(r, "_prefill_light_skipped_rounds", 0) >= LIGHT_AGING_ROUNDS
                        and not self.scheduler._is_blocked_waiting_status(r.status)),
                       key=lambda r: r.arrival_time, default=None)
        request = aged
        if request is None:
            if LIGHT_FCFS:
                request, _ = min(candidates, key=lambda pair: pair[0].arrival_time)
            else:
                request, _ = min(candidates, key=lambda pair: self.savings_key(*pair, budget))
        if AGING:
            self.overtaken.pop(request.request_id, None)
            chosen_position = self.light_view[request.request_id][0]
            self.bypassed = [] if aged is not None else [
                r for r, _ in candidates
                if r.request_id in self.fcfs_head and self.light_view[r.request_id][0] < chosen_position
                and not self.scheduler._is_blocked_waiting_status(r.status)
            ]
        del self.light_view[request.request_id]
        reason = "fcfs_light" if LIGHT_FCFS else "score_light"
        self.selection = (reason, self.read_bytes, self.compute_s)
        self.light_budget = budget
        self.light_audit = dict(scored=len(candidates), max_scored_Bps=max(p.demand_Bps for _,p in candidates),
                                threshold_Bps=self.threshold if self.threshold != float("inf") else None)
        if AGING:
            self.light_audit.update(aging_priority=aged is not None,
                                    skipped_rounds=getattr(request, "_prefill_light_skipped_rounds", 0))
        return request

    def marker_fits(self, remaining):
        if self.marker is None or remaining <= 0 or self.read_bytes >= self.compute_s * self.target_Bps:
            return False
        _, cached, first, read_bytes = self.marker
        if first > remaining and not self.scheduler.scheduler_config.enable_chunked_prefill:
            return False
        compute_s = self.batch_duration([*self.shapes, (cached, min(first, remaining))])
        return self.read_bytes + read_bytes <= compute_s * self.target_Bps

    def fits_bandwidth(self, pair, budget):
        _, profile = pair
        part = min(profile.first_tokens, budget)
        compute_s = self.batch_duration([*self.shapes, (profile.cached_tokens, part)])
        return self.read_bytes + profile.read_bytes <= compute_s * self.target_Bps

    def savings_key(self, request, profile, token_budget):
        part = min(profile.first_tokens, token_budget)
        current_s = self.service_s(self.compute_s, self.read_bytes)
        separate_s = current_s + self.service_s(profile.first_compute_s, profile.read_bytes)
        mixed_compute_s = self.batch_duration([*self.shapes, (profile.cached_tokens, part)])
        mixed_s = self.service_s(mixed_compute_s, self.read_bytes + profile.read_bytes)
        if part < profile.first_tokens:
            cached = profile.cached_tokens
            remaining = request.num_prompt_tokens - cached
            limit = self.scheduler.max_num_scheduled_tokens
            # Compare both plans through the end of the same request.
            for offset, sign in ((profile.first_tokens, 1), (part, -1)):
                separate_s += sign * sum(self.duration(cached + pos, min(limit, remaining - pos))
                                         for pos in range(offset, remaining, limit))
        return (mixed_s - separate_s, mixed_s, request.arrival_time)

    def add(self, computed_tokens, new_tokens, remote_tokens, queue, admitted):
        self.first_pick = False
        super().add(computed_tokens, new_tokens, remote_tokens)
        if self.selection is not None:
            reason, before_bytes, before_compute_s = self.selection
            extra = dict(reentered=self.reentered, blocked_id=self.marker[0] if self.marker else None)
            if reason in ("score_light", "fcfs_light"):
                if AGING:
                    self.overtaken.update((r.request_id, r) for r in self.bypassed)
                self.resume_a = self.marker_fits(self.light_budget - new_tokens)
                extra.update(self.light_audit, return_after_light=self.resume_a)
                if self.resume_a:
                    self.light_view = None
            AUDIT.write(json.dumps(dict(reason=reason, id=admitted.request_id, **extra,
                                        target_Bps=self.target_Bps, before_bytes=before_bytes,
                                        before_compute_s=before_compute_s, after_bytes=self.read_bytes,
                                        after_compute_s=self.compute_s)) + "\n")

    def finish_aging(self, scheduled_tokens):
        for rid, request in self.overtaken.items():
            if rid in scheduled_tokens:
                continue
            request._prefill_light_skipped_rounds = getattr(request, "_prefill_light_skipped_rounds", 0) + 1
            AGING_AUDIT.write(json.dumps(dict(id=rid, rounds=request._prefill_light_skipped_rounds,
                                              fcfs_rank=self.fcfs_head[rid] + 1,
                                              slots=len(self.fcfs_head))) + "\n")
