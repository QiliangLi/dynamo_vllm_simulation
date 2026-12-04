"""Select an opt-in read/compute mix in the native FCFS prefill scheduler."""
import ast
from dataclasses import dataclass
import inspect
from time import perf_counter_ns
import os
from sim.stack.anchor import oldest_heavy
from sim.stack.heavy_threshold import heavy_threshold
from itertools import islice
import textwrap

from sim.compute_time import get_compute_time_model
from sim.stack.scheduler_compat import compile_method

WINDOW = 128
INITIAL_BPS = 18e9
MAX_HEAVY_READS = 2
MAX_HEAD_OVERTAKES = WINDOW


@dataclass(frozen=True)
class Profile:
    cached_tokens: int
    first_tokens: int
    read_bytes: int
    first_compute_s: float
    total_compute_s: float | None
    demand_Bps: float


class PrefillBatch:
    def __init__(self, scheduler, running, scheduled_tokens):
        self.scheduler = scheduler
        self.compute = scheduler._batch_compute
        self.bytes_per_token = scheduler._batch_bytes_per_token
        self.fair_share = scheduler._batch_fair_share
        self.target_Bps = scheduler._batch_cached_Bps
        self.layers = scheduler._batch_layers
        self.read_latency_s = scheduler._batch_read_latency_s
        self.read_startup = scheduler._batch_read_startup
        self.shapes = [(r.num_computed_tokens, scheduled_tokens[r.request_id]) for r in running]
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes = 0
        self.heavy_reads = 0
        self.threshold = None

    def duration(self, cached, tokens):
        return self.batch_duration([(cached, tokens)])

    def batch_duration(self, shapes):
        return self.compute.estimate_step(shapes)["duration_s"]

    def service_s(self, compute_s, read_bytes):
        if not read_bytes:
            return compute_s
        read_s = read_bytes / self.target_Bps
        startup_s = self.read_latency_s
        if self.read_startup == "per_layer":
            read_s += self.layers * self.read_latency_s
            startup_s = 0.0
        # One-layer lookahead overlaps the shorter phase on all but one layer.
        return max(compute_s, read_s) + min(compute_s, read_s) / self.layers + startup_s

    def profile(self, request):
        hints = getattr(self.scheduler, "_batch_hint_profiles", None)
        if hints is not None:
            return hints.profile(request)
        # The server's simulated disk hit set is frozen for the entire run.
        profile = getattr(request, "_prefill_batch_profile", None)
        if profile is None:
            completed = request.num_computed_tokens
            remote = 0 if completed else self.scheduler.connector.estimate_remote_tokens(request)
            cached = completed + remote
            remaining = request.num_prompt_tokens - cached
            limit = self.scheduler.max_num_scheduled_tokens
            first_tokens = min(limit, remaining)
            first_s = self.duration(cached, first_tokens)
            total_s = first_s + sum(self.duration(cached + offset, min(limit, remaining - offset))
                                    for offset in range(limit, remaining, limit))
            read_bytes = remote * self.bytes_per_token
            profile = Profile(cached, first_tokens, read_bytes, first_s, total_s,
                              read_bytes / first_s if read_bytes else 0.0)
            request._prefill_batch_profile = profile
        return profile

    def is_heavy(self, request, demand_Bps):
        return demand_Bps > 0 and demand_Bps >= self.threshold

    def select(self, queue, token_budget):
        head = queue.peek_request()
        candidates = list(islice(queue, WINDOW))
        eligible = [r for r in candidates
                    if not (r.num_preemptions or r.num_output_tokens or r.has_encoder_inputs)]
        if self.threshold is None:
            hints = getattr(self.scheduler, "_batch_hint_profiles", None)
            if hints is not None and hints.log:
                threshold_start = perf_counter_ns()
            self.threshold = heavy_threshold((self.profile(r).demand_Bps for r in eligible), self.fair_share)
            if hints is not None and hints.log:
                hints.threshold_ns += perf_counter_ns() - threshold_start
                hints.threshold_calls += 1
        if not self.heavy_reads and not any(
                self.is_heavy(r, self.profile(r).demand_Bps) for r in eligible):
            return True  # Native FCFS handles the head, including chunking and allocation.
        if head.num_preemptions or head.num_output_tokens or head.has_encoder_inputs:
            return self.compute_s == 0
        current_s = self.service_s(self.compute_s, self.read_bytes)
        oldest = min(candidates, key=lambda r: r.arrival_time)
        must_run_oldest = getattr(oldest, "_prefill_head_overtakes", 0) >= MAX_HEAD_OVERTAKES
        if must_run_oldest and self.compute_s:
            return False
        chosen = oldest if must_run_oldest else None
        if chosen is None and self.compute_s == 0:
            chosen = oldest_heavy(self, eligible)
        if chosen is None:
            options = []
            for request in eligible:
                profile = self.profile(request)
                heavy = self.is_heavy(request, profile.demand_Bps)
                if self.compute_s == 0:
                    priority = profile.read_bytes if heavy else profile.total_compute_s
                    score = (not heavy, -priority, request.arrival_time)
                else:
                    if profile.first_tokens > token_budget:
                        continue
                    if heavy and self.heavy_reads >= MAX_HEAVY_READS:
                        continue
                    if not self.heavy_reads and not heavy:
                        continue
                    separate_s = current_s + self.service_s(profile.first_compute_s, profile.read_bytes)
                    shape = (profile.cached_tokens, profile.first_tokens)
                    mixed_compute_s = self.batch_duration([*self.shapes, shape])
                    mixed_s = self.service_s(mixed_compute_s,
                                             self.read_bytes + profile.read_bytes)
                    saved_s = separate_s - mixed_s
                    if saved_s <= 1e-9:
                        continue
                    score = (-saved_s, mixed_s, request.arrival_time)
                options.append((score, request))
            if not options:
                return False
            chosen = min(options, key=lambda item: item[0])[1]
        if chosen is not oldest:
            oldest._prefill_head_overtakes = getattr(oldest, "_prefill_head_overtakes", 0) + 1
        if chosen is not head:
            if hasattr(queue, "move_candidate_to_front"):
                queue.move_candidate_to_front(chosen)
            else:
                queue.remove_request(chosen)
                queue.appendleft(chosen)
        return True

    def add(self, request, computed_tokens, new_tokens, remote_tokens):
        compute_s = self.duration(computed_tokens, new_tokens)
        read_bytes = remote_tokens * self.bytes_per_token
        self.shapes.append((computed_tokens, new_tokens))
        self.compute_s = self.batch_duration(self.shapes)
        self.read_bytes += read_bytes
        demand = read_bytes / compute_s if read_bytes else 0.0
        heavy = self.is_heavy(request, demand)
        self.heavy_reads += heavy


def patch_waiting_batch(tree):
    loop, = (node for node in ast.walk(tree) if isinstance(node, ast.While)
             and any(isinstance(item, ast.Assign) and ast.unparse(item)
                     == "request = request_queue.peek_request()" for item in node.body))
    pick, = (index for index, node in enumerate(loop.body)
             if ast.unparse(node) == "request = request_queue.peek_request()")
    accepted, = (index for index, node in enumerate(loop.body)
                 if ast.unparse(node) == "request.num_computed_tokens = num_computed_tokens")
    loop.body.insert(accepted + 1, ast.parse(
        "prefill_batch.add(request, num_computed_tokens, num_new_tokens, num_external_computed_tokens)"
    ).body[0])
    loop.body[pick:pick] = ast.parse("""
if prefill_batch is None:
    prefill_batch = self._new_prefill_batch(scheduled_running_reqs, num_scheduled_tokens)
if not prefill_batch.select(request_queue, token_budget):
    break
""").body
    body = tree.body[0].body
    result, = (index for index, node in enumerate(body)
               if ast.unparse(node) == "return scheduler_output")
    body.insert(result, ast.parse("self._report_prefill_bandwidth(scheduler_output, prefill_batch)").body[0])
    body[:0] = ast.parse("self._refresh_completed_prefill_bandwidth()\nprefill_batch = None").body


def refresh_completed_bandwidth(scheduler):
    from sim.stack import executor
    runner = executor.CURRENT._layer_runner if executor.CURRENT is not None else None
    if runner is not None and runner.completed_estimates:
        scheduler._batch_cached_Bps = runner.completed_estimates.pop()


def report_bandwidth(scheduler, output, batch):
    connector = scheduler.connector
    loads = output.kv_connector_metadata.loads
    demand = batch.read_bytes / batch.compute_s if loads else 0.0
    scheduler._batch_cached_Bps = connector.client.report_prefill_bandwidth(
        connector.worker_id, loads, demand, scheduler._batch_cached_Bps)


def install(scheduler_class, config):
    from sim.stack.layerwise import layer_spec
    storage = config["storage"]
    if (config["compute"]["mode"] != "prefill_fit" or config["policy"] != "fcfs"
            or config["scheduler"] != "upstream" or not config.get("server_dynamo")
            or config.get("enable_prefix_caching") or config.get("cache_model") == "first_seen"
            or config["kv_transfer_mode"] != "layer_pipeline"):
        raise ValueError("prefill batching requires the server-aligned CPU MiniMax FCFS prefill stack")
    scheduler_class._batch_compute = get_compute_time_model(config["compute"])
    scheduler_class._batch_bytes_per_token = storage["kv_bytes_per_token"]
    scheduler_class._batch_fair_share = storage["shared_link_Bps"] / config["workers"]
    spec = layer_spec(config)
    scheduler_class._batch_layers = spec["layers"]
    scheduler_class._batch_read_latency_s = storage["read_latency_s"]
    scheduler_class._batch_read_startup = spec["startup"]
    scheduler_class._batch_cached_Bps = INITIAL_BPS
    scheduler_class._report_prefill_bandwidth = report_bandwidth
    scheduler_class._refresh_completed_prefill_bandwidth = refresh_completed_bandwidth
    def new_batch(scheduler, running, scheduled_tokens):
        return PrefillBatch(scheduler, running, scheduled_tokens)

    scheduler_class._new_prefill_batch = new_batch
    if config["admission"].get("placement") != "scheduler":
        original = scheduler_class.schedule
        tree = ast.parse(textwrap.dedent(inspect.getsource(original)))
        patch_waiting_batch(tree)
        from sim.stack.slot_audit import instrument
        instrument(tree, True)
        scheduler_class.schedule = compile_method(tree, original)
    hint_profile = os.getenv("SIM_PREFILL_HINT_PROFILE")
    if hint_profile:
        from sim.stack.hint_profile import install_hint_profiles
        install_hint_profiles(scheduler_class, Profile)
