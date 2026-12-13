"""Causality, price context, window denominators and the shipped nine-week example."""

from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase, skipUnless
from unittest.mock import patch

from leek import agents, harness, model, probe, trend, trend_eval, trend_probe, trend_report
from tests.test_replay import series

DATA = model.ROOT / "data"
SNAPSHOT = DATA / "trend/bars/BTC.json"


def path(values, first="2026-01-05"):
    origin = date.fromisoformat(first)
    return [
        dict(
            date=str(origin + timedelta(days=i)),
            open=c + 0.1,
            close=c,
            high=c + 0.3,
            low=c - 0.3,
            volume=2,
            complete=True,
        )
        for i, c in enumerate(values)
    ]


class TestReadTape(TestCase):
    def test_weekly_timing_no_partial_crypto_week(self):
        candles = path([400 - i for i in range(68)])
        candles[-1]["complete"] = False
        a = trend.series("BTC", candles)
        self.assertEqual(len(a), 67)
        self.assertEqual([x["weeksDown"] for x in a], [(i + 1) // 7 for i in range(67)])
        self.assertEqual(a[-1]["direction"], "down")
        self.assertEqual(len(trend.weekly("BTC", candles)), 9)
        self.assertEqual(
            trend.weekly("BTC", candles)[0],
            dict(open=400.1, close=394, high=400.3, low=393.7, date="2026-01-11"),
        )
        self.assertEqual(trend.series("BTC", candles[:10] + candles[11:21])[-1]["weeksDown"], 1)
        # The current partial week cannot count as a tenth weekly loss.
        self.assertEqual(trend.latest("BTC", candles)["weeksDown"], 9)

    def test_equity_short_week_cannot_be_used_on_thursday(self):
        rows = path([50, 49, 48, 47, 46, 45, 44, 43, 42, 41, 40, 39, 38])
        bars = rows[:4] + rows[7:12]
        x = trend.series("QQQ", bars)
        self.assertEqual(x[3]["weeksDown"], 0)
        self.assertEqual(x[4]["weeksDown"], 1)
        self.assertEqual(x[-1]["weeksDown"], 2)
        self.assertEqual(len(trend.weekly("QQQ", bars[:4])), 0)

    def test_earlier_decisions_are_immutable(self):
        bars = path([100 + (i % 9 - 4) ** 2 - i * 0.1 for i in range(106)])
        saved = deepcopy(bars)
        full = trend.series("BTC", bars)
        for n in (1, 5, 7, 22, 25, 36, 70, 99):
            self.assertEqual(full[:n], trend.series("BTC", bars[:n]))
        self.assertEqual(bars, saved)
        noisy = [dict(r, future="上涨", label="再跌", ma20=0, ts=42) for r in bars]
        noisy.append(dict(bars[-1], complete=False, close=1e16))
        self.assertEqual(full, trend.series("BTC", noisy))
        with self.assertRaises(ValueError):
            trend.series("BTC", bars + [bars[-1]])

    def test_flat_warmup_and_reversal_require_evidence(self):
        self.assertIsNone(trend.latest("QQQ", series(23)))
        self.assertIsNone(trend.latest("QQQ", []))
        self.assertEqual(trend.latest("BTC", path([100] * 90))["direction"], "flat")
        up = path(list(range(100, 155)) + [154.1, 153.9, 154, 154, 154.1])
        result = trend.latest("BTC", up)
        self.assertEqual(result["direction"], "up")
        self.assertTrue(result["consolidating"])
        self.assertEqual(result["tactical"], "flat")
        down = path(list(range(100, 155)) + list(range(154, 125, -1)))
        self.assertEqual(trend.latest("BTC", down)["direction"], "down")

    def test_fast_break_needs_a_close_and_expires(self):
        stable = path([100] * 30 + [98, 98, 98, 98])
        a = trend.series("BTC", stable)
        self.assertEqual([x["alert"] for x in a[-4:]], ["down", "down", "down", "flat"])
        self.assertTrue(a[-4]["alertStart"])
        self.assertFalse(a[-3]["alertStart"])
        stable[-3] = dict(stable[-3], close=99.8, high=100)
        self.assertEqual(trend.series("BTC", stable)[-3]["alert"], "flat")
        wick = path([100] * 31)
        wick[-1]["low"] = 89
        self.assertEqual(trend.latest("BTC", wick)["alert"], "flat")

    def test_watch_intent_must_be_specific(self):
        for raw in ("搁置", {"action": "搁置", "reason": "留点时间"}, "搁置。下次有空再看。"):
            self.assertEqual(agents.watch_choice(raw), "搁置")
        for raw in (None, "移除还是休息", "常看，或者移除", "不移除", {}, ["移除"]):
            self.assertIsNone(agents.watch_choice(raw))

    def test_price_does_not_veto_or_upgrade_crowd(self):
        p = dict(direction="down")
        signal = dict(
            direction="long", phase="无人问津", level="弱", crowd=dict(grade=dict(removed=7), lost=0)
        )
        original = deepcopy(signal)
        out = trend.contextualize(p, signal)
        self.assertIn("未确认反转", out["liveNote"])
        self.assertIn("7 人", out["liveNote"])
        self.assertEqual(signal, original)
        self.assertNotIn("liveNote", p)
        self.assertIsNone(trend.contextualize(None, signal))


class TestEvaluation(TestCase):
    def tape(self, moves, changes):
        last = 100
        result = [dict(date="2025-12-31", direction="flat", atr=1, ready=True, close=last)]
        for b, delta, d in zip(series(len(moves)), moves, changes, strict=True):
            last += delta
            result.append(dict(date=b["date"], direction=d, atr=1, ready=True, close=last))
        return result

    def check(self, data):
        return trend_eval.evaluate({"BTC": data}, periods=[(2026, 2026)])[0]

    def test_no_credit_for_late_detection_or_absent_calls(self):
        x = self.check(self.tape([1] * 20 + [-1] * 20, ["flat"] * 10 + ["up"] * 30))
        self.assertEqual(
            (x["windows"], x["detected"], x["early"], x["majority"], x["lag"]), (2, 1, 0, 0, 10)
        )
        self.assertEqual((x["upDetected"], x["downDetected"]), (1, 0))
        x = self.check(self.tape([1] * 20, ["flat"] * 20))
        self.assertEqual((x["windows"], x["detected"], x["lag"]), (1, 0, None))

    def test_length_only_changes_retrospective_buckets(self):
        tape = self.tape([1] * 40, ["up"] * 40)
        for n in (10, 20, 40):
            measured = trend_eval.evaluate({"BTC": tape}, periods=[(2026, 2026)], length=n)[0]
            self.assertEqual(measured["early"], 40 // n)
            self.assertEqual(measured["starts"], 1)
            self.assertEqual(measured["follow"], 1)
        with self.assertRaises(ValueError):
            trend_eval.evaluate({}, length=5)

    @skipUnless((DATA / "trend/answers").is_dir(), "离线包任务")
    def test_original_reviewer_cannot_erase_a_weak_signal_or_break_a_tie(self):
        with patch.object(harness, "ask", side_effect=AssertionError):
            actual = trend_probe.run(DATA)
        self.assertEqual(actual, probe.read(model.ROOT / "docs/trend-probe.json"))
        self.assertEqual(actual["status"], {"ok": 35})
        a, b, c, mini = actual["days"]
        self.assertEqual([x["valid"] for x in (a, b, c)], [13, 13, 9])
        self.assertEqual([x["phase"] for x in b["observations"]], ["阴跌", "极端恐惧"])
        self.assertEqual(b["direction"], "wait")
        self.assertIsNone(b["review"])
        self.assertEqual(mini["review"]["direction"], "wait")
        self.assertEqual(mini["observations"][0]["score"], 60.9)
        self.assertEqual(mini["observations"][0]["level"], "弱")

    def test_opposite_close_must_be_first_and_full_horizon_required(self):
        for moves, expected in [([-2, 4], "falseStarts"), ([2, -4], "follow"), ([0.1, 0.1], "pending")]:
            row = self.check(self.tape([0] + moves + [0] * 8, ["up"] * 11))
            self.assertEqual(row[expected], 1)
            self.assertEqual(row["starts"], 1)
        x = self.check(self.tape([1] * 10, ["up"] * 10))
        self.assertEqual((x["starts"], x["excludedStarts"]), (0, 1))
        x = self.check(self.tape([1, -1] * 10, ["down", "flat", "up"] + ["flat"] * 17))
        self.assertEqual((x["rangeBlocks"], x["rangeDays"], x["turns"]), (1, 2, 1))

    @skipUnless(SNAPSHOT.is_file(), "完整报价随离线包提供")
    def test_nine_weeks_visible_only_at_final_close(self):
        data = probe.read(SNAPSHOT)
        by_date = {row["date"]: row for row in trend.series("BTC", data)}
        self.assertEqual(by_date["2026-12-05"]["weeksDown"], 8)
        self.assertEqual(by_date["2026-12-06"]["weeksDown"], 9)
        self.assertEqual(by_date["2026-12-12"]["weeksDown"], 9)
        self.assertEqual(by_date["2026-10-12"]["watch"], "down")
        self.assertEqual(by_date["2026-10-14"]["direction"], "flat")
        self.assertEqual(by_date["2026-10-15"]["direction"], "down")
        self.assertEqual(by_date["2026-12-06"]["duration"], 53)
        for day in ("2026-10-12", "2026-10-15", "2026-11-13", "2026-12-04", "2026-12-06"):
            self.assertEqual(trend.latest("BTC", [b for b in data if b["date"] <= day]), by_date[day])

    @skipUnless(
        (DATA / "trend/early/BTC.json").is_file() and (DATA / "windows/answers").is_dir(), "离线包测试"
    )
    def test_rebuild_snapshot_without_network_or_model(self):
        with (
            patch.object(harness, "ask", side_effect=AssertionError),
            patch("leek.market.fetch_history", side_effect=AssertionError),
        ):
            r = trend_report.run(DATA)
        self.assertEqual(r, probe.read(model.ROOT / "docs/trends.json"))
        for measured, base in zip(r["metrics"], r["baseline"], strict=True):
            self.assertEqual(measured["windows"], base["windows"])
            self.assertEqual(
                measured["starts"], sum(measured[k] for k in ("pending", "follow", "falseStarts"))
            )
        self.assertEqual(r["cases"][0]["change"], -46.34)
        self.assertTrue(all(b["close"] < b["open"] for b in r["cases"][0]["bars"]))
