"""Offline calendar checks for v0.4. Signal generation and outcome measurement stay separate."""

import json
import unittest
from copy import deepcopy
from hashlib import sha256

from leek import spring_check as check
from tests.test_flow_control import bars


def row(b, level="中"):
    return dict(
        cutoff=b["date"],
        symbol="BTC",
        atr=2,
        strict="未共振",
        static=dict(level="无", phase="未共振", score=80),
        dynamic=dict(level=level, phase="极端恐惧", score=70),
    )


class SpringTests(unittest.TestCase):
    def test_no_future_in_rule_or_atr(self):
        tape = bars("2026-01-01", 170)
        earlier = [b for b in tape if b["date"] <= "2026-04-17"]
        short = check.observations("BTC", earlier)
        full = check.observations("BTC", tape)
        self.assertEqual(len(short), 17)
        self.assertEqual(short, full[:17])
        self.assertEqual(full[-1]["cutoff"], check.END)
        self.assertNotIn("outcome", full[0])
        # Mutate the final settlement prices and leave the decision prefix alone.
        changed = deepcopy(tape)
        for b in changed:
            if b["date"] > check.END:
                for field in ("open", "close", "low", "high"):
                    b[field] *= 5
        self.assertEqual(full, check.observations("BTC", changed))
        actual, other = [check.settle(full, t, "rotation") for t in (tape, changed)]
        self.assertEqual([r["cutoff"] for r in actual], [r["cutoff"] for r in other])
        self.assertEqual((actual[-1]["outcome"], other[-1]["outcome"]), ("opposite", "unresolved"))

    def test_trigger_cooldown_crosses_period_boundaries(self):
        rows = [row(b) for b in bars("2026-04-14", 7)]
        rows[1]["strict"] = "无人问津"
        rows[1]["dynamic"]["level"] = "强"
        self.assertEqual(check.select(rows, "static"), [])
        self.assertEqual([d["index"] for d in check.select(rows, "strict")], [1])
        self.assertEqual([d["index"] for d in check.select(rows, "dynamic")], [0, 5])
        for bad in ([rows[0], rows[0]], list(reversed(rows)), [rows[0], dict(rows[1], symbol="KO")]):
            with self.assertRaises(ValueError):
                check.select(bad, "dynamic")
        with self.assertRaises(ValueError):
            check.select(rows, "unknown")

    def test_price_direction_needs_majority_and_atr(self):
        def label(values, atr=2):
            return check.direction(100, atr, [dict(close=x) for x in values])

        self.assertEqual(label([101, 100, 101, 100, 102]), "confirmed")
        self.assertEqual(label([99, 100, 99, 100, 98]), "opposite")
        self.assertEqual(label([100, 100, 100, 101, 130]), "unresolved")
        self.assertEqual(label([101] * 5), "unresolved")
        self.assertEqual(label([100] * 5, 0), "unresolved")
        with self.assertRaises(ValueError):
            label([102] * 4)

    def test_dates_and_warmup_fail_closed(self):
        with self.assertRaises(ValueError):
            check.observations("BTC", bars("2026-03-01", 60))
        tape = bars(check.END, 6)
        rows = [row(tape[0])]
        for invalid in (
            tape[:-1],
            tape[:-1] + [dict(tape[-1], complete=False)],
            tape[:-1] + [dict(tape[-1], date="2026-06-01")],
            tape + [tape[-1]],
        ):
            with self.assertRaises(ValueError):
                check.settle(rows, invalid, "dynamic")
        event = check.settle(rows, tape, "dynamic")[0]
        self.assertEqual((event["entry"], event["exit"]), ("2026-05-16", "2026-05-20"))

    def test_archived_report_and_partitions(self):
        folder = check.ROOT / "data/replay/bars"
        reference = json.loads((check.ROOT / "docs/spring-check.json").read_text(encoding="utf8"))
        for symbol, expected in reference["sha256"].items():
            path = folder / f"{symbol}.json"
            if not path.is_file() or sha256(path.read_bytes()).hexdigest() != expected:
                self.skipTest("Original daily snapshots not available")
        report = check.analyze(folder)
        self.assertEqual(report, reference)
        for day in report["days"]:
            v = day["participation"]
            self.assertEqual(
                v["due"], sum(v[k] for k in ("opened", "sleeping", "snoozed", "skippedRemoved"))
            )
        for name, policy in report["policies"].items():
            self.assertEqual(report["samples"], sum(r["samples"] for r in policy["periods"]))
            self.assertEqual(policy["triggered"], sum(r["triggered"] for r in policy["periods"]))
            for field in ("n", "confirmed", "opposite", "unresolved"):
                self.assertEqual(policy["direction"][field], sum(r[field] for r in policy["periods"]))
            last = {}
            for event in report["trades"][name]:
                self.assertGreater(event["entry"], last.get(event["symbol"], ""))
                self.assertLess(event["exit"], "2026-06-01")
                last[event["symbol"]] = event["exit"]
