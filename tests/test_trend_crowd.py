"""A trend can exist without a matching crowd vote, and conversely."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import harness, model, replay
from leek import trend_crowd as audit
from tests.test_flow_control import bars


class CrowdContextTests(TestCase):
    def test_conflict_is_not_a_price_signal_or_a_second_vote(self):
        p = dict(date="2026-09-16", label="下行确认", direction="down")
        v = dict(
            direction="wait",
            level="无",
            phase="观察中",
            score=60.2,
            crowd=dict(sample=13, lost=0, grade=dict(removed=0)),
            phases=[
                dict(name="阴跌", people=4, riskOn=2, score=57, qualified=True),
                dict(name="极端恐惧", score=60.2, qualified=True),
            ],
        )
        row = audit.compare(p, v)
        self.assertEqual(row["context"], "wait")
        self.assertIsNone(row["score"])
        self.assertEqual(row["candidates"], {"阴跌": 57, "极端恐惧": 60.2})
        self.assertEqual((row["dipBuyers"], row["dipAdds"]), (4, 2))
        for side, context in (("short", "same"), ("long", "opposite")):
            self.assertEqual(audit.compare(p, dict(v, direction=side))["context"], context)
        self.assertEqual(
            audit.compare(dict(p, direction="flat"), dict(v, direction="long"))["context"], "flat"
        )

    def test_no_interpolation_or_double_counting(self):
        rows = [
            dict(
                date=f"2026-11-0{i}",
                phase="无人问津" if i != 3 else "观察中",
                side="long" if i != 3 else "wait",
                context="opposite" if i != 3 else "wait",
                dipQualified=False,
            )
            for i in range(1, 5)
        ]
        result = audit.summarize(rows)
        self.assertEqual(result["phases"]["无人问津"], 3)
        self.assertEqual([r["days"] for r in result["runs"]], [2, 1])
        self.assertNotIn("runs", audit.summarize(rows[::3], sampled=True))
        self.assertEqual(audit.summarize([], sampled=True)["side"], {})

    def test_only_strict_offline_answers_enter_model_group(self):
        jobs = [("BTC", "2026-06-30")] * 3 + [("BTC", "2026-07-27")]
        answers = [("ok", {"id": "p07"}), ("missingText", {}), ("error", None), ("refusal", None)]
        with (
            patch.object(audit.windows, "prepare", return_value=([], jobs)),
            patch.object(audit.windows, "answer", side_effect=answers) as read,
        ):
            groups, counts = audit.historical_votes(Path("."))
        self.assertTrue(all(c.kwargs == {"online": False} for c in read.call_args_list))
        self.assertEqual(sum(counts.values()), 4)
        self.assertEqual(groups[jobs[0]], [{"id": "p07"}])
        self.assertEqual(groups[jobs[-1]], [])

    def test_daily_votes_ignore_future_data_and_reject_inconsistent_overlaps(self):
        tape = bars("2026-03-01", 136)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def compute(history, original):
                replay.save(folder / "windows/news/BTC.json", [])
                replay.save(folder / "replay/bars/BTC.json", original)
                replay.save(folder / "trend/bars/BTC.json", history)
                return audit.compare_symbol(folder, "BTC", {})

            past = compute(tape[:-9], tape[:-9])
            all_days = compute(tape, tape)
            self.assertTrue(past)
            for d, values in past.items():
                self.assertEqual(values, all_days[d])
                self.assertIsNone(values[2])
            with self.assertRaisesRegex(ValueError, "历史价格不匹配"):
                compute(tape[:-1] + [dict(tape[-1], close=1)], tape)

    def test_frozen_panels(self):
        folder = model.ROOT / "data"
        if not (folder / "trend/bars/BTC.json").exists() or not (folder / "windows/answers").is_dir():
            self.skipTest("需本地行情与模型快照")
        with patch.object(harness, "ask", side_effect=AssertionError("offline replay")):
            report = audit.run(folder)
        self.assertEqual(report["status"], {"ok": 100, "error": 3, "missingText": 17})
        drop, quiet, first, second, fear, tracking = report["periods"]
        self.assertEqual(drop["model"]["days"], 0)
        self.assertEqual(drop["dynamic"]["side"], {"long": 11, "short": 10, "wait": 42})
        self.assertEqual(drop["dynamic"]["dipQualified"], 11)
        self.assertEqual(next(r["date"] for r in drop["daily"] if r["side"] == "short"), "2026-10-25")
        self.assertEqual(drop["dynamic"]["runs"][-1]["days"], 7)
        self.assertEqual((drop["newsDays"], drop["freshReplies"]), (11, 0))
        self.assertEqual(
            [p["model"]["days"] for p in (quiet, first, second, fear, tracking)], [2, 2, 2, 2, 1]
        )
        self.assertEqual(second["model"]["samples"][-1]["side"], "wait")
        self.assertEqual(fear["model"]["samples"][0]["score"], 60.9)
        self.assertEqual(report, audit.probe.read(model.ROOT / "docs/trend-crowd.json"))
