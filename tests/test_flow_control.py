"""Price-only control checks do not need local market caches or a network."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from leek import flow_control as control
from leek import replay
from leek.model import DAY, execute, new_account


def bars(start="2026-05-12", length=35):
    result = []
    first = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    for i in range(length):
        dt = first + timedelta(days=i)
        price = 300 - i
        result.append(
            dict(
                date=dt.date().isoformat(),
                ts=int(dt.timestamp()),
                complete=True,
                open=price + 0.5,
                close=price,
                low=price - 1,
                high=price + 1,
                volume=400,
            )
        )
    return result


def votes(now, buys=2):
    return [
        dict(
            id=f"p{i}",
            ts=now,
            bias="抄底" if i < 4 else "中性",
            before=0.1,
            room=0.02,
            delta=0.002 if i < buys else 0.0,
            weight=0.102,
            archetype="technical",
            action="buy" if i < buys else "hold",
        )
        for i in range(8)
    ]


class FlowControlTests(unittest.TestCase):
    def test_fresh_unique_votes_and_down_filter(self):
        row = dict(ts=900, ret5=-0.1)
        v = votes(900)
        self.assertEqual(control.screen(row, [*v[:7], v[0]])[0], "tooFewVotes")
        v[-1]["ts"] = 899
        self.assertEqual(control.screen(row, v)[0], "tooFewVotes")
        v[-1]["ts"] = 901
        self.assertEqual(control.screen(row, v)[0], "tooFewVotes")
        self.assertEqual(control.screen(dict(row, ret5=0), votes(900))[0], "notDown")

    def test_short_room_and_trade_threshold(self):
        row = dict(ts=900, ret5=-0.01)
        v = votes(900)
        # All ending weights coincide. Only the signed trade, not fee drift
        # in the ending weight, determines the 0.2 percentage point test.
        v[2]["delta"] = 0.0019999
        arm, members = control.screen(row, v)
        self.assertEqual(arm, "atLeastHalf")
        self.assertEqual([m["added"] for m in members], [True, True, False, False])
        v[3]["before"] = -0.01
        self.assertEqual(control.screen(row, v)[0], "belowHalf")
        v[2]["room"] = 0.01999
        self.assertEqual(control.screen(row, v)[0], "tooFewDip")

    def test_reset_precedes_snapshot(self):
        p = replay.panel("GOLD")[0]
        now = 200 * DAY
        a = new_account(p, now - 91 * DAY)
        a["lots"]["GOLD"] = dict(qty=2, entry=100, opened=now - 20 * DAY)
        a["cash"] -= 200
        row = dict(close=100, ts=now)
        decision = dict(target=0.1, bias="抄底", mood="平静", text="", plan="")
        with patch.object(control, "fallback", return_value=decision):
            v = control.fresh_votes("GOLD", row, [p], {p["id"]: a})[0]
        self.assertEqual(v["before"], 0)
        self.assertEqual(v["room"], p["risk"])
        self.assertAlmostEqual(v["delta"], 0.1)
        self.assertGreater(v["weight"], v["delta"])

    def test_schedule_and_positions_match_baseline_after_resets(self):
        tape = bars("2026-01-01", 190)
        events = []

        def remember(p, a, prices, symbol, decision, ts):
            event = execute(p, a, prices, symbol, decision, ts)
            events.append((p["id"], ts, event["cycle"], event["weight"]))
            return event

        with patch.object(replay, "execute", side_effect=remember):
            replay.baseline("GOLD", tape)
        baseline = list(events)
        self.assertTrue(any(e[2] >= 2 for e in baseline))
        events.clear()
        with patch.object(control, "execute", side_effect=remember):
            control.walk("GOLD", tape)
        self.assertEqual(events, baseline)

    def test_five_bars_shared_between_arms_and_scored_after_entry(self):
        tape = bars()

        def synthetic(symbol, row, group, accounts):
            return votes(row["ts"], buys=3 if row["date"].endswith("01") else 1)

        with patch.object(control, "fresh_votes", side_effect=synthetic):
            daily, trades, _ = control.walk("GOLD", tape)
            _, strict, _ = control.walk("GOLD", tape, [("2026-06-03", "2026-06-04")])
        self.assertEqual([t["cutoff"] for t in trades], ["2026-06-01", "2026-06-06"])
        self.assertEqual([t["arm"] for t in trades], list(control.ARMS))
        self.assertEqual(control.counts(daily)["taken"], 2)
        self.assertEqual(trades[0]["end"], "2026-06-06")
        self.assertAlmostEqual(trades[0]["net"], tape[25]["close"] / tape[21]["open"] - 1 - 0.002)
        self.assertEqual(strict[0]["cutoff"], "2026-06-05")

    def test_blackout_includes_cutoff_and_touching_holding_window(self):
        tape = bars("2026-08-10", 20)
        blocked, window = control.event_exclusion("BTC", tape)
        self.assertEqual(window, ["2026-08-18", "2026-08-23"])
        self.assertEqual(blocked, set(range(3, 14)))
        self.assertEqual(control.event_exclusion("PEPE", tape), (set(), None))

    def test_diagnostic_removes_only_one_best(self):
        batch = [
            dict(symbol="KO", cutoff=str(i), arm="belowHalf", net=x)
            for i, x in enumerate([0.1, -0.05, 0.1, 0.0])
        ]
        stats = control.performance(batch)
        self.assertEqual(stats["belowHalf"]["wins"], 2)
        diag = stats["belowHalf"]["exploratory"]
        self.assertAlmostEqual(diag["medianNet"], 0.05)
        self.assertAlmostEqual(diag["meanNetWithoutBest"], 0.05 / 3)
        self.assertIsNone(stats["atLeastHalf"]["meanNet"])
        self.assertIsNone(stats["atLeastHalf"]["winRate"])


if __name__ == "__main__":
    unittest.main()
