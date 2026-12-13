"""Independent gates, execution calendar and diagnostics on local prices."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from leek import graded_control as g
from tests.test_flow_control import bars


def row(i, level, *, strict=False, symbol="BTC", score=90):
    return dict(
        symbol=symbol,
        cutoff=f"2026-06-{i + 1:02}",
        index=i,
        strict="上涨后磨盘" if strict else "未共振",
        level=level,
        phase="极端恐惧" if level != "无" else "未共振",
        score=score,
    )


class GradedTests(unittest.TestCase):
    def test_isolate_size_veto_from_other_relaxed_conditions(self):
        counts = dict(sample=11, waiting=7, low=7, buyers=3, small=2)
        item = dict(row(0, "弱"), counts=counts)
        self.assertTrue(g.size_only(item))
        for update in (dict(buyers=4), dict(small=3), dict(low=3)):
            self.assertFalse(g.size_only(dict(item, counts=dict(counts, **update))))
        self.assertFalse(g.size_only(dict(item, strict="极端恐惧")))

    def test_score_does_not_override_evidence(self):
        item = row(0, "无", score=99)
        self.assertFalse(g.triggers(item, "graded"))
        self.assertTrue(g.triggers(item, "rotation"))
        self.assertTrue(g.triggers(row(0, "无", strict=True), "strict"))

    def test_hold_is_shared_across_grades_but_not_strategies(self):
        early = row(0, "弱")
        nxt = row(1, "强", strict=True)
        last = row(5, "中")
        other = row(1, "中", symbol="MU")
        tape = [early, nxt, other, last]
        self.assertEqual(g.choose(tape, "graded"), [early, other, last])
        self.assertEqual(g.choose(tape, "rotation"), [early, other, last])
        self.assertEqual(g.choose(tape, "mediumPlus"), [nxt, other])
        self.assertEqual(g.choose(tape, "strongOnly"), [nxt])
        self.assertEqual(g.choose(tape, "strict"), [nxt])
        with self.assertRaises(ValueError):
            g.choose([last, early], "graded")

    def test_trim_exactly_one_highest_and_mix(self):
        base = {"BTC": 0.1, "KO": -0.2}
        rows = [
            dict(row(0, "中"), net=0.3),
            dict(row(5, "强"), net=0.3),
            dict(row(1, "弱", symbol="KO"), net=-0.1),
        ]
        r = g.describe(rows, base)
        self.assertAlmostEqual(r["sameMixMean"], 0)
        self.assertAlmostEqual(r["meanWithoutBest"], 0.1)
        self.assertAlmostEqual(r["meanWithoutWorst"], 0.3)
        self.assertEqual((r["n"], r["wins"], r["nWithoutBest"]), (3, 2, 2))
        self.assertIsNone(g.describe(rows[:1], base)["meanWithoutBest"])
        self.assertIsNone(g.describe([], base)["meanNet"])
        self.assertIsNone(g.describe([], base)["overSameMix"])

    def test_cross_asset_blackout_baseline_and_only_one_panel(self):
        tape = bars("2026-06-01", 16)
        labels = [
            dict(
                date=x["date"],
                rule=dict(
                    phase="未共振", sample=12, grade=dict(phase="极端恐惧", level="中", score=70.1)
                ),
            )
            for x in tape
        ]
        labels[6]["rule"]["phase"] = "极端恐惧"
        with (
            patch.object(g, "ASSETS", {"BTC": None}),
            patch.object(g, "walk", return_value=labels) as walk,
        ):
            output = g.compare({"BTC": tape}, [dict(start="2026-06-06", end="2026-06-06")])
        walk.assert_called_once_with("BTC", tape, enhanced=True)
        self.assertEqual(output["calendar"], dict(closes=16, noExit=5, excluded=6, eligible=5))
        self.assertEqual(output["allDays"]["total"]["n"], 5)
        first = output["days"][0]
        self.assertEqual(
            (first["cutoff"], first["entry"], first["end"]), ("2026-06-07", "2026-06-08", "2026-06-12")
        )
        self.assertEqual(first["selected"], ["rotation", "strict", "graded", "mediumPlus"])
        self.assertAlmostEqual(first["net"], tape[11]["close"] / tape[7]["open"] - 1 - 0.002)
        graded = output["policies"]["graded"]
        self.assertEqual(graded["levels"]["中"]["n"], 1)
        self.assertEqual(output["entryOverlap"]["both"]["n"], 1)
        self.assertEqual(graded["byStrict"]["newSignal"]["triggered"], 4)
        self.assertEqual(graded["total"]["occupied"], 4)
        self.assertEqual(graded["byStrict"]["newSignal"]["n"], 0)
        self.assertIsNone(output["policies"]["strongOnly"]["total"]["winRate"])

    def test_return_cannot_determine_schedule(self):
        tape = bars("2026-06-01", 20)
        labels = [row(i, "中") for i in range(15)]
        future = deepcopy(tape)
        future[5]["close"] *= 5
        a, b = deepcopy(labels), deepcopy(labels)
        g.settle(a, {"BTC": tape})
        g.settle(b, {"BTC": future})
        self.assertNotEqual(a[0]["net"], b[0]["net"])
        self.assertEqual(
            [r["cutoff"] for r in g.choose(a, "graded")], [r["cutoff"] for r in g.choose(b, "graded")]
        )

    def test_strict_entries_match_v03_on_original_inputs(self):
        folder = g.ROOT / "data/replay/bars"
        ref = json.loads((g.ROOT / "docs/window-control.json").read_text(encoding="utf8"))
        if not all((folder / f"{s}.json").is_file() for s in ref["sha256"]):
            self.skipTest("No local price snapshots")
        report = g.analyze(folder)
        if ref["sha256"] != report["sha256"]:
            self.skipTest("Price snapshots changed since reference")
        actual = [
            (r["symbol"], r["cutoff"], r["strict"], r["net"])
            for r in report["days"]
            if "strict" in r["selected"]
        ]
        reference = [
            (r["symbol"], r["cutoff"], r["phase"], r["net"]) for r in ref["postHocEnhanced"]["trades"]
        ]
        self.assertEqual(actual, reference)
        self.assertEqual(report["excludedIntervals"], ref["excludedIntervals"])
        for policy in g.POLICIES:
            prev = {}
            for r in report["days"]:
                if policy in r["selected"]:
                    self.assertGreater(r["entry"], prev.get(r["symbol"], ""))
                    prev[r["symbol"]] = r["end"]
