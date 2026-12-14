"""Interrupt the real replay launcher with fixture feeds and local stand-ins for dsh."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import run
from leek import agents, harness, replay

DRIVER = """
import os, sys, time
from pathlib import Path
import run
from leek import harness, market, news
from tests.test_replay import example, series

folder = Path(sys.argv[-1])
mode = os.environ["TEST_REPLAY_MODE"]
def bars(*args):
    if mode == "blocked":
        (folder / "ready-feed").touch()
        time.sleep(15)
    return series(360)

market.fetch_history = bars
news.history = lambda sector, ts: [example(ts)] if sector == "crypto" else []
harness.cli = lambda: [sys.executable, "-X", "utf8", "-c", os.environ["TEST_CLI"], str(folder), mode]
run.main()
"""

FAKE_CLI = """
import json, os, sys, time
from pathlib import Path
folder, mode = Path(sys.argv[1]), sys.argv[2]
prompt = sys.stdin.read()
if mode == "pool" and "name: desk-crypto" in prompt:
    (folder / "prompt.txt").write_text(prompt, encoding="utf8")
    print(json.dumps(dict(type="final", text=json.dumps(dict(brief="fixture")))))
else:
    (folder / f"ready-{os.getpid()}").touch()
    time.sleep(15)
"""


class ReplayStopTests(unittest.TestCase):
    def test_pre_cancelled_run_starts_no_work(self):
        stop = threading.Event()
        stop.set()
        with patch.object(replay, "inputs") as inputs, self.assertRaises(harness.Cancelled):
            replay.run(".", stop=stop)
        inputs.assert_not_called()

    def test_normal_return_restores_handlers_and_stops_watchdog(self):
        signals = (signal.SIGINT, signal.SIGTERM)
        previous = [signal.getsignal(sig) for sig in signals]
        with patch.object(replay, "run"), patch.object(sys, "argv", ["run.py", "--replay", "--offline"]):
            run.main()
        self.assertEqual([signal.getsignal(sig) for sig in signals], previous)
        self.assertFalse(any(t.name == "replay-stop" for t in threading.enumerate()))

    @unittest.skipUnless(os.name == "posix", "POSIX signal delivery")
    def test_signals_cancel_active_requests_and_bound_blocked_downloads(self):
        for mode, sig, count in (
            ("desk", signal.SIGTERM, 1),
            ("pool", signal.SIGINT, 3),
            ("blocked", signal.SIGTERM, 1),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                report = folder / "report.json"
                report.write_text("{}", encoding="utf8")
                env = dict(
                    os.environ,
                    TMPDIR=tmp,
                    DEEPSEEK_API_KEY="fixture-only",
                    TEST_CLI=FAKE_CLI,
                    TEST_REPLAY_MODE=mode,
                )
                with subprocess.Popen(
                    [sys.executable, "-c", DRIVER, "--replay", "--data", tmp],
                    cwd=harness.ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                ) as proc:
                    try:
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline and proc.poll() is None:
                            if len(list(folder.glob("ready-*"))) >= count:
                                break
                            time.sleep(0.02)
                        else:
                            proc.kill()
                            self.fail(proc.communicate()[0])
                        proc.send_signal(sig)
                        log, _ = proc.communicate(timeout=7 if mode == "blocked" else 3)
                        self.assertEqual(proc.returncode, 128 + sig, log)
                        self.assertNotIn(b"Traceback", log)
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                markers = list(folder.glob("ready-*"))
                self.assertEqual(len(markers), count)
                if mode != "blocked":
                    for path in markers:
                        with self.assertRaises(ProcessLookupError):
                            os.kill(int(path.name.split("-")[1]), 0)
                self.assertEqual(report.read_text(encoding="utf8"), "{}")
                answers = list((folder / "replay/answers").glob("*.json"))
                if mode == "pool":
                    prompt = (folder / "prompt.txt").read_text(encoding="utf8")
                    key = agents.fingerprint(
                        [harness.DSH_VERSION, harness.PATCH.read_text(encoding="utf8"), prompt]
                    )
                    self.assertEqual([p.stem for p in answers], [key])
                    answer = json.loads(answers[0].read_text(encoding="utf8"))
                    self.assertEqual(answer, {"brief": "fixture"})
                else:
                    self.assertFalse(answers)
