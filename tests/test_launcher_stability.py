"""Loopback and process tests. No market downloads, credentials or model requests."""

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

from leek.ledger import Ledger
from leek.model import ROOT
from leek.runtime import Storage
from run import directory_lock, handler


def get(port, path, **headers):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("GET", path, headers=headers)
        res = client.getresponse()
        return res.status, res.read()
    finally:
        client.close()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        store = Storage(Path(folder.name))
        self.addCleanup(store.db.close)
        self.ledger = Ledger(store)
        self.ledger.save(
            {
                pid: dict(history=[dict(symbol="BTC", ts=t, action="hold") for t in range(n, 0, -1)])
                for pid, n in (("p01", 51), ("p24", 1))
            },
            at=52,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(SimpleNamespace(ledger=self.ledger)))
        self.port = server.server_port
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def test_paging_excludes_new_activity_and_other_persons(self):
        def history(path):
            code, body = get(self.port, path)
            self.assertEqual(code, 200)
            return json.loads(body)

        first = history("/api/history/p01")
        self.assertEqual(len(first["rows"]), 50)
        self.assertEqual(first["next"], first["rows"][-1]["id"])
        self.ledger.save({"p01": {}}, pid="p01", event=dict(symbol="BTC", ts=53, action="buy"), at=53)
        last = history("/api/history/p01?before=" + str(first["next"]))
        self.assertIsNone(last["next"])
        items = first["rows"] + last["rows"]
        self.assertEqual([r["event"]["ts"] for r in items], list(range(51, 0, -1)))
        self.assertTrue(all(r["pid"] == "p01" for r in items))
        self.assertEqual(len(history("/api/history/p24")["rows"]), 1)
        self.assertEqual(history("/api/history/p02"), dict(rows=[], next=None))

    def test_strict_read_only_cursor(self):
        for arg in ("", "0", "-1", "0.3", "9223372036854775808", "10&before=2", "1&limit=1", "%32"):
            self.assertEqual(get(self.port, "/api/history/p01?before=" + arg)[0], 400, arg)
        self.assertEqual(get(self.port, "/api/history/p01?offset=1")[0], 400)
        for key in ("p00", "p25", "p1", "p01/../p02"):
            self.assertEqual(get(self.port, "/api/history/" + key)[0], 404)
        self.assertEqual(get(self.port, "/api/history/p01", Host="other.local")[0], 403)


class ProcessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="Leek restart ")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.args = ["--port", "0", "--no-open", "--data", folder.name]
        self.env = dict(os.environ, DSH_HOME=folder.name, LEEK_X_ENABLE="0", DEEPSEEK_API_KEY="")

    def attempt(self):
        return subprocess.run(
            [sys.executable, "-X", "utf8", "run.py", "--rules", *self.args],
            cwd=ROOT,
            env=self.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf8",
            timeout=12,
        )

    def launch(self, script, *args):
        command = [sys.executable, "-X", "utf8", "-c", script, *args, *self.args]
        log = self.path / "launch.log"
        with log.open("w", encoding="utf8") as out:
            proc = subprocess.Popen(
                command,
                cwd=ROOT,
                env=self.env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
            )

        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

        self.addCleanup(cleanup)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            line = log.read_text(encoding="utf8", errors="replace")
            if proc.poll() is not None:
                self.fail(line)
            ready = re.search(r"http://127\.0\.0\.1:([0-9]+)/", line)
            if ready:
                return proc, int(ready[1])
            time.sleep(0.05)
        self.fail("local server failed to start")

    def test_offline_start_exclusion_abrupt_death_and_reopen(self):
        # Detect requests at the process boundary, even in background threads.
        script = """
import sys
from pathlib import Path
def audit(tag,args):
    if tag in ("socket.connect", "subprocess.Popen"):
        Path(sys.argv[-1],"external-call").touch()
        raise AssertionError(tag)
sys.addaudithook(audit)
import run
run.main()
"""
        database = self.path / "local.sqlite"
        proc, port = self.launch(script, "--offline")
        self.assertEqual(get(port, "/api/state")[0], 200)
        duplicate = self.attempt()
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("已有运行中的实例", duplicate.stderr)
        proc.kill()
        proc.wait(timeout=4)
        self.assertFalse(database.exists())
        self.assertFalse((self.path / "external-call").exists())
        with directory_lock(self.path):
            pass

    def test_corrupt_database_is_not_replaced(self):
        database = self.path / "local.sqlite"
        old = b"broken database" * 4096
        database.write_bytes(old)
        res = self.attempt()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("数据库", res.stderr)
        self.assertNotIn("Traceback", res.stderr)
        self.assertEqual(database.read_bytes(), old)

    @unittest.skipIf(os.name == "nt", "POSIX shutdown signals")
    def test_ctrl_c_from_offline_viewer(self):
        store = Storage(self.path)
        ledger = Ledger(store)
        store.put("untouched", {"original": True})
        ledger.summary()
        store.db.close()
        database = self.path / "local.sqlite"
        before = database.read_bytes()
        proc, port = self.launch("import run; run.main()", "--offline")
        self.assertEqual(get(port, "/api/history/p01")[0], 200)
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=6), 0)
        self.assertEqual(database.read_bytes(), before)

    @unittest.skipIf(os.name == "nt", "POSIX shutdown signals")
    def test_termination_during_blocked_network_is_bounded(self):
        script = """
import run, time
from leek import market, news, social
def blocked(*args, **kwargs):
    time.sleep(60)
market.fetch=market.quote=news.fetch=blocked
social.Hub.run=blocked
run.main()
"""
        proc, port = self.launch(script, "--rules")
        self.assertEqual(get(port, "/api/state")[0], 200)
        proc.terminate()
        self.assertEqual(proc.wait(timeout=8), 0)
        with directory_lock(self.path):
            db = sqlite3.connect(self.path / "local.sqlite")
            try:
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            finally:
                db.close()
