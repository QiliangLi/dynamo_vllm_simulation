"""Pick the oldest heavy read per step, then use v0's full-request savings."""
from itertools import islice
import json
import os
from pathlib import Path
from time import monotonic

from sim.stack.hint_profile import eligible
from sim.stack.minimal_pairing import MinimalPrefillBatch
from sim.stack.prefill_batching import WINDOW


MAX_REQUEST_OVERTAKES = 64
audit = Path(os.environ["SIM_STACK_STEP_LOG"]).with_suffix(".choice.jsonl").open("w", buffering=1)


class PrefillBatchV2(MinimalPrefillBatch):
    def __init__(self, scheduler, running, scheduled_tokens):
        super().__init__(scheduler, running, scheduled_tokens)
        self.threshold = None
        self.has_heavy_read = False
        self.pick = None

    def select_request(self, queue, token_budget):
        head = queue.peek_request()
        self.pick = None
        if not eligible(head):
            return head

        first_pick = self.first_pick
        self.first_pick = False
        window = list(islice(queue, WINDOW))
        candidates = [(request, self.profile(request)) for request in window if eligible(request)]
        if self.threshold is None:
            positive = sorted(profile.demand_Bps for _, profile in candidates
                              if profile.demand_Bps > 0)
            p75 = positive[3 * (len(positive) - 1) // 4] if positive else float("inf")
            self.threshold = max(p75, self.fair_share)

        self.pick = dict(first=first_pick, target_Bps=self.target_Bps,
                         compute_s=self.compute_s, bytes=self.read_bytes,
                         token_budget=token_budget, threshold_Bps=self.threshold,
                         has_heavy=self.has_heavy_read)
        if getattr(head, "_prefill_head_overtakes", 0) >= MAX_REQUEST_OVERTAKES:
            self.pick["reason"] = "head_aging"
            return head
        if first_pick:
            heavy = min((request for request, profile in candidates
                         if profile.demand_Bps >= self.threshold),
                        key=lambda request: request.arrival_time, default=None)
            self.pick["reason"] = "oldest_heavy" if heavy is not None else "fcfs"
            return heavy if heavy is not None else head
        return self.best_partner(candidates, token_budget, head)

    def best_partner(self, candidates, token_budget, head):
        current_s = self.service_s(self.compute_s, self.read_bytes)
        chunked = self.scheduler.scheduler_config.enable_chunked_prefill
        limit = self.scheduler.max_num_scheduled_tokens
        best_request, best_key = head, None
        best = {}
        for request, profile in candidates:
            if not self.has_heavy_read and profile.demand_Bps < self.threshold:
                continue
            part = min(profile.first_tokens, token_budget)
            if part < profile.first_tokens and not chunked:
                continue

            separate_s = current_s + self.service_s(profile.first_compute_s, profile.read_bytes)
            shape = (profile.cached_tokens, part)
            mixed_compute_s = self.batch_duration([*self.shapes, shape])
            mixed_s = self.service_s(mixed_compute_s, self.read_bytes + profile.read_bytes)
            if part < profile.first_tokens:
                remaining = request.num_prompt_tokens - profile.cached_tokens
                # Charge each plan for the rest of the same request.
                separate_s += self.remaining_compute_s(profile.cached_tokens, remaining,
                                                       profile.first_tokens, limit)
                mixed_s += self.remaining_compute_s(profile.cached_tokens, remaining, part, limit)

            saved_s = separate_s - mixed_s
            if saved_s <= 1e-9:
                continue
            key = (-saved_s, mixed_s, request.arrival_time)
            kind = "heavy" if profile.demand_Bps >= self.threshold else "light"
            if kind not in best or key < best[kind][0]:
                best[kind] = (key, dict(id=request.request_id, saved_s=saved_s,
                                        mixed_s=mixed_s, mixed_compute_s=mixed_compute_s,
                                        mixed_bytes=self.read_bytes + profile.read_bytes,
                                        remote_bytes=profile.read_bytes,
                                        part_tokens=part, demand_Bps=profile.demand_Bps))
            if best_key is None or key < best_key:
                best_request, best_key = request, key
        self.pick.update(reason="savings" if best_key is not None else "fcfs",
                         **{kind: data for kind, (_, data) in best.items()})
        return best_request

    def remaining_compute_s(self, cached, remaining, offset, limit):
        return sum(self.duration(cached + pos, min(limit, remaining - pos))
                   for pos in range(offset, remaining, limit))

    def add(self, computed_tokens, new_tokens, remote_tokens, queue, admitted):
        if self.pick is not None:
            profile = self.profile(admitted)
            audit.write(json.dumps(dict(self.pick, id=admitted.request_id, t=monotonic(),
                                        remote_tokens=remote_tokens,
                                        chosen_heavy=profile.demand_Bps >= self.threshold)) + "\n")
        super().add(computed_tokens, new_tokens, remote_tokens)
        if queue:
            oldest = queue.peek_request()
            if oldest.arrival_time < admitted.arrival_time and eligible(oldest):
                oldest._prefill_head_overtakes = getattr(oldest, "_prefill_head_overtakes", 0) + 1
        if remote_tokens and not self.has_heavy_read and self.threshold is not None:
            solo_s = self.duration(computed_tokens, new_tokens)
            self.has_heavy_read = remote_tokens * self.bytes_per_token >= self.threshold * solo_s
