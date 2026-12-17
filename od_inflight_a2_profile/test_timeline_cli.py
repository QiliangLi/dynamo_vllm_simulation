import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import timeline


class TestTimelineCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ctrl, self.cap = self.root / "control", self.root / "capture"
        self.cap.mkdir()
        self.enterContext(patch.dict(os.environ, WORKER_TIMELINE_CTRL=str(self.ctrl)))

    def test_capture_from_outside_package(self):
        # Use the actual CLI entry, with a relative capture path as in a server shell.
        proc = subprocess.Popen(
            [sys.executable, "-B", str(Path(timeline.__file__).resolve()),
             "start", self.cap.name, "--workers", "1", "--timeout", "5"],
            cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        marker = self.ctrl / "worker1.start"
        deadline = time.monotonic() + 5
        while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        logs = []
        for kind, rank in (("compute", 0), ("get", 0), ("get", 1)):
            log = self.cap / f"{kind}-w1-r{rank}-p{123 + rank}.jsonl"
            log.write_text('{"event":"open"}\n')
            logs.append(log)
        out, err = proc.communicate(timeout=8)
        self.assertEqual(proc.returncode, 0, err)
        self.assertIn(b"READY", out)
        self.assertEqual(marker.read_text().strip(), str(self.cap))
        for log in logs:
            with log.open("a") as f:
                f.write(json.dumps({"long": "x"*5000}) + "\n")
                f.write('{"event":"close"}\n')
        stats = Mock()
        with patch.dict(sys.modules, profile_stats=stats):
            timeline.main(["stop", str(self.cap)])
            stats.summarize.assert_called_once_with(self.cap, [1])
            self.assertEqual((self.ctrl / "worker1.stop").read_text().strip(), str(self.cap))
            marker.write_text(str(self.root / "next") + "\n")
            (self.ctrl / "worker1.stop").unlink()
            timeline.main(["stop", str(self.cap)])
            timeline.main(["summary", str(self.cap)])
            self.assertFalse((self.ctrl / "worker1.stop").exists())

    def test_timeout_requests_cleanup_and_preserves_capture(self):
        with self.assertRaisesRegex(SystemExit, "get-w3-r1"):
            timeline.main(["start", str(self.cap), "--timeout", "0"])
        for w in range(4):
            self.assertEqual((self.ctrl / f"worker{w}.stop").read_text().strip(), str(self.cap))
        with self.assertRaisesRegex(SystemExit, "空的采集目录"):
            timeline.main(["start", str(self.cap)])

    def test_no_takeover(self):
        self.ctrl.mkdir()
        current = self.ctrl / "worker2.start"
        current.write_text("current\n")
        with self.assertRaisesRegex(SystemExit, "worker2"):
            timeline.main(["start", str(self.cap)])
        self.assertFalse((self.ctrl / "worker0.start").exists())
        self.assertEqual(current.read_text(), "current\n")


if __name__ == "__main__":
    unittest.main()
