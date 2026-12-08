"""Select an opt-in read/compute mix in the native FCFS prefill scheduler."""
import ast
from dataclasses import dataclass
import inspect
import os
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
    total_compute_s: float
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


def patch_waiting_batch(tree):
    loop, = (node for node in ast.walk(tree) if isinstance(node, ast.While)
             and any(isinstance(item, ast.Assign) and ast.unparse(item)
                     == "request = request_queue.peek_request()" for item in node.body))
    pick, = (index for index, node in enumerate(loop.body)
             if ast.unparse(node) == "request = request_queue.peek_request()")
    accepted, = (index for index, node in enumerate(loop.body)
                 if ast.unparse(node) == "request.num_computed_tokens = num_computed_tokens")
    loop.body.insert(accepted + 1, ast.parse(
        "prefill_batch.add(num_computed_tokens, num_new_tokens, num_external_computed_tokens, request_queue, request)"
    ).body[0])
    for node in ast.walk(loop):
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "request_queue.pop_request":
            node.func = ast.Attribute(ast.Name("prefill_batch", ast.Load()), "take", ast.Load())
            node.args = [ast.Name("request_queue", ast.Load()), ast.Name("request", ast.Load())]
    loop.body[pick:pick + 1] = ast.parse("""
if prefill_batch is None:
    prefill_batch = self._new_prefill_batch(scheduled_running_reqs, num_scheduled_tokens)
request = prefill_batch.select_request(request_queue, token_budget)
if request is None:
    break
""").body
    body = tree.body[0].body
    result, = (index for index, node in enumerate(body)
               if ast.unparse(node) == "return scheduler_output")
    if os.environ["SIM_PAIRING_VERSION"] in ("v2.3", "v2.4.1"):
        body.insert(result, ast.parse("if prefill_batch is not None: prefill_batch.finish_aging(num_scheduled_tokens)").body[0])
        result += 1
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


def stage_bandwidth_report(scheduler, output, batch):
    metadata = output.kv_connector_metadata
    demand = batch.read_bytes / batch.compute_s if metadata.loads else 0.0
    metadata.prefill_bandwidth = demand, scheduler._batch_cached_Bps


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
    scheduler_class._report_prefill_bandwidth = (
        stage_bandwidth_report if os.environ["SIM_PAIRING_VERSION"] in ("v2.4.1", "v2.5.0") else report_bandwidth
    )
    scheduler_class._refresh_completed_prefill_bandwidth = refresh_completed_bandwidth
    from sim.stack.pairing_v2 import PrefillBatchV2

    def new_batch(scheduler, running, scheduled_tokens):
        return PrefillBatchV2(scheduler, running, scheduled_tokens)

    scheduler_class._new_prefill_batch = new_batch
    if config["admission"].get("placement") != "scheduler":
        original = scheduler_class.schedule
        tree = ast.parse(textwrap.dedent(inspect.getsource(original)))
        patch_waiting_batch(tree)
        from sim.stack.slot_audit import instrument
        instrument(tree, True)
        scheduler_class.schedule = compile_method(tree, original)
    from sim.stack.hint_profile import install_hint_profiles
    install_hint_profiles(scheduler_class, Profile)
