"""End-to-end signal storage and loopback API. All inputs use throwaway data."""

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

from leek import harness, market, model, notify, runtime
from run import handler
from tests.test_replay import example, series

# 03:25 in Shanghai, with the last BTC session still in progress.
NIGHT = int(datetime(2026, 12, 13, 19, 25, tzinfo=timezone.utc).timestamp())
HK = "3690.HK"


class AlertIntegrationTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        clock = patch.object(runtime.time, "time", return_value=NIGHT)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        self.app = self.server = None
        self.addCleanup(self.stop)

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.app:
            self.app.close()
            self.app = None

    def open(self, *, offline=False):
        self.stop()
        self.app = runtime.Runtime(self.folder, limit=0, offline=offline)
        return self.app

    def request(self, path, payload=None, *, headers=None, expected=200):
        if not self.server:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.app))
            Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            body = json.dumps(payload) if payload is not None else None
            client.request("POST" if body else "GET", path, body=body, headers=headers or {})
            response = client.getresponse()
            data = response.read()
            self.assertEqual(response.status, expected, path)
            return json.loads(data) if expected == 200 else data
        finally:
            client.close()

    def auth(self):
        token = self.request("/api/alerts")["csrf"]
        self.assertTrue(token)
        return {
            "Origin": f"http://127.0.0.1:{self.server.server_port}",
            "X-CSRF-Token": token,
            "Content-Type": "application/json",
        }

    def poll(self, *, price=82300, outage=False):
        def feed(symbol):
            if symbol != HK and (symbol != "BTC" or outage):
                raise market.MarketError("controlled outage")
            now = self.now.return_value
            bars = series(36)
            for i, bar in enumerate(reversed(bars)):
                ts = now - i * model.DAY
                day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
                close = price if symbol == "BTC" else 100
                bar.update(
                    date=day,
                    ts=ts,
                    open=close,
                    high=close + 1,
                    low=close - 1,
                    close=close,
                    complete=i > 0,
                )
            return bars

        with ThreadPoolExecutor(2) as pool, patch.object(market, "fetch", side_effect=feed):
            self.app.poll_market(pool, 0)
        self.app.render()

    def prepare(self, engine, symbols=("BTC",)):
        """Produce ten ledger entries per symbol. The unmodified judge should score them 91.5."""
        app = self.open()
        app.limit = 12 if engine == "deepseek" else 0
        accounts = {p["id"]: model.new_account(p, NIGHT) for p in app.persons}
        prices = {"BTC": 82300, HK: 100}
        for symbol in symbols:
            panel = [p for p in app.persons if symbol in p["symbols"]][:10]
            for i, person in enumerate(panel):
                decision = dict(
                    attention="关注",
                    confidence="低",
                    barrier="担心再跌",
                    target=0.01 if i == 9 else 0,
                    mood="谨慎",
                    text="再等等",
                    bias="恐慌",
                    plan="",
                    behavior="attention",
                    modelStatus="ok" if engine == "deepseek" else "disabled",
                )
                model.execute(person, accounts[person["id"]], prices, symbol, decision, NIGHT, engine)
        for account in accounts.values():
            account["next"] = NIGHT + model.DAY
        app.ledger.save(accounts, at=NIGHT)
        app.accounts = accounts
        app.articles = [example(NIGHT)]
        comment = dict(
            text="我在等回调",
            author="observer",
            symbol="BTC",
            source="Stocktwits",
            kind="post",
            url="https://stocktwits.com/observer/message/1",
            ts=NIGHT - 5,
        )
        app.discussions.journal.record("BTC", [comment, dict(comment, ts=NIGHT + 1)], NIGHT)
        app.discussions.refresh(NIGHT, ["BTC"])
        self.poll()
        candidate = app.assess("BTC", app.tape["BTC"], NIGHT)[1]
        self.assertEqual(
            (candidate["phase"], candidate["direction"], candidate["score"]), ("极端恐惧", "long", 91.5)
        )

    def review(self, verdict):
        with patch.object(
            harness,
            "ask",
            return_value=dict(
                brief="测试摘要", direction=verdict, reason="复核意见", invalidation="证据变化"
            ),
        ):
            self.app.simulate(NIGHT)
        self.app.render()
        self.assertEqual(self.app.reviews["BTC"]["signal"]["judge"], "deepseek")

    def btc(self):
        return [
            r
            for r in self.request("/api/alerts")["events"]
            if r["symbol"] == "BTC" and r["kind"] == "resonance" and r["major"]
        ]

    def test_unreviewed_high_score_and_veto_never_become_strong_alerts(self):
        self.prepare("deepseek")
        self.assertFalse(self.btc())
        self.review("wait")
        self.assertFalse(self.btc())
        self.assertEqual(self.request("/api/alerts")["unread"], 0)

    def test_review_event_and_pending_delivery_share_commit(self):
        self.prepare("deepseek")
        app = self.app
        app.notifier.configure(dict(enabled=True, sendKey="SCT" + "123456" + "z" * 24))
        app.store.db.execute("""CREATE TRIGGER simulate_full BEFORE INSERT ON notification_queue
                                 BEGIN SELECT RAISE(ABORT, 'storage failure'); END""")
        answer = dict(brief="测试摘要", direction="long", reason="复核意见", invalidation="证据变化")
        with patch.object(harness, "ask", return_value=answer):
            with self.assertRaises(sqlite3.IntegrityError):
                app.simulate(NIGHT)
            self.assertNotIn("BTC", app.reviews)
            self.assertNotIn("BTC", app.store.get("reviews", {}))
            self.assertFalse(self.btc())
            app.store.db.execute("DROP TRIGGER simulate_full")
            app.simulate(NIGHT)
        self.assertEqual(len(self.btc()), 1)
        self.assertIn("BTC", app.store.get("reviews", {}))
        self.assertEqual(app.notifier.settings()["records"][0]["state"], "pending")

    def test_worker_reviews_and_delivers_with_no_browser_polling(self):
        self.prepare("deepseek")
        key = "SCT" + "1234" + "a" * 28
        self.request("/api/notify", dict(enabled=True, sendKey=key), headers=self.auth())
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        received = Event()

        def deliver(secret, title, body):
            received.set()
            return notify.Result("sent", "测试服务已受理", 200, 0, "123")

        # Run the real simulation, render loop and notifier with every network edge stubbed.
        answer = dict(brief="测试摘要", direction="long", reason="复核意见", invalidation="证据变化")
        with (
            patch.object(self.app, "feeds", lambda: None),
            patch.object(self.app, "information", lambda: None),
            patch.object(self.app, "collect_discussion", lambda: None),
            patch.object(harness, "ask", return_value=answer),
            patch.object(notify.ServerChan, "send", side_effect=deliver) as send,
        ):
            try:
                self.app.start()
                self.assertTrue(received.wait(9), "no background notification")
            finally:
                self.assertTrue(self.app.close())
        send.assert_called_once()
        secret, title, body = send.call_args.args
        self.assertEqual(secret, key)
        self.assertIn("BTC", title)
        self.assertIn("91.5", body)
        self.assertIn("2026-12-14 03:25", body)
        for text in (key, "我在等回调", "观察到的评论", "127.0.0.1", "localhost"):
            self.assertNotIn(text, body)
        self.open()
        self.assertEqual(len(self.btc()), 1)
        (record,) = self.request("/api/notify")["records"]
        self.assertEqual((record["state"], record["attempts"]), ("sent", 1))

    def test_reviewed_trigger_before_browser_open_and_frozen_evidence(self):
        self.prepare("deepseek")
        self.review("long")
        self.assertIsNone(self.server)
        # The first browser request arrives hours after the signal and a new quote.
        self.now.return_value += 5 * 3600
        self.app.articles = []
        self.poll(price=84200)
        self.assertTrue(any(a["symbol"] == HK and not a["stale"] for a in self.app.snapshot["assets"]))
        (event,) = self.btc()
        self.assertEqual(
            (event["source"], event["ts"], event["price"], event["score"]),
            ("deepseek", NIGHT, 82300, 91.5),
        )
        self.assertFalse(event["read"] or event["archived"])
        self.assertEqual(self.request("/api/alerts")["unread"], 1)
        path = f"/api/alerts/{event['id']}"
        snap = self.request(path)["snapshot"]
        self.assertEqual(snap["signal"]["modelNote"], "复核意见")
        self.assertEqual(len(snap["votes"]), 10)
        self.assertEqual([x["phase"] for x in snap["components"]], list(model.PHASES[:2]))
        for parts, match in zip(snap["components"], snap["signal"]["phases"]):
            self.assertEqual(round(parts["market"] + parts["behavior"]), match["score"])
        self.assertEqual(sum(v["action"] == "buy" for v in snap["votes"]), 1)
        self.assertTrue(snap["traders"])
        self.assertEqual(snap["bars"][-1]["close"], 82300)
        self.assertIsNone(snap["bars"][-1]["vol_ratio"])
        self.assertTrue(all(b["ts"] <= NIGHT for b in snap["bars"]))
        self.assertEqual(snap["social"]["sample"], 1)
        self.assertIn("我在等回调", str(snap))
        self.assertIn("观察到的评论", str(snap))
        self.assertNotIn("FUTURE_REPLY", str(snap))
        self.open(offline=True)
        self.assertEqual(self.request(path)["snapshot"], snap)
        self.assertTrue(self.request("/api/alerts")["offline"])

    def test_interrupted_monitoring_and_user_flags_survive_restart(self):
        self.prepare("rules")
        (event,) = self.btc()
        self.assertEqual((event["status"], event["source"]), ("active", "rules"))
        payload = dict(action="archive", ids=[event["id"]])
        self.request("/api/alerts", payload, headers=self.auth())
        (item,) = self.btc()
        self.assertTrue(item["archived"])
        self.assertFalse(item["read"])
        self.now.return_value += 121
        self.app.render()
        self.assertEqual(self.btc()[0]["status"], "paused")
        self.poll(outage=True)
        self.assertEqual(self.btc()[0]["status"], "paused")
        self.now.return_value += 3600
        self.open()
        self.poll(price=84200)
        (restored,) = self.btc()
        self.assertTrue(self.request("/api/alerts")["gaps"])
        self.assertEqual(
            (restored["id"], restored["status"], restored["price"]), (event["id"], "active", 82300)
        )
        self.assertTrue(restored["archived"])
        for action in ("restore", "read"):
            self.request("/api/alerts", dict(payload, action=action), headers=self.auth())
        self.open()
        self.poll(price=84200)
        (seen,) = self.btc()
        self.assertEqual(seen["id"], event["id"])
        self.assertTrue(seen["read"])
        self.assertFalse(seen["archived"])
        self.assertEqual(self.app.ledger.summary()["decisions"], 10)

    def test_worker_crash_inside_send_preserves_signal_and_requires_explicit_retry(self):
        self.prepare("deepseek")
        settings = dict(enabled=True, sendKey="SCT" + "1234" + "x" * 28)
        self.request("/api/notify", settings, headers=self.auth())
        self.review("long")
        (event,) = self.btc()
        self.stop()
        # Stop abruptly at the provider boundary, without running connection cleanup.
        child = """
import os, sys
from types import SimpleNamespace
from unittest.mock import patch
from leek.runtime import Storage
from leek.notify import Notifier

fake = SimpleNamespace(send=lambda *args: os._exit(73))
with patch("time.time", return_value=int(sys.argv[2])):
    Notifier(Storage(sys.argv[1]), provider=fake).process()
"""
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", child, str(self.folder), str(NIGHT)],
            cwd=model.ROOT,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 73, proc.stderr)
        app = self.open()
        self.assertEqual(self.btc()[0]["id"], event["id"])
        (job,) = self.request("/api/notify")["records"]
        self.assertEqual(job["state"], "uncertain")
        with patch.object(
            notify.ServerChan, "send", return_value=notify.Result("sent", "已受理")
        ) as send:
            self.assertFalse(app.notifier.process())
            send.assert_not_called()
            self.request("/api/notify/retry", {"id": job["id"]}, headers=self.auth())
            self.assertTrue(app.notifier.process())
            send.assert_called_once()
        self.assertEqual(self.request("/api/notify")["records"][0]["state"], "sent")

    def test_migrate_v06_without_guessing_prices_or_fabricating_votes(self):
        old = dict(
            ts=NIGHT - 50,
            phase="极端恐惧",
            direction="long",
            score=86,
            level="强",
            judge="deepseek",
            reason="历史裁决",
        )
        encoded = json.dumps(old)
        db = sqlite3.connect(self.folder / "local.sqlite")
        try:
            with db:
                db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY,value TEXT NOT NULL)")
                db.execute("INSERT INTO kv VALUES ('unrelated','[1, 2]')")
                db.execute(
                    "CREATE TABLE signals (symbol TEXT,ts INTEGER,value TEXT NOT NULL,"
                    "PRIMARY KEY(symbol,ts))"
                )
                db.execute("INSERT INTO signals VALUES ('BTC',?,?)", (old["ts"], encoded))
        finally:
            db.close()
        for _ in range(2):
            db = self.open().store.db
            self.assertEqual(
                db.execute("SELECT value FROM kv WHERE key='unrelated'").fetchone()[0], "[1, 2]"
            )
            self.assertEqual(db.execute("SELECT value FROM signals").fetchall(), [(encoded,)])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            (record,) = self.request("/api/alerts")["events"]
            self.assertEqual(record["source"], "legacy")
            self.assertIsNone(record["price"])
            snap = self.request(f"/api/alerts/{record['id']}")["snapshot"]
            self.assertEqual(snap["signal"], old)
            self.assertFalse(snap.get("votes") or snap.get("bars"))

    def test_simultaneous_events_batch_atomicity_and_read_only_viewer(self):
        self.prepare("rules", ("BTC", HK))
        result = self.request("/api/alerts")
        self.assertEqual(result["unread"], 2)
        self.assertEqual({e["symbol"] for e in result["events"]}, {"BTC", HK})
        ids = [e["id"] for e in result["events"]]
        batch = dict(action="read", ids=ids)
        # Updating some valid IDs before encountering an unknown one must still roll back.
        bad = dict(batch, ids=[*ids, max(ids) + 1])
        self.request("/api/alerts", bad, headers=self.auth(), expected=400)
        self.assertEqual(self.request("/api/alerts")["unread"], 2)
        self.open(offline=True)
        self.request("/api/alerts", batch, headers=self.auth(), expected=403)
        self.request("/api/notify", dict(enabled=False), headers=self.auth(), expected=403)
        self.open()
        self.assertEqual(self.request("/api/alerts")["unread"], 2)
        self.request("/api/alerts", batch, headers=self.auth())
        result = self.request("/api/alerts")
        self.assertEqual(result["unread"], 0)
        self.assertTrue(all(e["read"] and not e["archived"] for e in result["events"]))

    def test_cross_site_and_unauthenticated_writes_do_not_mutate_state(self):
        self.prepare("rules")
        (event,) = self.btc()
        good = self.auth()
        for path, data in (
            ("/api/alerts", dict(action="read", ids=[event["id"]])),
            ("/api/notify", dict(enabled=False, sendKey="SCT" + "1234" + "x" * 28)),
        ):
            for key, value in (
                ("Origin", "https://example.org"),
                ("Origin", "null"),
                ("Origin", None),
                ("Host", "example.org"),
                ("Sec-Fetch-Site", "cross-site"),
                ("X-CSRF-Token", "wrong"),
                ("X-CSRF-Token", None),
            ):
                headers = dict(good)
                if value is None:
                    del headers[key]
                else:
                    headers[key] = value
                with self.subTest(path=path, key=key, value=value):
                    self.request(path, data, headers=headers, expected=403)
        self.assertFalse(self.btc()[0]["read"])
        self.assertFalse(self.request("/api/notify")["hasKey"])

    def test_secret_never_returned_even_after_update_restart_or_bad_request(self):
        self.open()
        self.assertFalse(self.request("/api/notify")["enabled"])
        values = ["SCT" + "1234" + letter * 28 for letter in ("x", "y")]
        for key in values:
            res = self.request("/api/notify", dict(sendKey=key, enabled=False), headers=self.auth())
            self.assertNotIn(key, str(res))
            self.open()
            public = self.request("/api/notify")
            self.assertTrue(public["hasKey"])
            self.assertTrue(public["maskedKey"].endswith(key[-4:]))
            self.assertFalse(public["enabled"])
            err = self.request(
                "/api/notify", dict(sendKey=key + "/bad"), headers=self.auth(), expected=400
            )
            for raw in values:
                self.assertNotIn(raw.encode(), err)
                self.assertNotIn(raw, str(public))
                self.assertNotIn(raw, str(self.request("/api/alerts")))
                self.assertNotIn(raw, str(self.app.snapshot))
        self.request("/api/notify", dict(removeKey=True), headers=self.auth())
        self.open()
        self.assertFalse(self.request("/api/notify")["hasKey"])
