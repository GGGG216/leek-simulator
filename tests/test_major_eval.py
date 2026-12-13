"""Independent checks on event attribution, timing and the published replay."""

import json
from datetime import date, timedelta
from unittest import TestCase, skipUnless

from leek import major, major_eval, trend_eval
from leek.model import ROOT

DATA = ROOT / "data"
REPORT = ROOT / "docs/major-results.json"


def tape(values, directions, first="2025-12-31", resumed=()):
    """Hand-written states. A resumed day deliberately has no start."""
    rows = []
    anchor = date.fromisoformat(first)
    event_day, active = None, 0
    for i, (close, side) in enumerate(zip(values, directions, strict=True)):
        day = str(anchor + timedelta(days=i))
        changed = not i or side != directions[i - 1]
        started = side != "flat" and changed and i not in resumed
        if started:
            event_day, active = day, 0
        if side != "flat":
            active += 1
        rows.append(
            dict(
                date=day,
                close=close,
                started=started,
                resumed=i in resumed,
                ready=True,
                direction=side,
                medium=side,
                baseline=side,
                atr=1,
                eventDate=event_day,
                activeDays=active if side != "flat" else 0,
            )
        )
    return rows


class TestMajorEvents(TestCase):
    def test_merge_by_date_and_ignore_unfinished_bars(self):
        a = dict(date="2020-10-01", open=5, high=6, low=4, close=6, volume=500, complete=True)
        b = dict(a, date="2020-10-02")
        incomplete = dict(b, complete=False, close=7)
        self.assertEqual(major_eval._merge([a], [incomplete, b, a]), [a, b])
        self.assertEqual(major_eval._merge([incomplete]), [])
        with self.assertRaises(ValueError):
            major_eval._merge([a], [dict(a, close=4)])

    def test_first_close_only_with_complete_followup(self):
        def outcome(next_closes, side="up"):
            rows = [dict(close=100, atr=1)]
            rows += [dict(close=c, atr=300, low=10, high=200) for c in next_closes]
            return major_eval._outcome(rows, 0, side)

        self.assertEqual(outcome([103, 97] + [100] * 38), "follow")
        self.assertEqual(outcome([103, 97] + [100] * 38, "down"), "reverse")
        self.assertEqual(outcome([100] * 39 + [97], "down"), "follow")
        self.assertEqual(outcome([100] * 40 + [103]), "pending")
        self.assertEqual(outcome([103] * 39), "excluded")

    def test_resumption_and_year_boundaries_do_not_create_starts(self):
        rows = tape(
            [100, 101, 103] + [99] * 40, ["up", "flat", "up"] + ["down"] * 40, "2025-12-30", resumed=(2,)
        )
        late = tape([1], ["flat"], "2026-01-01")
        report = major_eval.evaluate({"BTC": rows, "LATE": late, "SOXX": rows})
        self.assertEqual(report["symbols"], ["BTC", "LATE"])
        self.assertEqual(report["years"][-2]["counts"], {"BTC": 1, "LATE": None})
        self.assertEqual(report["years"][-1]["counts"], {"BTC": 1, "LATE": 0})
        self.assertEqual(report["years"][-2]["major"]["follow"], 1)
        self.assertEqual(report["years"][-1]["major"]["excluded"], 1)
        self.assertEqual(report["summary"]["medium"]["events"], 3)
        current, original = report["events"]
        self.assertTrue(current["ongoing"])
        self.assertEqual((original["duration"], original["end"]), (2, "2026-01-01"))
        self.assertEqual(original["resumptions"], 1)
        self.assertFalse(original["ongoing"])

    def test_rolling_window_handles_ties_leap_year_and_prior_december(self):
        starts = [dict(date=d) for d in ("2024-01-01", "2024-12-30", "2024-12-31", "2024-12-31")]
        self.assertEqual(major_eval._peak(starts[:2])["max365"], 2)
        self.assertEqual(major_eval._peak(starts)["max365"], 3)
        self.assertEqual(major_eval._peak(starts, 2025), dict(max365=3, max365End="2025-01-01"))
        self.assertEqual(major_eval._peak(starts, 2026), dict(max365=0, max365End=None))

    def test_only_the_outcome_depends_on_future_prices_at_start(self):
        def replay(values):
            bars = [
                dict(
                    date=str(date(2025, 1, 1) + timedelta(days=i)),
                    open=c,
                    close=c,
                    high=c + 0.1,
                    low=c - 0.1,
                    complete=True,
                    volume=1,
                )
                for i, c in enumerate(values)
            ]
            points = major.series("BTC", bars)
            rows = [dict(p, close=b["close"]) for b, p in zip(bars, points, strict=True)]
            return points, major_eval.events("BTC", rows)

        up, follow = replay(list(range(100, 200)))
        n = next(i + 1 for i, r in enumerate(up) if r["started"])
        prefix = list(range(100, 100 + n))
        frozen, unknown = replay(prefix)
        down, reverse = replay(prefix + [prefix[-1] - i for i in range(1, 51)])
        self.assertEqual(frozen, up[:n])
        self.assertEqual(frozen, down[:n])
        self.assertEqual(
            [x[0]["outcome"] for x in (unknown, follow, reverse)], ["excluded", "follow", "reverse"]
        )
        self.assertEqual(len({(x[0]["date"], x[0]["direction"]) for x in (unknown, follow, reverse)}), 1)


class TestMajorWindows(TestCase):
    def test_prior_state_not_a_new_alert_and_day_21_is_late(self):
        closes = list(range(100, 141)) + list(range(139, 99, -1)) + list(range(101, 141))
        rows = tape(closes, ["up"] * 41 + ["flat"] * 20 + ["down"] * 60)
        main = major_eval._windows(major_eval._blocks(rows, 0), "direction")
        self.assertEqual((main["early"], main["earlyStarts"], main["lag"]), (1, 0, 10))
        self.assertEqual((main["detected"], main["missed"], main["majority"]), (2, 1, 1))
        reference = trend_eval.evaluate({"BTC": rows}, periods=[(2026, 2026)], length=40)[0]
        for key in ("blocks", "windows", "early", "detected", "majority", "sameDays", "lag"):
            self.assertEqual(main[key], reference[key])
        self.assertEqual(len(list(major_eval._blocks(rows, 10))), 2)

    def test_indirect_moves_do_not_raise_primary_sample_count(self):
        # Alternating +2/-1 moves leave a large net change at only one-third efficiency.
        values = [100]
        for move in [2, -1] * 20 + [1, -1] * 20:
            values.append(values[-1] + move)
        rows = tape(values, ["up"] * len(values))
        report = major_eval.evaluate({"BTC": rows})
        main = report["summary"]["major"]
        self.assertEqual((main["windows"], main["rangeBlocks"], main["rangeDays"]), (0, 1, 40))
        self.assertEqual(report["choppy"]["major"]["windows"], 1)
        rows[0]["ready"] = False
        self.assertEqual(major_eval.evaluate({"BTC": rows})["choppy"]["major"]["windows"], 0)

    def test_published_totals_are_reconcilable(self):
        report = json.loads(REPORT.read_text(encoding="utf8"))
        self.assertEqual(len(report["symbols"]), 9)
        self.assertNotIn("SOXX", report["symbols"])
        self.assertEqual(report["recent"], report["events"][:20])
        self.assertEqual(len(report["events"]), report["summary"]["major"]["events"])
        self.assertEqual([p["offset"] for p in report["offsets"]], [0, 10, 20, 30])
        for method, stats in report["summary"].items():
            self.assertEqual(stats["windows"], stats["detected"] + stats["missed"])
            self.assertEqual(
                stats["events"], sum(stats[k] for k in ("follow", "reverse", "pending", "excluded"))
            )
            for field in ("events", "windows", "early", "reverse", "excluded"):
                self.assertEqual(
                    stats[field], sum(x[method][field] for x in report["bySymbol"].values())
                )
                self.assertEqual(stats[field], sum(x[method][field] for x in report["years"]))
        for year in report["years"]:
            self.assertEqual(year["major"]["events"], sum(x or 0 for x in year["counts"].values()))

    @skipUnless((DATA / "trend/early/BTC.json").is_file(), "历史行情包未安装")
    def test_snapshot_reproduces_offline(self):
        report = major_eval.run(DATA)
        self.assertEqual(report, json.loads(REPORT.read_text(encoding="utf8")))
        self.assertEqual(report["cases"][0]["change"], -46.34)
        self.assertEqual(
            [p["major"]["first"] for p in report["cases"]], ["2026-11-01", None, "2026-10-21"]
        )
