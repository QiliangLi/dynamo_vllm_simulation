"""Opt-in TP0 device events and per-rank prefix I/O observations for A2 paired."""
from collections import Counter, deque
from functools import wraps
import json
import os
from pathlib import Path
import threading
from time import monotonic_ns, sleep

from ._a2_customer.upstream.worker import extract_layer_index, logger


class Log:
    def __init__(self, folder, worker, rank, kind):
        self.identity = dict(worker=worker, rank=rank, pid=os.getpid())
        path = folder / f"{kind}-w{worker}-r{rank}-p{os.getpid()}.jsonl"
        self.file = path.open("x", encoding="utf-8")
        self.failed = False
        self.write("open", **self.identity, version=4, kind=kind, ns=monotonic_ns(),
                   boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip())
        self.file.flush()

    def write(self, event, **fields):
        if self.failed:
            return
        try:
            self.file.write(json.dumps(dict(event=event, **fields), separators=(",", ":")) + "\n")
        except OSError:
            # Leave this capture without a close record. Inference must keep running.
            self.failed = True
            logger.exception("[OD_PROFILE] write failed: %s", self.file.name)

    def close(self):
        self.write("close", **self.identity, ns=monotonic_ns())
        self.file.close()


class Compute:
    """Create device state in the model thread. Retire event pairs without layer syncs."""
    def __init__(self, log, npu):
        self.log, self.npu = log, npu
        self.device = npu.current_device()
        self.stream = npu.current_stream()
        self.pending = deque()
        self.layer = None
        self.anchor = self.calibrate("start")

    def mark(self):
        event = self.npu.Event(enable_timing=True)
        event.record(self.stream)
        return event

    def calibrate(self, name):
        lo = monotonic_ns()
        event = self.mark()
        event.synchronize()
        hi = monotonic_ns()
        self.log.write("anchor", name=name, lo=lo, hi=hi,
                       elapsed_ms=0 if name == "start" else self.anchor.elapsed_time(event))
        return event

    def record(self, name, start, end, **fields):
        self.pending.append((name, self.step, self.layer, start, end, fields))

    def drain(self):
        while self.pending and self.pending[0][4].query():
            name, step, layer, start, end, fields = self.pending.popleft()
            self.log.write(name, step=step, layer=layer, start_ms=self.anchor.elapsed_time(start),
                           end_ms=self.anchor.elapsed_time(end), duration_ms=start.elapsed_time(end), **fields)

    def finish(self):
        # stop is handled by a control thread, whose default NPU may differ.
        with self.npu.device(self.device):
            self.calibrate("stop")
            self.drain()
            if self.pending:
                raise RuntimeError("unresolved device events at capture stop")

    def observe(self, name, fn, *args, **kwargs):
        # A KV boundary splits the legacy compute segments. MoE is nested
        # inside those segments and must never be added to them.
        if self.npu.current_stream() != self.stream:
            self.log.write("error", step=self.step, layer=self.layer, reason=f"{name} stream changed")
            return fn(*args, **kwargs)
        start = self.mark()
        if name == "kv_wait":
            self.record("compute", self.part, start)
        call_ns = monotonic_ns()
        try:
            return fn(*args, **kwargs)
        finally:
            end_ns = monotonic_ns()
            end = self.mark()
            self.record(name, start, end, call_ns=call_ns, return_ns=end_ns)
            if name == "kv_wait":
                self.part = end


def step_details(out, prompts):
    for rid in out.finished_req_ids:
        prompts.pop(rid, None)
    cached = out.scheduled_cached_reqs
    hits = dict(zip(cached.req_ids, cached.num_computed_tokens))
    new = {}
    for r in out.scheduled_new_reqs:
        prompts[r.req_id] = len(r.prompt_token_ids) if r.prompt_token_ids is not None else None
        new[r.req_id] = r.num_computed_tokens
    return [dict(rid=rid, h=new.get(rid, hits.get(rid)), u=u,
                 kind="new" if rid in new else "cached", prompt_len=prompts.get(rid))
            for rid, u in out.num_scheduled_tokens.items()]


def packet_layout(offset, lengths, fragments, counts, first_layer):
    """Decode the actual descriptor interval in layer -> fragment -> request order."""
    blocks = sum(counts.values())
    start, stop = offset, offset + len(lengths)
    layer_bytes = {}
    selected = set()
    while start < stop:
        fragment, left = divmod(start, blocks)
        layer = first_layer + fragment // fragments
        n = min(stop - start, blocks - left)
        local = start - offset
        layer_bytes[layer] = layer_bytes.get(layer, 0) + sum(lengths[local:local + n])
        pos = 0
        for rid, count in counts.items():
            if pos < left + n and pos + count > left:
                selected.add(rid)
            pos += count
        start += n
    return layer_bytes, [rid for rid in counts if rid in selected]


class Session:
    def __init__(self, folder, worker, rank):
        self.folder = folder
        self.gets = Log(folder, worker, rank, "get")
        self.log = Log(folder, worker, rank, "compute") if rank == 0 else None
        self.compute = None
        self.step = 0
        self.prompts = {}
        self.layer = -1
        self.io = []

    def begin(self, out):
        self.step += 1
        self.save = Counter()
        if self.log:
            if self.compute is None:
                import torch
                self.compute = Compute(self.log, torch.npu)
            self.compute.drain()
            self.compute.step = self.step
            self.log.write("step", step=self.step, requests=out.num_scheduled_tokens,
                           details=step_details(out, self.prompts), begin_ns=monotonic_ns())

    def plan(self, worker, meta):
        self.counts = {rid: len(r.storage_hit_block_ids[1]) for rid, r in meta.request_meta.items()
                       if r.storage_hit_block_ids[1]}
        self.first = worker._start_layer
        self.fragments = len(worker._xds_fragments)
        blocks = sum(self.counts.values())
        self.gets.write("load_plan", step=self.step, requests=list(self.counts),
                        hit_blocks=blocks, layers=worker._kv_cache_layer_num, tp_size=worker._tp_size,
                        bytes=blocks * sum(worker._len_cache) * worker._kv_cache_layer_num)

    def end(self):
        if self.log:
            self.log.write("step_end", step=self.step, ns=monotonic_ns())
        self.gets.write("save_step", step=self.step, **self.save)
        # Serialize only after the forward has drained its GETs. No disk writes
        # or per-descriptor bookkeeping inside the customer's submit thread.
        for record in self.io:
            if record[0] == "get_submit":
                _, io, io_id, sizes, ns, end, ret = record
                layers, requests = packet_layout(int(io.rsplit("_", 1)[1]), sizes,
                                                  self.fragments, self.counts, self.first)
                self.gets.write("get_submit", step=self.step, io=io, io_id=io_id,
                                bytes=sum(layers.values()), descriptors=len(sizes),
                                layers=list(layers), layer_bytes=layers, requests=requests,
                                ns=ns, return_ns=end, submit_ret=ret)
            else:
                _, io, sizes, layer, prefix, ns, end, ok = record
                size = sum(sizes)
                self.gets.write("get_wait", step=self.step, io=io, layer=layer, bytes=size,
                                prefix_wait_call_ns=prefix, call_ns=ns, return_ns=end, ok=ok)
                self.gets.write("get_ready" if ok else "get_failed", step=self.step, io=io,
                                ns=end, bytes=size, ok=ok, bound="upper")
        self.io.clear()

    def close(self):
        if self.compute:
            self.compute.finish()
        if self.log:
            self.log.close()
        self.gets.close()


class Probe:
    def __init__(self, worker, rank, ctrl):
        self.worker, self.rank = worker, rank
        self.ctrl = ctrl
        self.session = self.active = None
        self.lock = threading.Lock()
        self.last = None

    def update(self):
        start = self.ctrl / f"worker{self.worker}.start"
        stop = self.ctrl / f"worker{self.worker}.stop"
        if not start.exists():
            return
        key = start.stat().st_mtime_ns, stop.stat().st_mtime_ns if stop.exists() else -1
        if self.last == key:
            return
        folder = Path(start.read_text(encoding="utf-8").strip())
        closing = key[1] >= key[0] and stop.read_text(encoding="utf-8").strip() == str(folder)
        with self.lock:
            self.last = key
            if self.session and (self.session.folder != folder or closing):
                old, self.session = self.session, None
                old.close()
            if not closing and not self.session:
                self.session = Session(folder, self.worker, self.rank)

    def watch(self):
        while True:
            try:
                self.update()
            except Exception:
                logger.exception("[OD_PROFILE] control failed")
            sleep(.2)

    def hook_runner(self, runner):
        execute = runner.execute_model

        @wraps(execute)
        def execute_model(model, scheduler_output, *args, **kwargs):
            if not self.session or not scheduler_output.total_num_scheduled_tokens:
                return execute(model, scheduler_output, *args, **kwargs)
            with self.lock:
                session = self.session
                if not session or session.gets.failed or (session.log and session.log.failed):
                    return execute(model, scheduler_output, *args, **kwargs)
                session.begin(scheduler_output)
                self.active = session
                try:
                    return execute(model, scheduler_output, *args, **kwargs)
                finally:
                    self.active = None
                    session.end()
        runner.execute_model = execute_model

    def hook_compute(self, decoder, operator):
        forward = decoder.forward
        route = operator.npu_moe_init_routing

        @wraps(forward)
        def layer(model, *args, **kwargs):
            c = self.active.compute if self.active else None
            if c is None:
                return forward(model, *args, **kwargs)
            c.layer = model.layer_idx
            c.part = c.mark()
            try:
                return forward(model, *args, **kwargs)
            finally:
                c.record("compute", c.part, c.mark())
                c.layer = None

        @wraps(route)
        def moe(*args, **kwargs):
            c = self.active.compute if self.active else None
            if c is None or c.layer is None:
                return route(*args, **kwargs)
            return c.observe("moe", route, *args, **kwargs)

        decoder.forward = layer
        operator.npu_moe_init_routing = staticmethod(moe)

    def hook_worker(self, worker):
        begin, submit = worker._begin_batch, worker._submit_xds
        wait, reap = worker._wait_xds, worker._wait_for_prefix_packet
        wait_layer = worker.wait_for_layer_load
        reserve, join = worker._xds_budget.reserve, worker._save_queue.join
        finish, notify = worker.wait_for_save, worker._send_save_complete_layer_to_scheduler

        def timed(field, fn, *args, **kwargs):
            s = self.active
            if not s:
                return fn(*args, **kwargs)
            start = monotonic_ns()
            try:
                return fn(*args, **kwargs)
            finally:
                s.save[field] += monotonic_ns() - start

        def reserve_slots(count, *, exact=False):
            # In the pinned customer connector only PUT calls reserve(exact=True).
            return timed("put_reserve_ns" if exact else "get_reserve_ns", reserve, count, exact=exact)

        def join_save():
            s = self.active
            if not s:
                return join()
            s.save["joins"] += 1
            # The parent has already drained GET. Bracket only the save queue,
            # on the existing compute stream, with no additional synchronize().
            if s.compute and s.save["planned_put_bytes"]:
                return s.compute.observe("save_join", timed, "join_ns", join)
            return timed("join_ns", join)

        def begin_batch(*, has_load):
            s = self.active
            if s:
                meta = worker._next_metadata
                blocks = sum(len(r.persistent_block_ids[1]) for r in meta.request_meta.values())
                s.save["planned_put_bytes"] += blocks * sum(worker._len_cache) * worker._kv_cache_layer_num
                if has_load:
                    s.plan(worker, meta)
            return begin(has_load=has_load)

        def submit_xds(io, stream_id, *, write=False):
            s = self.active
            if s and write and "_prefix_save_" in io.batch_io_name:
                result = timed("put_submit_ns", submit, io, stream_id, write=True)
                s.save["put_submits"] += 1
                return result
            if not s or write or "_prefix_load_" not in io.batch_io_name:
                return submit(io, stream_id, write=write)
            ns = monotonic_ns()
            ret = -1
            try:
                result = submit(io, stream_id, write=write)
                ret = 0
                return result
            finally:
                s.io.append(("get_submit", io.batch_io_name, io.io_id, io.length_list,
                             ns, monotonic_ns(), ret))

        def wait_packet(batch):
            if self.active:
                self.active.prefix = monotonic_ns()
            return reap(batch)

        def wait_xds(io, stream_id, *, record_event=None):
            s = self.active
            if s and "_prefix_save_" in io.batch_io_name:
                result = timed("put_wait_ns", wait, io, stream_id, record_event=record_event)
                ret, statuses = result
                s.save["put_waits"] += 1
                if ret == 0 and (statuses is None or not any(v > 0 for v in statuses)):
                    s.save["put_bytes"] += sum(io.length_list)
                else:
                    s.save["put_failed"] += 1
                return result
            if not s or "_prefix_load_" not in io.batch_io_name:
                return wait(io, stream_id, record_event=record_event)
            ns = monotonic_ns()
            result = None
            try:
                result = wait(io, stream_id, record_event=record_event)
                return result
            finally:
                end = monotonic_ns()
                ok = result is not None and result[0] == 0 and (
                    result[1] is None or not any(v > 0 for v in result[1]))
                s.io.append(("get_wait", io.batch_io_name, io.length_list, s.layer,
                             s.prefix, ns, end, ok))

        def wait_for_layer_load(layer_name):
            s = self.active
            if not s:
                return wait_layer(layer_name)
            s.layer = extract_layer_index(layer_name)
            try:
                c = s.compute
                if c is None or c.layer is None:
                    return wait_layer(layer_name)
                return c.observe("kv_wait", wait_layer, layer_name)
            finally:
                s.layer = -1

        worker._begin_batch = begin_batch
        worker._xds_budget.reserve = reserve_slots
        worker._save_queue.join = join_save
        worker.wait_for_save = lambda: timed("finish_ns", finish)
        worker._send_save_complete_layer_to_scheduler = lambda *a, **kw: timed("notify_ns", notify, *a, **kw)
        worker._submit_xds = submit_xds
        worker._wait_for_prefix_packet = wait_packet
        worker._wait_xds = wait_xds
        worker.wait_for_layer_load = wait_for_layer_load


def install(worker):
    from vllm_ascend.worker.model_runner_v1 import NPUModelRunner
    index = int(os.getenv("WORKER_TIMELINE_WORKER", os.getenv("DYN_TFS_WORKER_INDEX", "0")))
    ctrl = Path(os.environ.get("WORKER_TIMELINE_CTRL") or "/tmp/od_inflight_profile_ctrl")
    probe = Probe(index, worker._tp_rank, ctrl)
    if worker._tp_rank == 0:
        from vllm.model_executor.models.minimax_m2 import MiniMaxM2DecoderLayer
        from vllm_ascend.device.device_op import DeviceOperator
        probe.hook_compute(MiniMaxM2DecoderLayer, DeviceOperator)
    probe.hook_worker(worker)
    probe.hook_runner(NPUModelRunner)
    threading.Thread(target=probe.watch, daemon=True, name="od_timeline").start()
    logger.info("[OD_PROFILE] ready worker=%d rank=%d ctrl=%s", index, worker._tp_rank, ctrl)
