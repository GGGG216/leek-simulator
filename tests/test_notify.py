"""Isolated outbox and mocked HTTPS tests. No live recipient or credentials."""

import json
import os
import unittest
from datetime import datetime
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from leek import notify
from leek.runtime import Storage

NOW = int(datetime(2026, 12, 14, 3, 25, tzinfo=notify.CHINA).timestamp())
FAKE = "SCT" + "0" * 6 + "test" * 6
OK = notify.Result("sent", "已受理", 200, 0, "123")


class NotificationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name
        clock = patch.object(notify.time, "time", return_value=NOW)
        self.time = clock.start()
        self.addCleanup(clock.stop)
        self.provider = Mock()
        self.provider.send.return_value = OK
        self.open()

    def open(self):
        self.store = Storage(self.directory)
        self.addCleanup(self.store.db.close)
        self.queue = notify.Notifier(self.store, self.provider)

    def enable(self, **prefs):
        self.queue.configure(dict(enabled=True, sendKey=FAKE, **prefs))

    def add(self, job=1, action="start", direction="long", **changes):
        event = dict(
            id=job,
            symbol="BTC",
            phase="极端恐惧",
            kind="resonance",
            source="deepseek",
            direction=direction,
            score=86.5,
            currentScore=86.5,
            peak=86.5,
            ts=NOW,
            price=82300,
            updated=int(self.time.return_value),
        )
        event.update(changes)
        snapshot = dict(
            signal=dict(
                direction=direction,
                score=event["currentScore"],
                level="强",
                counts=dict(buy=3, hold=13, sell=2),
                crowd=dict(sample=18, low=13, small=3),
                phases=[dict(name="极端恐惧", people=13, styles=4)],
                modelNote="injected-" + FAKE,
            ),
            major=dict(direction="down", rank=10),
            votes=[dict(text=FAKE)],
        )
        with self.store.lock, self.store.db:
            self.queue.enqueue(event, action, snapshot)

    def latest(self):
        return self.queue.settings()["records"][0]

    def test_disabled_key_storage_and_configuration(self):
        self.add()
        self.assertFalse(self.queue.settings()["enabled"])
        self.assertFalse(self.queue.process())
        self.assertFalse(self.queue.settings()["records"])
        self.assertRaises(ValueError, self.queue.configure, dict(enabled=True))
        self.enable(dashboard="https://example.org/research/#board")
        self.queue.configure(dict(quietStart="01:30", quietEnd="06:30"))
        self.store.db.close()
        self.open()
        prefs = self.queue.settings()
        self.assertTrue(prefs["enabled"] and prefs["hasKey"])
        self.assertNotIn(FAKE, json.dumps(prefs))
        self.assertTrue(prefs["maskedKey"].endswith(FAKE[-4:]))
        if os.name == "nt":
            secret = self.store.db.execute("SELECT secret FROM notification_config").fetchone()[0]
            self.assertNotIn(FAKE.encode(), secret)
        self.queue.configure(dict(removeKey=True))
        self.assertFalse(self.queue.settings()["hasKey"])
        self.assertFalse(self.queue.settings()["enabled"])
        self.assertRaises(ValueError, self.queue.test)

    def test_validation(self):
        bad = [
            dict(sendKey=FAKE + "/evil"),
            dict(sendKey="sctp" + "x" * 30),
            dict(minScore=79),
            dict(minScore=float("nan")),
            dict(symbols=[{}]),
            dict(phases=["未知"]),
            dict(quietStart="10:50"),
            dict(quietStart="10:00", quietEnd="10:00"),
            dict(rules=1),
            dict(enabled="true"),
            dict(dashboard="https://127.0.0.1"),
            dict(dashboard="http://localhost:8765"),
            dict(dashboard="https://example.com/" + FAKE),
            dict(dashboard="https://a.localhost/"),
            dict(dashboard="https://user:key@example.org/"),
            dict(dashboard="https://example.com/?q=a"),
            dict(dashboard="https://example.com/\n![x](url)"),
            dict(endpoint="example.com"),
        ]
        for value in bad:
            self.assertRaises(ValueError, self.queue.configure, value)

    def test_delivery_template_snapshot_and_immutable_dedup(self):
        self.enable(dashboard="https://example.org/research/#board")
        self.add(action="upgrade")
        self.add(action="start")
        self.add(action="reversal")
        self.assertTrue(self.queue.process())
        self.assertEqual(self.latest()["state"], "sent")
        self.assertEqual(self.latest()["pushid"], "123")
        key, title, body = self.provider.send.call_args.args
        self.assertEqual(key, FAKE)
        self.assertIn("升级", title)
        for text in (
            "82,300 USDT",
            "03:25",
            "DeepSeek",
            "86.5/100",
            "13 人",
            "卖出 2 人",
            "分歧",
            "不构成投资建议",
            "https://example.org/research/#board",
        ):
            self.assertIn(text, body)
        self.assertNotIn(FAKE, body)
        self.assertNotIn(FAKE, str(self.store.db.execute("SELECT * FROM notification_queue").fetchall()))
        self.store.db.close()
        self.open()
        self.time.return_value += notify.DAY
        self.add(currentScore=94)
        self.assertFalse(self.queue.process())
        self.provider.send.assert_called_once()
        self.assertRaises(ValueError, self.queue.retry, self.latest()["id"])

    def test_filters_minimum_and_rule_opt_in(self):
        self.enable(minScore=90, symbols=["BTC"], phases=["极端恐惧"], reversal=False, trend=False)
        self.add()
        self.add(2, currentScore=95, symbol="MU")
        self.add(3, currentScore=95, phase="无人问津")
        self.add(4, currentScore=95, source="rules")
        self.add(5, currentScore=95, action="reversal")
        self.add(6, source="trend", kind="trend", phase="40日趋势", score=None)
        self.add(7, currentScore=95, direction="wait")
        self.add(8, currentScore=95, source="legacy")
        self.add(9, currentScore=95, source="backfill")
        self.assertFalse(self.queue.settings()["records"])
        self.add(currentScore=91)
        self.queue.configure(dict(rules=True, trend=True, reversal=True))
        self.add(4, currentScore=95, source="rules")
        self.add(5, currentScore=95, action="reversal")
        self.add(6, source="trend", kind="trend", phase="40日趋势", score=None, currentScore=None)
        self.assertEqual(len(self.queue.settings()["records"]), 4)
        self.assertIn("40日趋势", self.latest()["title"])
        self.queue.configure(dict(enabled=False))
        self.assertTrue(all(r["state"] == "cancelled" for r in self.queue.settings()["records"]))
        self.assertFalse(self.queue.process())

    def test_end_and_manual_expiry_are_distinct_from_start(self):
        self.enable(invalidation=True)
        self.add()
        self.add(action="invalid", currentScore=45)
        self.add(action="invalid", currentScore=40)
        self.assertEqual(len(self.queue.settings()["records"]), 2)
        self.assertTrue(self.queue.process())
        self.assertIn("已结束", self.provider.send.call_args.args[1])
        self.time.return_value += 5
        self.assertTrue(self.queue.process())
        self.assertIn("已失效", self.provider.send.call_args.args[1])
        self.assertNotIn("强看多信号", self.provider.send.call_args.args[1])

    def test_test_button_requires_saved_key_not_auto_enable(self):
        self.queue.configure(dict(sendKey=FAKE, quietStart="23:00", quietEnd="07:30"))
        self.queue.test()
        self.assertRaises(ValueError, self.queue.test)
        self.assertTrue(self.queue.process())
        self.assertFalse(self.queue.settings()["enabled"])
        self.assertIn("测试", self.latest()["title"])
        self.assertNotIn("localhost", self.provider.send.call_args.args[2])
        self.assertRaises(ValueError, self.queue.test)

    def test_status_and_quiet_setting_changes_are_applied_before_dispatch(self):
        self.enable(quietStart="23:00", quietEnd="07:00")
        self.add()
        self.add(2)
        self.add(3)
        self.assertGreater(self.latest()["nextAt"], NOW)
        with self.store.db:
            self.queue.status(1, "weakened")
            self.queue.status(2, "paused")
            self.queue.status(3, "reversed")
            self.queue.expire(3)
        self.queue.configure(dict(quietStart="", quietEnd=""))
        for warning in ("已减弱", "监控暂停", "已反转"):
            self.assertTrue(self.queue.process())
            _, title, body = self.provider.send.call_args.args
            self.assertIn(warning, title)
            self.assertIn("历史记录", body)
            self.time.return_value += 2

    def test_dnd_crosses_midnight_and_groups_stale_jobs(self):
        self.enable(quietStart="23:00", quietEnd="07:30")
        self.add()
        self.add(2, symbol="MU")
        self.assertFalse(self.queue.process())
        self.time.return_value = NOW + (4 * 60 + 5) * 60
        self.assertTrue(self.queue.process())
        self.provider.send.assert_called_once()
        _, title, body = self.provider.send.call_args.args
        self.assertIn("延迟通知", title)
        self.assertIn("BTC", body)
        self.assertIn("MU", body)
        self.assertIn("DeepSeek", body)
        self.assertIn("86.5 分", body)
        self.assertIn("历史记录", body)
        self.assertTrue(all(r["state"] == "sent" for r in self.queue.settings()["records"]))

    def test_pending_survives_restart_inflight_needs_manual_retry(self):
        self.enable()
        self.add()
        self.store.db.close()
        self.open()
        self.assertEqual(self.latest()["state"], "pending")
        self.assertTrue(self.queue._claim(NOW))
        self.store.db.close()
        self.open()
        self.assertFalse(self.queue.process())
        self.assertEqual(self.latest()["state"], "uncertain")
        self.queue.retry(self.latest()["id"])
        self.assertTrue(self.queue.process())
        self.provider.send.assert_called_once()

    def test_enqueue_rollback_in_callers_transaction(self):
        self.enable()
        with self.assertRaises(ValueError), self.store.db:
            self.store.db.execute("INSERT INTO kv VALUES ('event','1')")
            self.queue.enqueue(
                dict(
                    id=4,
                    symbol="BTC",
                    phase="40日趋势",
                    kind="trend",
                    source="trend",
                    direction="long",
                    ts=NOW,
                    updated=NOW,
                    price=100,
                    score=None,
                ),
                "start",
                {},
            )
            self.assertTrue(self.queue.settings()["records"])
            raise ValueError("simulated rollback")
        self.assertFalse(self.queue.settings()["records"])
        self.assertIsNone(self.store.get("event", None))

    def test_disconnect_persistent_backoff_then_recovery(self):
        self.enable()
        self.add()
        self.provider.send.side_effect = [
            notify.Result("retry", "网络中断"),
            notify._result(503, b""),
            OK,
        ]
        self.queue.process()
        self.assertEqual(self.latest()["nextAt"], NOW + 30)
        self.store.db.close()
        self.open()
        self.assertFalse(self.queue.process())
        self.time.return_value += 30
        self.queue.process()
        self.assertEqual(self.latest()["nextAt"], NOW + 90)
        self.time.return_value += 60
        self.queue.process()
        self.assertEqual(self.latest()["state"], "sent")
        self.assertEqual(self.latest()["attempts"], 3)

    def test_long_outage_resumes_early_when_the_quote_feed_recovers(self):
        self.enable()
        self.add()
        self.provider.send.return_value = notify.Result("retry", notify.DISCONNECTED)
        for _ in range(12):
            self.assertTrue(self.queue.process())
            self.time.return_value = self.latest()["nextAt"]
        self.time.return_value -= 1800
        self.assertFalse(self.queue.process())
        self.store.put("market:lastSync", self.time.return_value)
        self.provider.send.return_value = OK
        self.assertTrue(self.queue.process())
        self.assertEqual(self.latest()["state"], "sent")
        self.assertIn("延迟通知", self.provider.send.call_args.args[1])

    def test_max_attempts_and_sanitized_unknown_exceptions(self):
        self.enable()
        self.add()
        self.provider.send.return_value = notify._result(503, b"")
        for _ in range(notify.MAX_ATTEMPTS):
            self.queue.process()
            self.time.return_value += 7200
        self.assertEqual(self.latest()["state"], "failed")
        self.assertFalse(self.queue.process())
        self.provider.send.side_effect = RuntimeError("https://sctapi.ftqq.com/" + FAKE + ".send")
        self.queue.retry(self.latest()["id"])
        self.assertTrue(self.queue.process())
        self.assertEqual(self.latest()["state"], "uncertain")
        self.assertNotIn(FAKE, json.dumps(self.queue.settings()))
        self.assertNotIn(FAKE, str(self.store.db.execute("SELECT * FROM notification_log").fetchall()))

    def test_auth_quota_and_429_pause_across_jobs_and_restarts(self):
        self.enable()
        self.add()
        self.provider.send.return_value = notify._result(
            200, json.dumps(dict(code=41, message="无效 SendKey " + FAKE))
        )
        self.queue.process()
        self.assertEqual(self.latest()["state"], "failed")
        self.assertEqual(self.latest()["code"], 41)
        self.assertRaises(ValueError, self.queue.retry, self.latest()["id"])
        self.queue.configure(dict(sendKey=FAKE + "2"))
        self.queue.retry(self.latest()["id"])
        self.add(2)
        self.time.return_value += 10
        self.provider.send.return_value = notify._result(429, b"")
        self.queue.process()
        self.assertEqual(self.queue.settings()["records"][-1]["http"], 429)
        self.store.db.close()
        self.open()
        self.time.return_value += notify.DAY - 1
        self.assertFalse(self.queue.process())
        self.time.return_value += 1
        self.provider.send.return_value = notify._result(
            200, json.dumps(dict(code=123, message="额度用完"))
        )
        self.assertTrue(self.queue.process())
        self.assertIn("额度", self.latest()["reason"])
        self.assertEqual(self.latest()["nextAt"], self.time.return_value + notify.DAY)

    def test_worker_operates_without_browser_or_database_lock_during_send(self):
        self.enable()
        self.add()
        stop, sending = Event(), Event()

        def send(*args):
            sending.set()
            stop.wait(3)
            return OK

        self.provider.send.side_effect = send
        worker = Thread(target=self.queue.run, args=(stop,))
        worker.start()
        try:
            self.assertTrue(sending.wait(3))
            self.assertEqual(self.latest()["state"], "sending")
        finally:
            stop.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.latest()["state"], "sent")


class ServerChanTests(unittest.TestCase):
    @patch("leek.notify.http.client.HTTPSConnection")
    def test_only_official_endpoint_no_redirects_or_echoed_errors(self, connection):
        client = notify.ServerChan()
        conn = connection.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(dict(code=0, data=dict(pushid=123, readkey=FAKE)))
        result = client.send(FAKE, "标题", "正文")
        self.assertEqual(result.pushid, "123")
        self.assertNotIn(FAKE, str(result))
        connection.assert_called_once_with("sctapi.ftqq.com", timeout=8)
        method, path, body, _ = conn.request.call_args.args
        self.assertEqual((method, path), ("POST", f"/{FAKE}.send"))
        self.assertEqual(parse_qs(body)["desp"], ["正文"])
        response.status = 302
        self.assertEqual(client.send(FAKE, "测试", "").state, "failed")
        self.assertEqual(conn.request.call_count, 2)
        self.assertEqual(client.send(FAKE + "/evil", "测试", "").state, "auth")
        self.assertEqual(conn.request.call_count, 2)
        response.status = 429
        response.read.side_effect = TimeoutError(FAKE)
        self.assertEqual(client.send(FAKE, "测试", "").state, "limited")

    @patch("leek.notify.http.client.HTTPSConnection")
    def test_connect_timeout_vs_unknown_receipt(self, connection):
        client = notify.ServerChan()
        conn = connection.return_value
        conn.connect.side_effect = TimeoutError(FAKE)
        self.assertEqual(client.send(FAKE, "测试", "").state, "retry")
        conn.request.assert_not_called()
        conn.connect.side_effect = None
        conn.getresponse.side_effect = TimeoutError(FAKE)
        result = client.send(FAKE, "测试", "")
        self.assertEqual(result.state, "uncertain")
        self.assertNotIn(FAKE, str(result))
        for value in (b"not-json", b'{"code":false}', b"{}"):
            self.assertEqual(notify._result(200, value).state, "uncertain")
