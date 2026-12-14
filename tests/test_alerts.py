"""Isolated sensor, episode, recovery and excursion tests. No provider network."""

from sqlite3 import OperationalError
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import graded
from leek.alerts import Alerts
from leek.model import DAY
from leek.notify import Notifier
from leek.runtime import Storage, observed
from tests.test_trend import path

NOW = 1_800_000_000


def tape(values, last=NOW):
    rows = path(values)
    for i, row in enumerate(reversed(rows)):
        row["ts"] = last - i * DAY
    return observed(rows)


def decision(score=85, direction="long", phase="极端恐惧", at=NOW, source="deepseek"):
    return dict(
        phase=phase,
        level=graded.level(score) if direction != "wait" else "无",
        direction=direction,
        score=score,
        ts=at,
        reason="记录在触发时的裁决",
        judge=source,
        counts=dict(hold=9, sell=0, buy=1),
        phases=[dict(name=phase, score=score, qualified=direction != "wait")],
    )


class AlertTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.folder = folder.name
        self.addCleanup(folder.cleanup)
        self.open()
        self.bars = tape([100] * 35)
        self.clock = patch("time.time", return_value=NOW - 60)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.notify.configure(dict(enabled=True, sendKey="SCT" + "123456" + "a" * 25))

    def open(self):
        self.store = Storage(self.folder)
        self.db = self.store.db
        self.addCleanup(self.db.close)
        self.notify = Notifier(self.store)
        self.alerts = Alerts(self.store, self.notify)

    def read(self, key=None):
        return self.alerts.query([dict(symbol="BTC", price=110, stale=False, asof=NOW)], key)

    def record(self, signal=None, *, at=NOW, available=True, bars=None, log=None):
        signal = signal or decision(at=at)
        bars = bars or self.bars
        self.alerts.observe(
            "BTC",
            at,
            bars,
            signal,
            available=available,
            model_mode=True,
            evidence=lambda: dict(signal=signal, bars=bars, votes=[]),
            log=log,
        )

    def queue(self):
        return self.notify.settings()["records"]

    def test_day_restart_threshold_oscillation_read_archive_and_peak(self):
        self.record()
        first = self.read()["events"][0]
        self.alerts.mark("archive", [first["id"]])
        for i in range(1, 145):
            if i == 48:
                self.db.close()
                self.open()
            self.record(decision(79 if i % 2 else 81), at=NOW + i * 600)
        self.record(decision(94), at=NOW + DAY + 1)
        self.record(decision(60), at=NOW + DAY + 2)
        (event,) = self.read()["events"]
        self.assertEqual(
            (event["status"], event["score"], event["currentScore"], event["peak"]),
            ("weakened", 85, 60, 94),
        )
        self.assertEqual((event["price"], event["ts"]), (100, NOW))
        self.assertTrue(event["archived"])
        self.assertFalse(event["read"])
        self.assertEqual(len(self.queue()), 1)
        detail = self.read(event["id"])
        self.assertEqual(detail["snapshot"]["signal"]["score"], 85)
        self.assertEqual(len(detail["timeline"]), 2)

    def test_upgrade_keeps_prior_record_and_strong_trigger(self):
        self.record(decision(61))
        self.record(decision(70), at=NOW + 5)
        self.assertFalse(self.queue())
        self.record(decision(80), at=NOW + 10)
        self.record(decision(83), at=NOW + 12)
        strong, weak = self.read()["events"]
        self.assertEqual((strong["ts"], strong["score"], strong["action"]), (NOW + 10, 80, "upgrade"))
        self.assertEqual((weak["status"], weak["score"]), ("upgraded", 61))
        self.assertEqual(
            [s["action"] for s in self.read(weak["id"])["timeline"]],
            ["首次触发", "强度升级", "升级为强"],
        )
        self.assertEqual(len(self.queue()), 1)

    def test_higher_minimum_only_first_crossing_and_no_downgrade_push(self):
        self.notify.configure({"minScore": 90})
        self.record()
        self.assertFalse(self.queue())
        for i, score in enumerate([87, 90, 94, 80, 79, 91]):
            self.record(decision(score), at=NOW + 1 + i)
        self.assertEqual(len(self.queue()), 1)

    def test_reversal_immediate_marks_queued_previous_as_expired(self):
        self.record()
        self.record(decision(90, "short", "阴跌"), at=NOW + 2)
        self.record(decision(91, "short", "阴跌"), at=NOW + 3)
        new, old = self.read()["events"]
        self.assertEqual((old["status"], new["action"]), ("reversed", "reversal"))
        self.assertEqual(len(self.queue()), 2)
        self.assertEqual(
            self.db.execute("SELECT event_status FROM notification_queue ORDER BY id").fetchone()[0],
            "reversed",
        )

    def test_unhealthy_time_cannot_expire_and_new_episode_after_confirmed_loss(self):
        self.notify.configure({"invalidation": True})
        self.record()
        wait = decision(89, "wait")
        self.record(wait, at=NOW + 5)
        self.record(available=False, at=NOW + 60)
        self.record(wait, at=NOW + DAY)
        self.assertEqual(self.read()["events"][0]["status"], "weakened")
        for i in range(1, 17):
            self.record(wait, at=NOW + DAY + i * 60)
        self.assertEqual(self.read()["events"][0]["status"], "invalid")
        self.record(at=NOW + DAY + 961)
        self.assertEqual(len(self.read()["events"]), 2)
        self.assertEqual(len(self.queue()), 3)
        self.assertTrue(self.read()["gaps"])

    def test_unconfirmed_and_insufficient_data_never_trigger(self):
        for i, candidate in enumerate(
            [
                decision(89, "wait"),
                decision(95, source="rules"),
                dict(decision(99), counts={"hold": 7}),
                dict(decision(95), observations=[{"direction": "long"}, {"direction": "short"}]),
                decision(98, "long", "阴跌"),
            ]
        ):
            self.record(candidate, at=NOW + i)
        self.assertFalse(self.read()["events"])
        self.assertFalse(self.queue())

    def test_failure_between_event_and_outbox_rolls_back_even_original_log(self):
        self.db.execute("""CREATE TRIGGER fail_queue BEFORE INSERT ON notification_queue
                         BEGIN SELECT no_such_function(); END""")
        with self.assertRaises(OperationalError):
            self.record(log=("test",))
        for table in (
            "alert_events",
            "alert_evidence",
            "alert_timeline",
            "signals",
            "notification_queue",
        ):
            self.assertEqual(self.db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        self.db.execute("DROP TRIGGER fail_queue")
        self.record(log=("test",))
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.store.last_identity("BTC"), ("test",))

    def test_trend_start_resume_separate_from_opposite_resonance(self):
        bars = tape(list(range(100, 145)) + [120, 119, 145, 146], last=NOW + 4 * DAY)
        short = decision(86, "short", "极端高潮")
        self.record(short, bars=bars[:45])
        self.assertEqual(len(self.queue()), 2)
        for i in range(1, 5):
            self.record(short, at=NOW + i * DAY, bars=bars[: 45 + i])
        self.db.close()
        self.open()
        self.record(short, at=NOW + 4 * DAY + 1, bars=bars)
        self.assertEqual(len(self.queue()), 2)
        events = {e["kind"]: e for e in self.read()["events"]}
        trend = events["trend"]
        self.assertEqual((trend["direction"], events["resonance"]["direction"]), ("long", "short"))
        self.assertEqual(trend["status"], "active")
        self.assertIn("趋势恢复", [v["action"] for v in self.read(trend["id"])["timeline"]])

    def test_offline_backfill_keeps_only_causal_data(self):
        bars = tape(range(100, 151))
        self.record(decision(0, "wait"), at=NOW - 7 * DAY, bars=bars[:44])
        self.record(decision(0, "wait"), at=NOW, bars=bars)
        (trend,) = self.read()["events"]
        self.assertEqual((trend["source"], trend["ts"]), ("backfill", bars[44]["ts"]))
        detail = self.read(trend["id"])
        self.assertEqual(set(detail["snapshot"]), {"bars", "major"})
        self.assertEqual(len(detail["snapshot"]["bars"]), 45)
        self.assertEqual(detail["snapshot"]["bars"][-1]["close"], 144)
        self.assertFalse(self.queue())

    def test_forward_windows_exclude_entry_extremes_and_incomplete_bars(self):
        values = [100] * 35 + [99, 101, 103] + [100] * 37
        bars = tape(values, last=NOW + 40 * DAY)
        bars[34].update(high=900, low=1)
        bars[35].update(high=102, low=94)
        self.record(decision(92, "short", "阴跌"), bars=bars[:35])
        key = self.read()["events"][0]["id"]
        self.record(
            decision(10, "wait"), at=NOW + 40 * DAY, bars=bars[:-1] + [dict(bars[-1], complete=False)]
        )
        stats = self.read(key)["performance"]
        self.assertEqual([r["days"] for r in stats], [1, 5, 10, 20, 40])
        self.assertIsNone(stats[-1]["change"])
        self.assertAlmostEqual(stats[0]["change"], -0.01)
        self.assertAlmostEqual(stats[0]["favorable"], 0.06)
        self.assertAlmostEqual(stats[0]["adverse"], -0.02)
        self.assertAlmostEqual(stats[1]["adverse"], -0.033)
        self.record(decision(10, "wait"), at=NOW + 40 * DAY, bars=bars)
        self.assertEqual(self.read(key)["performance"][-1]["change"], 0)
