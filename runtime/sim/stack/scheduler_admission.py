"""Patch the pinned real Scheduler at plugin startup.

ReadGate checks the native admission hint. For V2.5.0, inject() selects the
waiting request. vLLM still queries the connector and allocates the KV blocks.
"""
import ast
import hashlib
import inspect
import json
import os
from pathlib import Path
import textwrap
import time

from sim.stack.storage_hint import validate_hint

SCHEDULE_SHA256 = "b6a0770641b37718aecf9bd94dc28b6fcca8e944e99a706bf4005b0b5a674914"
# Server adapter uses the same patch_schedule with this instrumented scheduler.
SERVER_SCHEDULE_SHA256 = "84558584e49ec505f9615a1c3cd82e4e5fd929dfe9ce383ebcfc17b2aa2d1d4b"


class ReadGate:
    def __init__(self, client, retry_interval=0.002, log_path=None, *,
                 tier_kv_bytes_per_token=None):
        if client is None:
            raise RuntimeError("read admission requires a control connection")
        self.client = client
        self.retry_interval = retry_interval
        self.full_until = 0.0
        self.full = False
        self.round = 0
        self.permits = {}
        self.pending_allocation = set()
        self.generations = {}
        self.seen = set()
        self.skipped = set()
        self.no_remote = set()
        self.bypassed = set()
        self.log_path = Path(log_path) if log_path else None
        self.tier_kv_bytes_per_token = tier_kv_bytes_per_token
        self.run_id = None

    def log(self, event, **fields):
        if self.log_path:
            with self.log_path.open("a") as out:
                out.write(json.dumps(dict(event=event, monotonic_ns=time.monotonic_ns(),
                                         round=self.round, **fields))+"\n")

    def begin_step(self, scheduler=None):
        self.client.check()  # Surface a late stream failure even on all-light rounds.
        if scheduler is not None:
            live = {r.request_id for name in ('running', 'waiting', 'skipped_waiting')
                    for r in getattr(scheduler, name, ())}
            for items in (self.seen, self.skipped, self.no_remote, self.bypassed):
                items.intersection_update(live)
            for mapping in (self.permits, self.generations):
                for rid in tuple(mapping):
                    if rid not in live:
                        del mapping[rid]
        self.round += 1
        self.pending_allocation.clear()
        self.full = time.monotonic() < self.full_until

    def metadata(self, request):
        return (request.sampling_params.extra_args or {}).get("storage_hint")

    def hint(self, request):
        hint = validate_hint(self.metadata(request))
        if request.request_id not in self.seen:
            self.seen.add(request.request_id)
            self.log("storage_hint_received", request_id=request.request_id, hint=hint)
        return hint

    def start_run(self, run_id):
        if self.run_id != run_id:
            self.run_id = run_id
            self.full = False
            self.full_until = 0.0

    def select_waiting(self, scheduler, queue):
        request = queue.peek_request()
        self.start_run((self.metadata(request) or {}).get('run_id'))
        return queue, request

    def pop_selected(self, queue, request):
        if request is queue.peek_request():
            return queue.pop_request()
        queue.remove_request(request)
        return request

    def allow(self, request, external_tokens=None):
        hint = self.hint(request)
        self.start_run(hint.get('run_id'))
        if external_tokens is None:
            # The existing gateway hint decides whether to acquire before the
            # external query. The query itself still determines actual hits.
            external_tokens = hint["estimated_remote_read_bytes"]
        rid = request.request_id
        # Rollback applies only to a permit acquired for THIS allocation call.
        # An async read may already have submitted IO in an earlier round.
        self.pending_allocation.discard(rid)
        if (not external_tokens or not hint["is_heavy_read"] or rid in self.permits
                or rid in self.no_remote or rid in self.bypassed):
            return True
        if self.full:
            if rid not in self.skipped:
                self.log("read_skipped_full", request_id=rid)
                self.skipped.add(rid)
            return False
        start = time.monotonic_ns()
        response = self.client.control("acquire", rid,
            acquisition_key=f"{rid}:allocation:{self.generations.get(rid, 0)}",
            load_attempt_id=1, storage_hint=hint)
        self.log("read_acquire_response", request_id=rid, start_ns=start,
                 duration_ns=time.monotonic_ns()-start, **response)
        if response.get('bypass'):
            self.bypassed.add(rid)
            self.log('read_admission_bypassed', request_id=rid, reason=response.get('reason'))
            return True
        if response["granted"]:
            self.full = False
            self.full_until = 0.0
            self.permits[rid] = response["permit_id"]
            self.pending_allocation.add(rid)
            return True
        if response.get("reason") != "full":
            raise RuntimeError(f"unexpected acquire response: {response}")
        self.full = True
        self.full_until = time.monotonic()+self.retry_interval
        return False

    def rollback(self, request):
        rid = request.request_id
        permit = self.permits.get(rid)
        if permit is None or rid not in self.pending_allocation:
            return
        response = self.client.control("rollback", rid, permit_id=permit)
        if response.get('bypass'):
            self.bypassed.add(rid)
            self.log('read_rollback_uncertain', request_id=rid, permit_id=permit)
        del self.permits[rid]
        self.pending_allocation.discard(rid)
        self.generations[rid] = self.generations.get(rid, 0)+1
        self.log("read_permit_rollback", request_id=rid, permit_id=permit)

    def resolved_no_remote(self, request):
        if (os.environ.get('SIM_STACK_ROUTING_SCORE_READY') and self.hint(request)['is_heavy_read']
                and request.request_id not in self.no_remote and request.request_id not in self.permits):
            reply = self.client.control('routing_ready',request.request_id)
            if reply.get('bypass'):
                self.log('routing_ready_degraded', request_id=request.request_id)
            self.no_remote.add(request.request_id)

    def verify_tier_lookup(self, request, external_tokens):
        """Record estimate error; admission keeps the original frozen profile."""
        if self.tier_kv_bytes_per_token is None:
            return
        expected_bytes = self.hint(request)['estimated_remote_read_bytes']
        if external_tokens * self.tier_kv_bytes_per_token != expected_bytes:
            self.log('tier_lookup_mismatch', request_id=request.request_id,
                     expected_read_bytes=expected_bytes,
                     actual_read_bytes=external_tokens*self.tier_kv_bytes_per_token)
            # A routing-time estimate can differ from the later lookup. Keep
            # the existing classification, permit and score; the connector's
            # actual hit count still drives KV allocation and execution.


def patch_schedule(original):
    source = inspect.getsource(original)
    if hashlib.sha256(source.encode()).hexdigest() not in (SCHEDULE_SHA256, SERVER_SCHEDULE_SHA256):
        raise RuntimeError("unrecognized Scheduler.schedule source; do not apply admission patch")
    tree = ast.parse(textwrap.dedent(source))
    fn = tree.body[0]
    fn.body.insert(0, ast.parse("self._read_gate.begin_step(self)").body[0])
    # Pin both boundaries: the same waiting admission path, earlier acquisition.
    loops = [node for node in ast.walk(fn) if isinstance(node, ast.While)
             and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr == "allocate_slots"
                     and any(k.arg == "new_computed_blocks" for k in n.keywords)
                     for n in ast.walk(node))]
    if len(loops) != 1:
        raise RuntimeError("expected one waiting allocation loop")
    loop = loops[0]
    queries = [node for node in ast.walk(loop) if isinstance(node, ast.If)
               and ast.unparse(node.test) == "self.connector is not None"
               and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr == "get_num_new_matched_tokens"
                       for n in ast.walk(node))]
    if len(queries) != 1:
        raise RuntimeError("expected one external KV query anchor")
    query = queries[0]

    class SelectWaiting(ast.NodeTransformer):
        def visit_Assign(self, node):
            if ast.unparse(node) == "request = request_queue.peek_request()":
                return ast.parse(
                    "request_queue, request = self._read_gate.select_waiting(self, request_queue)"
                ).body[0]
            return self.generic_visit(node)

        def visit_Call(self, node):
            if ast.unparse(node) == "request_queue.pop_request()":
                return ast.parse("self._read_gate.pop_selected(request_queue, request)", mode="eval").body
            return self.generic_visit(node)

    SelectWaiting().visit(loop)
    hook = ast.parse('''
if not self._read_gate.allow(request):
    self._read_gate.pop_selected(request_queue, request)
    step_skipped_waiting.prepend_request(request)
    continue
''').body[0]
    # An acquired permit must not survive an original pre-allocation exit.
    # Stop before connector.update_state_after_alloc: IO may be submitted there.
    allocation = [i for i, node in enumerate(loop.body)
                  if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                  and isinstance(node.value.func, ast.Attribute)
                  and node.value.func.attr == "allocate_slots"]
    if len(allocation) != 1:
        raise RuntimeError("expected one waiting allocation anchor")
    end = allocation[0] + 1
    if ast.unparse(loop.body[end].test) != "new_blocks is None":
        raise RuntimeError("allocation failure branch changed")
    query_index = next(i for i, node in enumerate(loop.body)
                       if any(n is query for n in ast.walk(node)))

    class RollbackExits(ast.NodeTransformer):
        def visit_Break(self, node):
            return [ast.parse("self._read_gate.rollback(request)").body[0], node]

        def visit_Continue(self, node):
            return [ast.parse("self._read_gate.rollback(request)").body[0], node]

    for node in loop.body[query_index:end+1]:
        RollbackExits().visit(node)
    query.body.insert(0, hook)
    query.body.append(ast.parse('''
self._read_gate.verify_tier_lookup(request, num_external_computed_tokens)
''').body[0])
    query.body.append(ast.parse('''
if num_external_computed_tokens == 0:
    self._read_gate.rollback(request)
    self._read_gate.resolved_no_remote(request)
''').body[0])
    from sim.stack.prefill_pairing import inject
    inject(tree, loop)
    ast.fix_missing_locations(tree)
    from tfs_runtime.scheduler_compat import compile_method
    result = compile_method(tree, original)
    result._storage_read_admission = True
    return result
