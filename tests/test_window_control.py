"""Synthetic calendars and prices for the cross-asset phase check."""

import unittest
from copy import deepcopy

from leek import window_control as ctrl
from tests.test_flow_control import bars


class WindowControlTests(unittest.TestCase):
    def setUp(self):
        self.tape = bars(start="2026-06-01", length=16)
        self.dates = [b["date"] for b in self.tape]
        self.labels = {
            date: dict(phase=ctrl.PHASES[i % 3], sample=10) for i, date in enumerate(self.dates)
        }

    def test_cross_market_inclusive_blackout_without_carryover(self):
        blocked = [dict(symbol="BTC", start="2026-06-06", end="2026-06-06")]
        days, picks = ctrl.score("MU", self.tape, self.labels, blocked)
        self.assertEqual([d["status"] for d in days[:6]], ["excluded"] * 6)
        self.assertEqual([t["cutoff"] for t in picks], ["2026-06-07"])
        self.assertEqual(ctrl.summarize(days, picks)["noExit"], 5)

    def test_holiday_gap_spanning_excluded_date(self):
        tape = [b for b in self.tape if b["date"] not in ("2026-06-06", "2026-06-07")]
        blocked = [dict(start="2026-06-07", end="2026-06-07")]
        _, picks = ctrl.score("KO", tape, self.labels, blocked)
        self.assertEqual(picks[0]["cutoff"], "2026-06-08")

    def test_shared_hold_and_next_open(self):
        days, picks = ctrl.score("AAPL", self.tape, self.labels, [])
        self.assertEqual([t["cutoff"] for t in picks], self.dates[:11:5])
        self.assertEqual([t["phase"] for t in picks], ["极端恐惧", "无人问津", "上涨后磨盘"])
        self.assertAlmostEqual(picks[0]["net"], self.tape[5]["close"] / self.tape[1]["open"] - 1 - 0.002)
        self.assertEqual(picks[1]["entry"], self.dates[6])
        s = ctrl.summarize(days, picks)
        self.assertEqual(
            (s["eligible"], s["triggered"], s["occupied"], s["performance"]["n"]), (11, 11, 8, 3)
        )
        self.assertEqual(s["performance"]["wins"], 0)
        self.assertEqual(s["phases"]["极端恐惧"]["triggered"], 4)

    def test_no_label_and_no_return_are_distinct(self):
        labels = {date: dict(phase="未共振") for date in self.dates}
        labels["2026-06-01"]["phase"] = "样本不足"
        days, picks = ctrl.score("KO", self.tape, labels, [])
        s = ctrl.summarize(days, picks)
        self.assertEqual((s["insufficient"], s["quiet"], s["triggered"]), (1, 10, 0))
        self.assertIsNone(s["performance"]["meanNet"])
        for phase in ctrl.PHASES:
            self.assertIsNone(s["phases"][phase]["winRate"])
        with self.assertRaises(ValueError):
            ctrl.select(self.dates[::-1], labels, [])

    def test_real_rule_panel_observes_only_prefix(self):
        tape = bars("2026-04-01", length=255)
        early = ctrl.walk("BTC", tape[:110])
        later = ctrl.walk("BTC", tape)
        self.assertGreater(len(early), 30)
        self.assertEqual(early, later[: len(early)])
        altered = deepcopy(tape)
        for row in altered[110:]:
            for k in ("open", "high", "low", "close", "volume"):
                row[k] *= 1.7
        changed = ctrl.walk("BTC", altered)
        self.assertEqual(early, changed[: len(early)])

    def test_exit_price_only_changes_performance(self):
        original, first = ctrl.score("QQQ", self.tape, self.labels, [])
        altered = deepcopy(self.tape)
        for row in altered[1:]:
            row["close"] *= 3
        changed, second = ctrl.score("QQQ", altered, self.labels, [])
        self.assertEqual(original, changed)
        self.assertNotEqual(first[0]["net"], second[0]["net"])
        self.assertEqual(first[0]["cutoff"], second[0]["cutoff"])

    def test_overlap_excludes_old_calendar_without_using_prices(self):
        tapes = {
            c.symbol: [{"date": r["date"], "complete": True} for r in bars(c.cutoff, 7)]
            for c in ctrl.CASES
        }
        self.assertEqual(ctrl.intervals(tapes)[-1]["end"], "2026-11-30")

    def test_original_event_uses_its_own_session_calendar(self):
        tapes = {c.symbol: bars(c.cutoff, length=10) for c in ctrl.CASES}
        soxx = tapes["SOXX"]
        soxx[3]["complete"] = soxx[4]["complete"] = False
        intervals = ctrl.intervals(tapes)
        self.assertEqual(len(intervals), 7)
        self.assertIn(dict(symbol="SOXX", start="2026-10-07", end="2026-10-14"), intervals)
        with self.assertRaises(ValueError):
            tapes["BTC"][0]["complete"] = False
            ctrl.intervals(tapes)
