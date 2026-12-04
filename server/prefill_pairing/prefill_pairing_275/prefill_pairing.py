"""Read/compute pairing ported from the frozen 720 fallback arm."""
import ast
import os
from dataclasses import dataclass
from itertools import islice

from .minimax_prefill_batch import estimate_batch_ms
from . import pairing_bandwidth as feedback


def pair_run(request):
    if (request.kv_transfer_params or {}).get("prefill_pairing"):
        return request.sampling_params.extra_args["storage_hint"]["run_id"]
    return None


WINDOW = 128
MAX_HEAVY_READS = 2
MAX_HEAD_OVERTAKES = WINDOW


@dataclass(frozen=True)
class Profile:
    cached_tokens: int
    first_tokens: int
    read_bytes: int
    first_compute_s: float
    total_compute_s: float
    heavy: bool


class PrefillBatch:
    version = 'v0'
    def __init__(self, scheduler, running, scheduled_tokens, run):
        self.scheduler = scheduler
        self.run = run
        self.worker = int(os.environ['DYN_TFS_WORKER_INDEX'])
        self.bytes_per_token = 65536
        self.fair_share = 25e9 / 4
        self.target_Bps = feedback.cached(run, self.worker)
        self.fallback_picks = self.reorders = 0
        self.stop = None
        self.shapes = [(r.num_computed_tokens, scheduled_tokens[r.request_id]) for r in running]
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes = 0
        self.heavy_reads = 0

    def duration(self, cached, tokens):
        return self.batch_duration([(cached, tokens)])

    def batch_duration(self, shapes):
        return estimate_batch_ms(shapes) / 1000 if shapes else 0.0

    def service_s(self, compute_s, read_bytes):
        if not read_bytes:
            return compute_s
        read_s = read_bytes / self.target_Bps
        return max(compute_s, read_s) + min(compute_s, read_s) / 16 + 0.0001

    def profile(self, request):
        # Score candidates from the ingress hint. Commit actual hits only after allocation.
        profile = getattr(request, "_prefill_batch_profile", None)
        if profile is None:
            completed = request.num_computed_tokens
            remote = 0 if completed else min(request.num_prompt_tokens - 1, self.scheduler._read_gate.metadata(request)['estimated_remote_read_bytes'] // self.bytes_per_token)
            cached = completed + remote
            remaining = request.num_prompt_tokens - cached
            limit = self.scheduler.max_num_scheduled_tokens
            first_tokens = min(limit, remaining)
            first_s = self.duration(cached, first_tokens)
            total_s = first_s + sum(self.duration(cached + offset, min(limit, remaining - offset))
                                    for offset in range(limit, remaining, limit))
            read_bytes = remote * self.bytes_per_token
            profile = Profile(cached, first_tokens, read_bytes, first_s, total_s,
                              read_bytes > self.fair_share * first_s)
            request._prefill_batch_profile = profile
        return profile

    def select(self, queue, token_budget):
        self.selection_exit = None
        self.best_saved_ms = None
        head = queue.peek_request()
        candidates = list(islice(queue, WINDOW))
        if any(pair_run(r) != self.run for r in candidates):
            return True
        eligible = [r for r in candidates
                    if not (r.num_preemptions or r.num_output_tokens or r.has_encoder_inputs)]
        if not self.heavy_reads and not any(self.profile(r).heavy for r in eligible):
            self.fallback_picks += 1
            return True  # Native FCFS handles the head, including chunking and allocation.
        if head.num_preemptions or head.num_output_tokens or head.has_encoder_inputs:
            self.selection_exit = 'special_head'
            return self.compute_s == 0
        current_s = self.service_s(self.compute_s, self.read_bytes)
        oldest = min(candidates, key=lambda r: r.arrival_time)
        must_run_oldest = getattr(oldest, "_prefill_head_overtakes", 0) >= MAX_HEAD_OVERTAKES
        if must_run_oldest and self.compute_s:
            self.selection_exit = 'oldest_guard'
            return False
        if must_run_oldest:
            chosen = oldest
        else:
            options = []
            for request in eligible:
                profile = self.profile(request)
                if self.compute_s == 0:
                    priority = profile.read_bytes if profile.heavy else profile.total_compute_s
                    score = (not profile.heavy, -priority, request.arrival_time)
                else:
                    if profile.first_tokens > token_budget:
                        continue
                    if profile.heavy and self.heavy_reads == MAX_HEAVY_READS:
                        continue
                    if not self.heavy_reads and not profile.heavy:
                        continue
                    separate_s = current_s + self.service_s(profile.first_compute_s, profile.read_bytes)
                    shape = (profile.cached_tokens, profile.first_tokens)
                    mixed_compute_s = self.batch_duration([*self.shapes, shape])
                    mixed_s = self.service_s(mixed_compute_s,
                                             self.read_bytes + profile.read_bytes)
                    saved_s = separate_s - mixed_s
                    if len(self.shapes) in (3, 4):
                        saved_ms = saved_s * 1000
                        if self.best_saved_ms is None or saved_ms > self.best_saved_ms:
                            self.best_saved_ms = saved_ms
                    if saved_s <= 1e-9:
                        continue
                    score = (-saved_s, mixed_s, request.arrival_time)
                options.append((score, request))
            if not options:
                self.selection_exit = 'no_option'
                return False
            chosen = min(options, key=lambda item: item[0])[1]
        if chosen is not oldest:
            oldest._prefill_head_overtakes = getattr(oldest, "_prefill_head_overtakes", 0) + 1
        if chosen is not head:
            self.reorders += 1
            queue.remove_request(chosen)
            queue.appendleft(chosen)
        return True

    def add(self, computed_tokens, new_tokens, remote_tokens):
        compute_s = self.duration(computed_tokens, new_tokens)
        read_bytes = remote_tokens * self.bytes_per_token
        self.shapes.append((computed_tokens, new_tokens))
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes += read_bytes
        self.heavy_reads += read_bytes > self.fair_share * compute_s

    def capture_stop(self, reason, budget, deferred, queue=None):
        # Observe the same candidate window before skipped requests are requeued.
        waiting = len(self.scheduler.waiting) + len(self.scheduler.skipped_waiting)
        candidates = list(islice(queue, WINDOW)) if queue is not None else []
        eligible = fit = 0
        for r in candidates:
            if pair_run(r) != self.run or r.num_preemptions or r.num_output_tokens or r.has_encoder_inputs:
                continue
            eligible += 1
            profile = getattr(r, '_prefill_batch_profile', None)
            if profile is not None:
                need = profile.first_tokens
            else:
                cached = r.num_computed_tokens
                if not cached:
                    hint = self.scheduler._read_gate.metadata(r)
                    cached = min(r.num_prompt_tokens - 1, hint['estimated_remote_read_bytes'] // self.bytes_per_token)
                need = min(self.scheduler.max_num_scheduled_tokens, r.num_prompt_tokens - cached)
            fit += need <= budget
        best = getattr(self, 'best_saved_ms', None) if queue is not None else None
        if reason == 'policy':
            reason = self.selection_exit
            if reason == 'no_option':
                if not eligible:
                    reason = 'no_eligible'
                elif not fit:
                    reason = 'no_token_fit'
                elif best is None:
                    reason = 'pair_rule'
                else:
                    reason = 'no_gain'
        elif reason == 'loop_end':
            if not waiting:
                reason = 'only_deferred' if deferred else 'empty'
            elif budget <= 0:
                reason = 'budget_exhausted'
        self.stop = dict(reason=reason, waiting=waiting + deferred, deferred=deferred,
                         budget=budget, window=len(candidates) if queue is not None else None,
                         fit=fit if queue is not None else None, best_saved_ms=best)

    def publish(self, output):
        step = self.scheduler._read_gate.round
        meta = output.kv_connector_metadata
        has_load = bool(meta and any(r.storage_hit_block_ids[0]
                                     for r in meta.request_meta.values()))
        if has_load and self.compute_s and self.read_bytes:
            meta.pairing_tag = (self.run, self.worker, step)
            demand = self.read_bytes / self.compute_s
        else:
            demand = 0.0
        next_rate = feedback.report(self.run, self.worker, step, demand)
        self.scheduler._read_gate.log(
            'prefill_pairing_step', run_id=self.run, worker=self.worker, pairing_version=self.version,
            batch_size=len(output.num_scheduled_tokens), cached_Bps=self.target_Bps,
            next_Bps=next_rate, demand_Bps=demand, read_bytes=self.read_bytes,
            heavy_reads=self.heavy_reads, fcfs_picks=self.fallback_picks, reordered=self.reorders,
            **({'stop': self.stop} if len(output.num_scheduled_tokens) in (3, 4) else {}),
        )


def new_batch(scheduler, running, scheduled_tokens, request):
    run = pair_run(request)
    version = request.kv_transfer_params.get('prefill_pairing_version', 'v0')
    if version == 'v0':
        return PrefillBatch(scheduler, running, scheduled_tokens, run)
    from .pairing_versions import VersionedBatch
    return VersionedBatch(scheduler, running, scheduled_tokens, run, version)


def inject(tree, loop):
    """Extend the already transformed ReadGate loop. Keep its native pop/rollback."""
    body = tree.body[0].body
    waiting = next(i for i, item in enumerate(body) if loop in ast.walk(item))
    # Capture native breaks before inserting the pairing-specific break below.
    for branch in ast.walk(loop):
        if not isinstance(branch, ast.If) or not any(isinstance(s, ast.Break) for s in branch.body):
            continue
        test = ast.unparse(branch.test)
        if test == 'new_blocks is None':
            reason = 'kv_allocation_failed'
        elif 'can_fit_full_sequence' in test:
            reason = 'kv_full_sequence'
        elif 'max_num_running_reqs' in test:
            reason = 'running_full'
        elif 'num_new_tokens > token_budget' in test:
            reason = 'native_token_budget'
        else:
            reason = 'native: ' + test
        queue_arg = '' if reason == 'running_full' else ', request_queue'
        pos = next(i for i, s in enumerate(branch.body) if isinstance(s, ast.Break))
        branch.body[pos:pos] = ast.parse(
            f"if pair_batch is not None and len(num_scheduled_tokens) in (3, 4):\n"
            f"    pair_batch.capture_stop({reason!r}, token_budget, len(step_skipped_waiting){queue_arg})"
        ).body
    # while-else runs only on natural exhaustion and sees the final budget and queues.
    loop.orelse.extend(ast.parse("""
if pair_batch is not None and len(num_scheduled_tokens) in (3, 4):
    pair_batch.capture_stop('loop_end', token_budget, len(step_skipped_waiting))
""").body)
    body[waiting:waiting] = ast.parse("""
from sim.stack.prefill_pairing import new_batch, pair_run
pair_batch = None
if scheduled_running_reqs:
    pair_id = pair_run(scheduled_running_reqs[0])
    if pair_id:
        pair_batch = new_batch(self, scheduled_running_reqs, num_scheduled_tokens, scheduled_running_reqs[0])
""").body
    pick, = [i for i, stmt in enumerate(loop.body)
             if 'self._read_gate.select_waiting(' in ast.unparse(stmt)]
    native_pick = loop.body[pick]
    loop.body[pick:pick + 1] = ast.parse("""
pair_id = pair_run(request_queue.peek_request())
if pair_id:
    if pair_batch is None:
        pair_batch = new_batch(self, scheduled_running_reqs, num_scheduled_tokens, request_queue.peek_request())
    if pair_batch.version == 'v0' and not pair_batch.select(request_queue, token_budget):
        if len(num_scheduled_tokens) in (3, 4):
            pair_batch.capture_stop('policy', token_budget, len(step_skipped_waiting), request_queue)
        break
""").body + [native_pick] + ast.parse("""
if pair_id and pair_batch.version != 'v0' and pair_id == pair_batch.run:
    request = pair_batch.choose(request_queue, token_budget)
    if request is None:
        if len(num_scheduled_tokens) in (3, 4):
            pair_batch.capture_stop('no_light_fit', token_budget, len(step_skipped_waiting), request_queue)
        break
""").body
    accepted, = [i for i, stmt in enumerate(loop.body)
                 if ast.unparse(stmt) == 'request.num_computed_tokens = num_computed_tokens']
    loop.body[accepted + 1:accepted + 1] = ast.parse("""
if pair_batch is not None:
    if pair_batch.version == 'v0':
        pair_batch.add(num_computed_tokens, num_new_tokens, num_external_computed_tokens)
    else:
        pair_batch.admitted(request_queue, request, num_computed_tokens, num_new_tokens, num_external_computed_tokens)
""").body
    end, = [i for i, stmt in enumerate(body) if ast.unparse(stmt) == 'return scheduler_output']
    body[end:end] = ast.parse("""
if pair_batch is not None:
    if pair_batch.stop is None and len(num_scheduled_tokens) in (3, 4):
        pair_batch.capture_stop('waiting_loop_not_observed', token_budget, 0)
    pair_batch.publish(scheduler_output)
""").body
