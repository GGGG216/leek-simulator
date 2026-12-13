import gzip
import json
import time
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from leek import agents
from leek.runtime import Runtime, observed, public_items
from run import handler
from tests.test_replay import DAY, example, series


class LocalDashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.app = Runtime(self.folder, 0)
        self.addCleanup(self.app.store.db.close)
        self.now = int(time.time())
        bars = series()
        for i, b in enumerate(reversed(bars)):
            b["ts"] = self.now - i * DAY
        self.tape = observed(bars)
        self.app.tape = {
            s: self.tape
            for s in ("GOLD", "BTC", "3690.HK", "0100.HK", "PEPE", "MU", "QQQ", "AAPL", "KO")
        }

    def test_http_and_account_persistence(self):
        with patch.object(
            agents.harness, "ask", side_effect=AssertionError("rules mode cannot call DSH")
        ):
            self.app.simulate(self.now)
        self.app.render()
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.app))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path, headers=None):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            conn.request("GET", path, headers=headers or {})
            response = conn.getresponse()
            body = response.read()
            conn.close()
            return response, body

        self.assertIn("韭菜模拟器", get("/")[1].decode())
        self.assertEqual(get("/api/skill/p24")[0].status, 200)
        self.assertEqual(get("/api/skill/p74")[0].status, 404)
        self.assertEqual(get("/data/local.sqlite")[0].status, 404)
        self.assertEqual(get("/api/state", {"Host": "example.com"})[0].status, 403)
        res, data = get("/api/state", {"Accept-Encoding": "gzip"})
        snapshot = json.loads(gzip.decompress(data))
        self.assertEqual(get("/major.js")[0].status, 200)
        self.assertEqual(get("/major.css")[0].status, 200)
        self.assertEqual(len(snapshot["majorReport"]["symbols"]), 9)
        self.assertEqual(len(snapshot["discussionAudit"]["records"]), 15)
        self.assertEqual(len(snapshot["semanticReport"]["records"]), 4)
        self.assertTrue(all(len(a["social"]["metrics"]) == 13 for a in snapshot["assets"]))
        self.assertEqual(len(snapshot["traders"]), 24)
        self.assertEqual(len(snapshot["assets"]), 9)
        self.assertEqual(snapshot["budget"]["used"], 0)
        self.assertEqual(get("/api/state", {"If-None-Match": res.getheader("ETag")})[0].status, 304)
        second = Runtime(self.folder, 0)
        self.addCleanup(second.store.db.close)
        self.assertEqual(second.accounts, self.app.accounts)

    def test_model_unavailable_cost_limit_and_recovery(self):
        self.app.limit = 1
        with patch.object(agents.harness, "ask", side_effect=RuntimeError("test failure")) as calls:
            self.app.simulate(self.now)
            self.app.render()
            self.assertEqual(calls.call_count, 1)
            self.assertEqual(self.app.snapshot["mode"], "rules")
            self.assertEqual(self.app.snapshot["budget"]["used"], 1)
            self.assertEqual(self.app.accounts["p01"]["history"][0]["engine"], "rules")
        self.app.failures.add("BTC")
        self.app.render()
        asset = next(s for s in self.app.snapshot["assets"] if s["symbol"] == "BTC")
        self.assertTrue(asset["stale"])
        self.assertEqual(asset["signal"]["direction"], "wait")

    def test_multisector_and_no_double_count(self):
        a = example(self.now)
        b = dict(a, sector="gold", symbols=["GOLD"])
        self.app.store.incoming([a, b, b])
        result = public_items(self.app.store.articles(), self.now)
        self.assertEqual(len(result), 1)
        self.assertCountEqual(result[0]["sectors"], ["crypto", "gold"])
        self.assertEqual(len(result[0]["comments"]), 1)
        self.assertCountEqual(result[0]["symbols"], ["BTC", "GOLD"])

    def test_intraday_volume_not_compared_to_closed_candles(self):
        bars = series()
        bars[-1].update(complete=False, volume=2)
        self.assertIsNone(observed(bars)[-1]["vol_ratio"])

    def test_judge_narrative_cannot_overwrite_ledger(self):
        fake = {
            "direction": "short",
            "phase": "阴跌",
            "phases": [],
            "reason": "测试",
            "counts": {"buy": 1, "hold": 1, "sell": 1},
        }
        votes = [
            {"id": str(i), "bias": "抄底", "action": side}
            for i, side in enumerate(["buy", "hold", "sell"])
        ]
        output = agents.review(
            fake,
            votes,
            {},
            "",
            ask=lambda _: dict(direction="wait", reason="三人都买了", invalidation="模拟"),
        )
        self.assertIn("1 人买入", output["reason"])
        self.assertNotIn("三人都买了", output["reason"])
        self.assertEqual(output["modelNote"], "三人都买了")
