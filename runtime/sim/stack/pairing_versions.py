"""V2.5.0 local heavy-read classification and A/B selection."""
from dataclasses import dataclass
from itertools import islice

from .prefill_pairing import PrefillBatch, WINDOW, pair_run


@dataclass(frozen=True)
class Candidate:
    cached_tokens: int
    first_tokens: int
    read_bytes: int
    first_compute_s: float
    demand_Bps: float


def eligible(r):
    return not (r.num_preemptions or r.num_output_tokens or r.has_encoder_inputs)


class VersionedBatch(PrefillBatch):
    def __init__(self, scheduler, running, scheduled_tokens, run, version):
        if version != 'v2.5.0':
            raise ValueError(f'Unknown prefill pairing version {version!r}')
        super().__init__(scheduler, running, scheduled_tokens, run)
        self.version = version
        self.threshold = None
        self.first_pick = True
        self.selected_light = False
        self.light_queue = self.marker = None
        self.chunked = scheduler.scheduler_config.enable_chunked_prefill

    def profile(self, r):
        p = getattr(r, '_pair_v2_profile', None)
        if p is None:
            done = r.num_computed_tokens
            size = 0 if done else self.scheduler._read_gate.metadata(r)['estimated_remote_read_bytes']
            cached = done + min(r.num_prompt_tokens - 1, size // self.bytes_per_token)
            tokens = min(self.scheduler.max_num_scheduled_tokens, r.num_prompt_tokens - cached)
            duration = self.duration(cached, tokens)
            p = Candidate(cached, tokens, size, duration, size / duration)
            r._pair_v2_profile = p
        return p

    def fits(self, p, budget):
        if budget <= 0 or (p.first_tokens > budget and not self.chunked):
            return False
        shape = (p.cached_tokens, min(p.first_tokens, budget))
        return self.read_bytes + p.read_bytes <= self.target_Bps * self.batch_duration([*self.shapes, shape])

    def choose(self, queue, budget):
        head = queue.peek_request()
        self.selected_light = False
        window = list(islice(queue, WINDOW))
        if any(pair_run(r) != self.run for r in window):
            return head
        if self.light_queue is not None:
            if self.light_queue is not queue:
                self.cache_lights(queue)
            return self.pick_light(window, budget)
        if not eligible(head):
            return head
        candidates = [(r, self.profile(r)) for r in window if eligible(r)]
        if self.threshold is None:
            positive = sorted(p.demand_Bps for _, p in candidates if p.demand_Bps > 0)
            p75 = positive[3 * (len(positive) - 1) // 4] if positive else float('inf')
            self.threshold = max(self.fair_share, p75)
        fit = [(r, p) for r, p in candidates if self.chunked or p.first_tokens <= budget]

        # A: start with the earliest heavy read, then respect the cached budget.
        heavy = sorted(((r, p) for r, p in fit if p.demand_Bps >= self.threshold),
                       key=lambda pair: pair[0].arrival_time)
        if self.first_pick:
            if heavy:
                return heavy[0][0]
            return min((r for r, _ in fit), key=lambda r: r.arrival_time, default=head)
        if self.read_bytes == 0 or self.read_bytes < self.compute_s * self.target_Bps:
            for r, p in heavy:
                if self.fits(p, budget):
                    return r
        # B: switch back once the least demanding skipped heavy read fits.
        # Snapshot the light candidates once. At most max_num_seqs new entries
        # can become visible during the normal admissions in this step.
        self.cache_lights(queue)
        smallest = min(heavy, key=lambda pair: (pair[1].demand_Bps, pair[0].arrival_time), default=None)
        self.marker = smallest[1] if smallest else None
        return self.pick_light(window, budget)

    def cache_lights(self, queue):
        self.light_queue = queue
        self.lights = {}
        for r in islice(queue, WINDOW + self.scheduler.scheduler_config.max_num_seqs):
            if eligible(r) and pair_run(r) == self.run:
                p = self.profile(r)
                if p.demand_Bps < self.threshold:
                    self.lights[r.request_id] = p

    def admitted(self, queue, request, computed_tokens, new_tokens, remote_tokens):
        self.first_pick = False
        self.shapes.append((computed_tokens, new_tokens))
        self.compute_s = self.batch_duration(self.shapes)
        size = remote_tokens * self.bytes_per_token
        self.read_bytes += size
        if size and self.threshold is not None:
            self.heavy_reads += size >= self.threshold * self.duration(computed_tokens, new_tokens)
        if queue and queue.peek_request().arrival_time < request.arrival_time:
            self.reorders += 1
        if (self.selected_light and self.marker is not None
                and self.read_bytes < self.compute_s * self.target_Bps
                and self.fits(self.marker, self.light_budget - new_tokens)):
            self.light_queue = self.marker = None
