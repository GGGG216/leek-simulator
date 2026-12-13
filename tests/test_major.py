"""Live 40-session detector boundaries, independent of the retrospective labels."""

from copy import deepcopy
from datetime import date, timedelta
from unittest import TestCase

from leek import major, trend
from tests.test_trend import path


class TestMajor(TestCase):
    def test_each_prefix_and_cached_readings_match_the_full_tape(self):
        bars = path(list(range(100, 145)) + [120, 119, 145] + list(range(146, 70, -2)))
        before = deepcopy(bars)
        full = major.series("BTC", bars)
        cached = trend.series("BTC", bars)
        self.assertEqual(major.series("BTC", bars, readings=cached), full)
        for n in range(len(bars) + 1):
            self.assertEqual(major.series("BTC", bars[:n]), full[:n], n)
        self.assertEqual(bars, before)

    def test_unfinished_price_shock_cannot_start_or_reverse_a_signal(self):
        bars = path(range(100, 151))
        self.assertIsNone(major.latest("BTC", []))
        self.assertIsNone(major.latest("BTC", [dict(bars[0], complete=False)]))
        for n in (44, 50):
            shock = dict(bars[n], close=1, low=1, complete=False)
            closed = major.latest("BTC", bars[:n])
            self.assertEqual(major.latest("BTC", bars[:n] + [shock]), closed)
            self.assertEqual(closed["historyDays"], n)
            self.assertEqual(closed["ready"], n >= 45)

    def test_reject_misaligned_cache_duplicate_or_reordered_dates(self):
        bars = path(range(100, 150))
        readings = trend.series("BTC", bars)
        for invalid in (bars + bars[-1:], bars[::-1]):
            with self.assertRaises(ValueError):
                major.series("BTC", invalid)
        for invalid in (readings[:-1], readings[::-1], readings + readings[:1]):
            with self.assertRaises(ValueError):
                major.series("BTC", bars, readings=invalid)

    def test_one_breakout_or_two_consecutive_candidates(self):
        bars = path(range(100, 146))
        first = major.series("BTC", bars)[44]
        self.assertTrue(first["started"])
        self.assertEqual(first["move40"], round(40 / first["atr"], 2))
        self.assertEqual(first["ma40"], 124.5)
        # Both closes are below yesterday's wick. One candidate is insufficient.
        bars[43]["high"] = 146
        a, b = major.series("BTC", bars)[-2:]
        self.assertEqual((a["candidate"], a["direction"]), ("up", "flat"))
        self.assertFalse(a["started"])
        self.assertTrue(b["started"])
        self.assertEqual(b["eventDate"], b["date"])

    def test_exit_after_two_opposed_closes_and_resume_without_counting_the_gap(self):
        rows = major.series("BTC", path(list(range(100, 145)) + [120, 119, 145]))
        start, dip, off, back = rows[-4:]
        self.assertEqual([r["direction"] for r in rows[-4:]], ["up", "up", "flat", "up"])
        self.assertFalse(dip["ended"])
        self.assertTrue(off["ended"])
        self.assertIsNone(off["eventDate"])
        self.assertTrue(back["resumed"])
        self.assertFalse(back["started"])
        self.assertEqual(back["eventDate"], start["date"])
        self.assertEqual((back["duration"], back["activeDays"], back["count365"]), (1, 3, 1))

    def test_eight_weak_days_and_exact_same_side_merge_boundary(self):
        # The original start counts as session one, even across an interruption.
        for elapsed in (39, 40):
            rows = major.series("BTC", path([100] * 44 + [110] + [100] * (elapsed - 1) + [112]))
            self.assertTrue(rows[44]["started"])
            self.assertEqual(rows[51]["direction"], "up")
            self.assertTrue(rows[52]["ended"])
            latest = rows[-1]
            self.assertEqual(latest["started"], elapsed == 40)
            self.assertEqual(latest["resumed"], elapsed == 39)
            self.assertEqual(latest["count365"], 1 if elapsed == 39 else 2)
            self.assertEqual(latest["eventDate"], rows[44 if elapsed == 39 else -1]["date"])

    def test_opposite_confirmation_breaks_same_side_merge(self):
        bars = path(list(range(100, 145)) + [104, 99, 98, 97, 96, 95, 145, 146, 147, 148])
        latest = major.latest("BTC", bars)
        self.assertEqual([e["direction"] for e in latest["recent"]], ["up", "down", "up"])
        self.assertEqual(latest["count365"], 3)
        self.assertTrue(latest["started"])
        self.assertEqual(latest["activeDays"], 1)
        self.assertEqual(latest["eventDate"], latest["date"])

    def test_rolling_counts_expire_on_day_365_even_when_event_continues(self):
        bars = path(range(100, 300), first="2023-11-18")
        origin = date.fromisoformat(bars[44]["date"])
        # Fewer than 365 observations, but a full calendar window covering Feb 29.
        for delta, bar in zip((364, 365), bars[-2:]):
            bar["date"] = str(origin + timedelta(days=delta))
        rows = major.series("QQQ", bars)
        self.assertEqual(sum(r["started"] for r in rows), 1)
        self.assertEqual([r["count365"] for r in rows[-2:]], [1, 0])
        self.assertEqual(rows[-1]["eventDate"], str(origin))
        self.assertEqual(rows[-1]["activeDays"], len(rows) - 44)

    def test_ten_is_a_diagnostic_not_a_cap(self):
        moves = [110] * 15 + [90] * 15
        bars = path([100] * 50 + moves * 6)
        latest = major.latest("BTC", bars)
        self.assertEqual(latest["count365"], 12)
        self.assertEqual(len(latest["recent"]), 10)
        self.assertEqual(latest["direction"], "down")
        self.assertEqual(latest["recent"][0]["date"], latest["eventDate"])
