"""Synthetic TP2 records only. No NPU, network or runtime dependencies."""
from contextlib import redirect_stdout
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest

from profile_stats import get_overlap, summarize


class TestStats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))

    def write(self, kind, rank, rows, worker=2):
        log = self.folder / f"{kind}-w{worker}-r{rank}-p{100+rank}.jsonl"
        events = [dict(event="open", worker=worker, rank=rank), *rows, dict(event="close")]
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        return log

    def step(self, step, read=True):
        rows = [dict(event="step", step=step, requests={"r": 16})]
        for i in range(16):
            t = (step-1) * 32 + 2 * i
            rows.append(dict(event="compute", step=step, layer=i, start_ms=t, end_ms=t+.25))
            if read:
                rows.append(dict(event="kv_wait", step=step, layer=i, start_ms=t+.25, end_ms=t+.5,
                                 call_ns=2, return_ns=7))
            if i:
                rows.append(dict(event="moe", step=step, layer=i, start_ms=t+1, end_ms=t+1.5,
                                 call_ns=10, return_ns=12))
            rows.append(dict(event="compute", step=step, layer=i, start_ms=t+.5, end_ms=t+2))
        return [*rows, dict(event="step_end", step=step)]

    def packets(self, rank):
        # The test wait belongs to step 2. Its TP0 interval overlaps layer 1 of step 1
        # by 250 us after converting both device anchors. TP1 must not add to this.
        call = 4_000_000 if rank == 0 else 3_000_000
        return [
            dict(event="load_plan", step=2, bytes=16 * 4096),
            dict(event="get_submit", io="packet", io_id=100, step=2, bytes=16 * 4096, ns=1, return_ns=2,
                 layers=list(range(16)), layer_bytes={i: 4096 for i in range(16)}, requests=["r"], submit_ret=0),
            dict(event="get_wait", io="packet", step=2, layer=0, bytes=16 * 4096, call_ns=call, ok=True,
                 prefix_wait_call_ns=call - 1200, return_ns=4_250_000),
        ]

    def test_mixed_steps_cross_layer_packet(self):
        self.write("compute", 0, [
            dict(event="anchor", name="start", lo=999_999, hi=1_000_001, elapsed_ms=0),
            *self.step(1, read=False), *self.step(2),
            dict(event="anchor", name="stop", lo=64_999_999, hi=65_000_001, elapsed_ms=64)])
        for rank in range(2):
            self.write("get", rank, self.packets(rank))
        summary = summarize(self.folder, [2])
        self.assertEqual(summary, json.loads((self.folder / "summary.json").read_bytes()))
        t = summary["total"]
        self.assertEqual((t["steps"], t["read_steps"], t["packets"], t["cross_layer_packets"]), (2, 1, 2, 2))
        self.assertEqual((t["first_wait_ms"], t["later_wait_ms"], t["compute_ms"]), (.25, 3.75, 56))
        self.assertEqual((t["moe_calls"], t["moe_mean_us"], t["moe_p95_us"]), (30, 500, 500))
        self.assertEqual((t["moe_get_wait_overlap_us"], t["read_bytes"]), (250, 32 * 4096))
        for row in (t, summary["workers"][0]):
            self.assertEqual((row["total_kv_wait_ms"], row["net_compute_ms"]), (4.25, 55.75))
            self.assertEqual(row["total_kv_wait_ms"] + row["net_compute_ms"],
                             row["first_wait_ms"] + row["later_wait_ms"] + row["compute_ms"])
        self.assertIn("KV等待合计(s)", self.log.getvalue())
        with (self.folder / "layers.csv").open() as f:
            layers = list(csv.DictReader(f))
        self.assertEqual(len(layers), 32)
        self.assertEqual(layers[1]["moe_get_wait_overlap_us"], "250.0")
        with (self.folder / "packets.csv").open() as f:
            packets = list(csv.DictReader(f))
        self.assertEqual(len(packets), 2)
        self.assertEqual(packets[0]["before_wait_us"], "1.2")

    def test_wait_union(self):
        anchors = {key: dict(lo=t, hi=t, elapsed_ms=t/1e6) for key, t in [("start", 0), ("stop", 1_000_000)]}
        waits = [dict(wait_call_ns=a, wait_return_ns=b) for a, b in [(1, 501), (200, 600), (700, 900)]]
        self.assertEqual(get_overlap(anchors, waits)([dict(start_ms=0, end_ms=.001)]), .799)

    def test_save_device_and_host_times_are_separate(self):
        self.write("compute", 0, [*self.step(1, read=False), *self.step(2),
                                  dict(event="save_join", step=1, layer=None, start_ms=32, end_ms=35),
                                  dict(event="save_join", step=2, layer=None, start_ms=67, end_ms=68)])
        for rank in (0, 1):
            rows = [dict(event="save_step", step=step, joins=1, put_bytes=512, planned_put_bytes=512,
                         put_submits=16, put_waits=16, join_ns=(10+rank)*1_000_000)
                    for step in (1, 2)]
            self.write("get", rank, [*self.packets(rank), *rows])
        t = summarize(self.folder, [2])["total"]
        self.assertEqual((t["put_bytes"], t["put_steps"]), (2048, 2))
        self.assertEqual((t["device_join_ms"], t["zero_read_device_join_ms"]), (4, 3))
        self.assertEqual([r["join_ms"] for r in t["host_by_rank"]], [20, 22])
        self.assertEqual(t["compute_ms"], 56)
        for change in (dict(put_failed=1), dict(put_bytes=256), dict(put_waits=15)):
            with self.subTest(change=change):
                self.write("get", 1, [*self.packets(1), dict(rows[0], **change), rows[1]])
                with self.assertRaisesRegex(SystemExit, "incomplete PUT"):
                    summarize(self.folder, [2])

    def test_zero_read_no_anchors(self):
        self.write("compute", 0, self.step(1, read=False))
        for rank in range(2):
            self.write("get", rank, [])
        total = summarize(self.folder, [2])["total"]
        self.assertEqual(total["packets"], 0)
        self.assertIsNone(total["moe_get_wait_overlap_us"])
        self.assertIsNone(total["total_kv_wait_ms"])
        self.assertIsNone(total["net_compute_ms"])
        self.assertIn("缺少时钟校准", self.log.getvalue())

    def test_idle_worker_and_partial_layer(self):
        for kind, rank in (("compute", 0), ("get", 0), ("get", 1)):
            self.write(kind, rank, [], worker=0)
        with self.assertRaises(SystemExit):
            summarize(self.folder, [0])
        self.write("compute", 0, self.step(2))
        for rank in range(2):
            plan, submit, wait = self.packets(rank)
            rows = [plan]
            for num, indices in enumerate((range(8), range(7, 16))):
                parts = {i: 2048 if i == 7 else 4096 for i in indices}
                info = dict(io=f"packet{num}", bytes=sum(parts.values()))
                rows.extend([dict(submit, **info, layer_bytes=parts, layers=list(parts)), dict(wait, **info)])
            self.write("get", rank, rows)
        result = summarize(self.folder, [0, 2])
        self.assertEqual(result["workers"][0]["steps"], 0)
        self.assertIsNone(result["workers"][0]["moe_mean_us"])
        self.assertEqual(result["total"]["packets"], 4)
        self.assertEqual(result["total"]["read_bytes"], 32 * 4096)

    def test_reject_unmatched_corrupt_and_failed_calls(self):
        self.write("compute", 0, self.step(2))
        self.write("get", 1, self.packets(1))
        for error in ("missing", "bytes", "failed", "duplicate"):
            with self.subTest(error):
                rows = self.packets(0)
                if error == "missing":
                    rows.pop()
                elif error == "bytes":
                    rows[0]["bytes"] += 100
                elif error == "failed":
                    rows[-1]["ok"] = False
                else:
                    rows.append(rows[-1])
                self.write("get", 0, rows)
                with self.assertRaises(SystemExit):
                    summarize(self.folder, [2])
                self.assertEqual(json.loads((self.folder / "summary.json").read_bytes())["status"], "error")

    def test_reject_missing_moe_or_layer(self):
        for rank in range(2):
            self.write("get", rank, [])
        step = self.step(1, read=False)
        for rows in ([r for r in step if r["event"] != "moe"], [r for r in step if r.get("layer") != 8]):
            self.write("compute", 0, rows)
            with self.assertRaises(SystemExit):
                summarize(self.folder, [2])


if __name__ == "__main__":
    unittest.main()
