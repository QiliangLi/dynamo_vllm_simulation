"""V2.5.0 selection hooks for the vLLM ReadGate loop."""
import ast
import os
from itertools import islice

from .minimax_prefill_batch import estimate_batch_ms
from . import pairing_bandwidth as feedback


def pair_run(request):
    if (request.kv_transfer_params or {}).get("prefill_pairing"):
        return request.sampling_params.extra_args["storage_hint"]["run_id"]
    return None


WINDOW = 128


class PrefillBatch:
    def __init__(self, scheduler, running, scheduled_tokens, run):
        self.scheduler = scheduler
        self.run = run
        self.worker = int(os.environ['DYN_TFS_WORKER_INDEX'])
        self.bytes_per_token = 65536
        self.fair_share = 25e9 / 4
        self.target_Bps = feedback.cached(run, self.worker)
        self.reorders = 0
        self.stop = None
        self.shapes = [(r.num_computed_tokens, scheduled_tokens[r.request_id]) for r in running]
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes = 0
        self.heavy_reads = 0

    def duration(self, cached, tokens):
        return self.batch_duration([(cached, tokens)])

    def batch_duration(self, shapes):
        return estimate_batch_ms(shapes) / 1000 if shapes else 0.0

    def capture_stop(self, reason, budget, deferred, queue=None):
        # Observe the same candidate window before skipped requests are requeued.
        waiting = len(self.scheduler.waiting) + len(self.scheduler.skipped_waiting)
        candidates = list(islice(queue, WINDOW)) if queue is not None else []
        fit = 0
        for r in candidates:
            if pair_run(r) != self.run or r.num_preemptions or r.num_output_tokens or r.has_encoder_inputs:
                continue
            cached = r.num_computed_tokens
            if not cached:
                hint = self.scheduler._read_gate.metadata(r)
                cached = min(r.num_prompt_tokens - 1, hint['estimated_remote_read_bytes'] // self.bytes_per_token)
            need = min(self.scheduler.max_num_scheduled_tokens, r.num_prompt_tokens - cached)
            fit += need <= budget
        if reason == 'loop_end':
            if not waiting:
                reason = 'only_deferred' if deferred else 'empty'
            elif budget <= 0:
                reason = 'budget_exhausted'
        self.stop = dict(reason=reason, waiting=waiting + deferred, deferred=deferred,
                         budget=budget, window=len(candidates) if queue is not None else None,
                         fit=fit if queue is not None else None, best_saved_ms=None)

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
        if meta is not None:
            meta.pairing_start = (self.run, self.worker, step), demand
        self.scheduler._read_gate.log(
            'prefill_pairing_step', run_id=self.run, worker=self.worker, pairing_version=self.version,
            batch_size=len(output.num_scheduled_tokens), cached_Bps=self.target_Bps, fixed_Bps=None,
            next_Bps=None, demand_Bps=demand, read_bytes=self.read_bytes,
            heavy_reads=self.heavy_reads, fcfs_picks=0, reordered=self.reorders,
            **self.decision_counts,
            **({'stop': self.stop} if len(output.num_scheduled_tokens) in (3, 4) else {}),
        )


def new_batch(scheduler, running, scheduled_tokens, request):
    run = pair_run(request)
    version = request.kv_transfer_params.get('prefill_pairing_version')
    from .pairing_v23 import V23Batch
    return V23Batch(scheduler, running, scheduled_tokens, run, version)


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
""").body + [native_pick] + ast.parse("""
if pair_id and pair_id == pair_batch.run:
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
    pair_batch.admitted(request_queue, request, num_computed_tokens, num_new_tokens, num_external_computed_tokens)
""").body
    end, = [i for i, stmt in enumerate(body) if ast.unparse(stmt) == 'return scheduler_output']
    body[end:end] = ast.parse("""
if pair_batch is not None:
    if pair_batch.stop is None and len(num_scheduled_tokens) in (3, 4):
        pair_batch.capture_stop('waiting_loop_not_observed', token_budget, 0)
    pair_batch.publish(scheduler_output)
""").body
