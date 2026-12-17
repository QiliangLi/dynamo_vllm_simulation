"""Summarize a closed TP2, 16-layer capture without combining device and host clocks."""

from bisect import bisect_right
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
from statistics import mean


PACKET_FIELDS = ("worker rank step io io_id bytes first_layer last_layer layer_bytes requests "
                 "submit_ns submit_return_ns wait_layer prefix_wait_call_ns wait_call_ns wait_return_ns "
                 "submit_us before_wait_us host_wait_us").split()


def records(folder, kind, worker, rank):
    pattern = f"{kind}-w{worker}-r{rank}-p*.jsonl"
    paths = list(folder.glob(pattern))
    if len(paths) != 1:
        raise ValueError(f"expected one {pattern}, found {len(paths)}")
    path = paths[0]
    with path.open(encoding="utf-8") as stream:
        first = json.loads(next(stream, "{}"))
        if (first.get("event"), first.get("worker"), first.get("rank")) != ("open", worker, rank):
            raise ValueError(f"{path.name} invalid open record")
        closed = False
        for line in stream:
            row = json.loads(line)
            if closed or row["event"] in ("open", "error", "compute_aborted", "get_failed"):
                raise ValueError(f"{path.name} unexpected record {row}")
            if row["event"] == "close":
                closed = True
            else:
                yield row
        if not closed:
            raise ValueError(f"{path.name} not closed")


def get_packets(folder, worker, rank, steps):
    submits, waits, plans, saves = {}, {}, {}, {}
    indices = {"get_submit": submits, "get_wait": waits, "load_plan": plans, "save_step": saves}
    for row in records(folder, "get", worker, rank):
        name = row["event"]
        if name not in indices:
            continue
        key = row["step"] if name in ("load_plan", "save_step") else (row["step"], row["io"])
        index = indices[name]
        if row["step"] not in steps or key in index:
            raise ValueError(f"w{worker} TP{rank} unknown step or duplicate {name} {key}")
        index[key] = row
    if submits.keys() != waits.keys():
        raise ValueError(f"w{worker} TP{rank} unmatched GET {next(iter(submits.keys() ^ waits.keys()))}")

    by_layer = Counter()
    packets = []
    for (step, io), submit in submits.items():
        wait = waits[step, io]
        parts = {int(i): n for i, n in submit["layer_bytes"].items()}
        if (submit["submit_ret"] not in (0, None) or wait["ok"] is not True or
                not parts or sorted(parts) != sorted(set(submit["layers"])) or
                any(not 0 <= i < 16 or n <= 0 for i, n in parts.items()) or
                sum(parts.values()) != submit["bytes"] or wait["bytes"] != submit["bytes"] or
                not submit["ns"] <= submit["return_ns"] <= wait["call_ns"] <= wait["return_ns"]):
            raise ValueError(f"w{worker} TP{rank} step={step} invalid GET {io}")
        for layer, size in parts.items():
            by_layer[step, layer] += size
        prefix = wait.get("prefix_wait_call_ns")
        packets.append(dict(worker=worker, rank=rank, step=step, io=io, io_id=submit["io_id"],
                            bytes=submit["bytes"], first_layer=min(parts), last_layer=max(parts),
                            layer_bytes=json.dumps(parts), requests=json.dumps(submit["requests"]),
                            submit_ns=submit["ns"], submit_return_ns=submit["return_ns"],
                            wait_layer=wait["layer"], prefix_wait_call_ns=prefix,
                            wait_call_ns=wait["call_ns"], wait_return_ns=wait["return_ns"],
                            submit_us=(submit["return_ns"]-submit["ns"])/1000,
                            before_wait_us="" if prefix is None else (wait["call_ns"]-prefix)/1000,
                            host_wait_us=(wait["return_ns"]-wait["call_ns"])/1000))
    for step in steps:
        expected = plans[step]["bytes"] if step in plans else 0
        if any(by_layer[step, layer] * 16 != expected for layer in range(16)):
            raise ValueError(f"w{worker} TP{rank} step={step} GET bytes differ from load plan")
    return packets, by_layer, saves


def device_ms(row):
    # The difference of two timestamps far from the origin loses precision on long replays.
    width = row.get("duration_ms", row["end_ms"] - row["start_ms"])
    if not math.isfinite(width) or width < 0:
        raise ValueError(f"invalid device interval {row}")
    return width


def get_overlap(anchors, tp0):
    """Map device marks to the host timeline. Overlap alone cannot establish blocking."""
    if not {"start", "stop"} <= anchors.keys():
        return lambda _: None
    start, stop = anchors["start"], anchors["stop"]
    left = (start["lo"] + start["hi"]) // 2
    right = (stop["lo"] + stop["hi"]) // 2
    if right <= left or stop["elapsed_ms"] <= start["elapsed_ms"]:
        raise ValueError("invalid device clock calibration")
    scale = (right - left) / (stop["elapsed_ms"] - start["elapsed_ms"])
    intervals = []
    for a, b in sorted((p["wait_call_ns"], p["wait_return_ns"]) for p in tp0):
        if intervals and a <= intervals[-1][1]:
            intervals[-1][1] = max(b, intervals[-1][1])
        else:
            intervals.append([a, b])
    ends = [b for _, b in intervals]

    def overlap(moe):
        total_ns = 0
        for row in moe:
            a, b = (left + round((row[k] - start["elapsed_ms"]) * scale)
                    for k in ("start_ms", "end_ms"))
            for i in range(bisect_right(ends, a), len(intervals)):
                x, y = intervals[i]
                if x >= b:
                    break
                total_ns += min(b, y) - max(a, x)
        return total_ns / 1000

    return overlap


def collect(folder, worker):
    steps, ends, anchors = {}, set(), {}
    join_ms = {}
    events = defaultdict(list)
    for row in records(folder, "compute", worker, 0):
        name = row["event"]
        if name == "anchor":
            anchors[row["name"]] = row
            continue
        step = row["step"]
        if name == "step" and step not in steps:
            steps[step] = row
        elif name == "step_end" and step not in ends:
            ends.add(step)
        elif name == "save_join" and step not in join_ms:
            join_ms[step] = device_ms(row)
        elif name in ("compute", "kv_wait", "moe") and 0 <= row["layer"] < 16:
            events[step, row["layer"], name].append(row)
        else:
            raise ValueError(f"w{worker} unexpected compute record {row}")
    if steps.keys() != ends or any(step not in steps for step, _, _ in events):
        raise ValueError(f"w{worker} unmatched steps")

    packets, sizes, tp0 = get_packets(folder, worker, 0, steps)
    other, sizes1, tp1 = get_packets(folder, worker, 1, steps)
    if sizes != sizes1:
        raise ValueError(f"w{worker} TP0/TP1 per-layer GET bytes differ")
    overlap = get_overlap(anchors, packets)
    packets.extend(other)
    saves = []
    if tp0 or tp1 or join_ms:
        if tp0.keys() != steps.keys() or tp1.keys() != steps.keys():
            raise ValueError(f"w{worker} missing rank or step in PUT capture")
        for step, batch in steps.items():
            rows = tp0[step], tp1[step]
            planned = rows[0].get("planned_put_bytes", 0)
            if bool(planned) != (step in join_ms):
                raise ValueError(f"w{worker} step={step} inconsistent PUT device markers")
            for rank, row in enumerate(rows):
                if (row.get("planned_put_bytes", 0) != planned or row.get("put_failed") or
                        row.get("put_bytes", 0) != planned or
                        row.get("put_submits", 0) != row.get("put_waits", 0) or
                        (planned and row.get("joins") != 1)):
                    raise ValueError(f"w{worker} TP{rank} step={step} incomplete PUT {row}")
                saves.append(dict(worker=worker, step=step, rank=rank,
                                  scheduled_tokens=sum(batch["requests"].values()),
                                  read_bytes=sizes[step, 0]*16, put_bytes=planned,
                                  put_packets=row.get("put_waits", 0),
                                  device_join_ms=join_ms.get(step, 0) if rank == 0 else None,
                                  **{k+"_ms": row.get(k+"_ns", 0)/1e6 for k in
                                     ("get_reserve", "put_reserve", "put_submit", "put_wait",
                                      "notify", "join", "finish")}))

    layers, moe_times = [], []
    for step, batch in steps.items():
        before = len(moe_times)
        for i in range(16):
            compute = events[step, i, "compute"]
            waits = events[step, i, "kv_wait"]
            moe = events[step, i, "moe"]
            if not compute or (sizes[step, i] and not waits):
                raise ValueError(f"w{worker} step={step} layer={i} missing compute or KV boundary")
            times = [device_ms(r) * 1000 for r in moe]
            moe_times.extend(times)
            layers.append(dict(worker=worker, step=step, layer=i, batch_size=len(batch["requests"]),
                               scheduled_tokens=sum(batch["requests"].values()), requests=json.dumps(batch["requests"]),
                               read_bytes=sizes[step, i] + sizes1[step, i],
                               compute_ms=sum(map(device_ms, compute)), kv_wait_ms=sum(map(device_ms, waits)),
                               kv_wait_host_us=sum(r["return_ns"] - r["call_ns"] for r in waits)/1000,
                               moe_calls=len(moe), moe_us=sum(times) if times else "",
                               moe_get_wait_overlap_us=overlap(moe) if times else "",
                               moe_host_us=sum(r["return_ns"] - r["call_ns"] for r in moe)/1000 if times else "",
                               moe_host_call_ns=min((r["call_ns"] for r in moe), default=""),
                               moe_host_return_ns=max((r["return_ns"] for r in moe), default=""),
                               moe_start_ms=min((r["start_ms"] for r in moe), default=""),
                               moe_end_ms=max((r["end_ms"] for r in moe), default="")))
        if len(moe_times) == before:
            raise ValueError(f"w{worker} step={step} no MoE routing recorded")
    return layers, packets, moe_times, saves


def write_metrics(saves):
    if not saves:
        return {}
    def device(rows):
        return sum(r["device_join_ms"] for r in rows if r["rank"] == 0)

    return dict(put_bytes=sum(r["put_bytes"] for r in saves),
                put_steps=sum(r["rank"] == 0 and r["put_bytes"] > 0 for r in saves),
                device_join_ms=device(saves),
                zero_read_device_join_ms=device(r for r in saves if not r["read_bytes"]),
                host_by_rank=[{k: sum(r[k] for r in saves if r["rank"] == rank)
                               for k in saves[0] if k.endswith("_ms") and k != "device_join_ms"}
                              for rank in (0, 1)])


def metrics(layers, packets, moe_times):
    overlaps = [r["moe_get_wait_overlap_us"] for r in layers if r["moe_calls"]]
    overlap_us = sum(overlaps) if None not in overlaps else None
    first_ms = sum(r["kv_wait_ms"] for r in layers if r["layer"] == 0)
    later_ms = sum(r["kv_wait_ms"] for r in layers if r["layer"] > 0)
    compute_ms = sum(r["compute_ms"] for r in layers)
    # MoE is already inside the compute interval. Transfer only its GET overlap.
    total_kv_wait_ms = net_compute_ms = None
    if overlap_us is not None:
        total_kv_wait_ms = first_ms + later_ms + overlap_us / 1000
        net_compute_ms = compute_ms - overlap_us / 1000
    return dict(steps=len(layers)//16,
                read_steps=sum(r["layer"] == 0 and r["read_bytes"] > 0 for r in layers),
                packets=len(packets),
                cross_layer_packets=sum(p["first_layer"] != p["last_layer"] for p in packets),
                read_bytes=sum(p["bytes"] for p in packets),
                compute_ms=compute_ms, net_compute_ms=net_compute_ms,
                first_wait_ms=first_ms, later_wait_ms=later_ms, total_kv_wait_ms=total_kv_wait_ms,
                moe_calls=len(moe_times), moe_mean_us=mean(moe_times) if moe_times else None,
                moe_get_wait_overlap_us=overlap_us,
                moe_p95_us=sorted(moe_times)[math.ceil(len(moe_times)*.95)-1] if moe_times else None)


def summarize(folder: Path, workers: list[int]):
    folder = Path(folder)
    report = folder / "summary.json"
    layers, packets, times, per_worker, saves = [], [], [], [], []
    try:
        if not workers or len(workers) != len(set(workers)):
            raise ValueError("select each worker once")
        for worker in workers:
            rows, ios, moe, writes = collect(folder, worker)
            per_worker.append(dict(worker=worker, **metrics(rows, ios, moe), **write_metrics(writes)))
            saves.extend(writes)
            layers.extend(rows)
            packets.extend(ios)
            times.extend(moe)
        if not layers:
            raise ValueError("未捕获任何计算步，请检查回放请求和 worker 选择")
        if saves and len(saves) != 2 * (len(layers) // 16):
            raise ValueError("不同 worker 使用了不同版本的写入探针")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report.write_text(json.dumps(dict(status="error", error=str(exc)), ensure_ascii=False), encoding="utf-8")
        raise SystemExit(f"采集校验失败，{exc}") from exc
    summary = dict(status="ok", workers=per_worker,
                   total=dict(**metrics(layers, packets, times), **write_metrics(saves)))
    report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for name, data in (("layers", layers), ("packets", packets), ("writes", saves)):
        if name == "writes" and not data:
            continue
        with (folder / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=PACKET_FIELDS if name == "packets" else list(data[0]))
            writer.writeheader()
            writer.writerows(data)
    print("worker  步数  读批  GET包  跨层包  首层显式(ms)  后15层显式(ms)  MoE均值(us)  MoE P95(us)")
    for row in [*per_worker, dict(worker="ALL", **summary["total"])]:
        if not row["steps"]:
            print(f"{row['worker']:>6}     0  未捕获计算步")
            continue
        print("{worker:>6} {steps:5} {read_steps:5} {packets:6} {cross_layer_packets:7} "
              "{first_wait_ms:11.2f} {later_wait_ms:13.2f} {moe_mean_us:12.2f} {moe_p95_us:12.2f}".format(**row))
    print("worker  显式等待(s)  MoE与GET重叠(s)  KV等待合计(s)  净计算(s)")
    for row in [*per_worker, dict(worker="ALL", **summary["total"])]:
        if not row["steps"]:
            continue
        explicit = (row["first_wait_ms"] + row["later_wait_ms"]) / 1000
        if row["total_kv_wait_ms"] is None:
            print(f"{row['worker']:>6} {explicit:12.2f}  缺少时钟校准，无法计算重叠及合计")
            continue
        print(f"{row['worker']:>6} {explicit:12.2f} {row['moe_get_wait_overlap_us']/1e6:16.2f} "
              f"{row['total_kv_wait_ms']/1000:14.2f} {row['net_compute_ms']/1000:10.2f}")
    print("KV 等待合计含显式等待和 MoE 与 GET 的重叠。净计算已扣除重叠。"
          "时间取 TP0，ALL 为实例·秒。GET 包和字节统计两张卡。")
    if saves:
        print("worker  写批  GET(GB)  PUT(GB)  TP0写队列间隔(s)  其中零读批(s)")
        for r in [*per_worker, dict(worker="ALL", **summary["total"])]:
            if r["steps"]:
                print(f"{r['worker']:>6} {r['put_steps']:5} {r['read_bytes']/1e9:8.2f}"
                      f" {r['put_bytes']/1e9:8.2f} {r['device_join_ms']/1000:16.2f}"
                      f" {r['zero_read_device_join_ms']/1000:14.2f}")
        print("主机累计秒，按 TP0/TP1 显示。各列可能重叠，不可相加。")
        print("worker    GET申请    PUT申请    PUT提交    PUT等待    层通知    队列join    wait_for_save")
        for r in per_worker:
            if r["steps"]:
                pairs = ["{:.2f}/{:.2f}".format(*(rank[k]/1000 for rank in r["host_by_rank"]))
                         for k in ("get_reserve_ms", "put_reserve_ms", "put_submit_ms", "put_wait_ms",
                                   "notify_ms", "join_ms", "finish_ms")]
                print(f"{r['worker']:>6}  " + "  ".join(pairs))
    return summary
