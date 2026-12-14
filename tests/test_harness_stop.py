"""Run tiny isolated processes instead of model requests. No network or profile needed."""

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

from leek import harness

DUMMY = "local-test-value-never-sent"


class HarnessLifecycleTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"DEEPSEEK_API_KEY": DUMMY, "X_BEARER_TOKEN": "private"})
        env.start()
        self.addCleanup(env.stop)
        self.cli = patch.object(harness, "cli")
        self.driver = self.cli.start()
        self.addCleanup(self.cli.stop)

    def script(self, source, *args):
        self.driver.return_value = [sys.executable, "-X", "utf8", "-c", source, *args]

    def test_already_cancelled_starts_nothing(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(harness.Cancelled):
            harness.ask("secret prompt", stop=stop)
        self.driver.assert_not_called()

    def test_slow_stdin_large_prompt_and_recovery(self):
        self.script("""
import json,sys,os,time
time.sleep(0.28)
assert '--approval-policy' in sys.argv and 'never' in sys.argv
assert 'read-only' in sys.argv
assert 'X_BEARER_TOKEN' not in os.environ
assert not os.path.exists(os.environ['LEEK_CREDENTIALS'])
print('diagnostic line')
print('[]')
body = {'size':len(sys.stdin.read()), 'scratch':os.environ['DSH_HOME']}
print(json.dumps(dict(type='final',text=json.dumps(body))))
""")
        reply = harness.ask("模拟" * 100000, timeout=6, stop=threading.Event())
        self.assertEqual(reply["size"], 200000)
        self.assertFalse(Path(reply["scratch"]).exists())
        self.assertFalse(any(t.name == "dsh-stop" for t in threading.enumerate()))

    def test_timeout_even_if_dsh_does_not_read_its_input(self):
        self.script("import time; time.sleep(10)")
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "超时") as err:
            harness.ask("test" * 180000, timeout=0.2)
        self.assertNotIsInstance(err.exception, harness.Cancelled)
        self.assertLess(time.monotonic() - started, 4)
        self.script("""print('{"type":"final","text":"{}"}')""")
        self.assertEqual(harness.ask("ok"), {})

    def test_cancel_while_running(self):
        self.script("import time; time.sleep(10)")
        stop = threading.Event()
        timer = threading.Timer(0.2, stop.set)
        timer.start()
        try:
            started = time.monotonic()
            with self.assertRaises(harness.Cancelled):
                harness.ask("data", timeout=6, stop=stop)
            self.assertLess(time.monotonic() - started, 4)
        finally:
            timer.cancel()
            timer.join()

    @unittest.skipUnless(os.name == "posix", "POSIX signal delivery")
    def test_signal_handler_stop_also_closes_descendant_pipes(self):
        # Fake launcher spawns a worker sharing stdout, just as a shell wrapper would.
        # A surviving worker holds the pipe for 10 s and prevents communicate() finishing.
        proxy = """
import signal,sys,threading
from leek import harness
stop = threading.Event()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig,lambda *_: stop.set())
harness.cli = lambda: [sys.executable,'-c',sys.argv[1],sys.argv[2]]
try:
    harness.ask('test',timeout=6,stop=stop)
except harness.Cancelled:
    sys.exit(0)
sys.exit(1)
"""
        mock_cli = """
import subprocess, pathlib, sys, time
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])
pathlib.Path(sys.argv[1]).touch()
time.sleep(10)
"""
        with tempfile.TemporaryDirectory() as folder:
            for sig in (signal.SIGINT, signal.SIGTERM):
                with self.subTest(sig=sig):
                    path = Path(folder) / str(sig)
                    with subprocess.Popen(
                        [sys.executable, "-c", proxy, mock_cli, str(path)], cwd=harness.ROOT
                    ) as app:
                        try:
                            until = time.monotonic() + 5
                            while not path.exists() and app.poll() is None and time.monotonic() < until:
                                time.sleep(0.02)
                            self.assertTrue(path.exists())
                            app.send_signal(sig)
                            self.assertEqual(app.wait(timeout=3), 0)
                        finally:
                            if app.poll() is None:
                                app.kill()

    def test_no_private_data_in_invalid_output(self):
        for bad in (
            None,
            '{"text":"\\ud800"}',
            '{"x":1e999}',
            [DUMMY],
            json.dumps({"text": DUMMY}),
            '{"text":"\\u0073k-' + "0" * 18 + '"}',
        ):
            with self.subTest(kind=type(bad)), self.assertRaises(RuntimeError) as err:
                harness.parse(bad)
            self.assertNotIn(DUMMY, str(err.exception))
        self.script("""
import json, os
print(json.dumps(dict(type='error',code=os.environ["DEEPSEEK_API_KEY"])))
""")
        with self.assertRaises(RuntimeError) as err:
            harness.ask("test")
        self.assertNotIn(DUMMY, str(err.exception))
