"""Offline signal-grade checks. Synthetic panels and archived answers only."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import agents, crowd, graded, model, runtime, technical, watch
from tests.test_model import START, _market, _votes
from tests.test_windows import add, voters


def minimax():
    panel = voters(11)
    panel[6]["confidence"] = "低"
    for person, size in zip(panel[7:10], (0.15, 0.05, 0.035)):
        add(person, size)
    panel[-1].update(attention="淡出", barrier="兴趣消退")
    return panel


class EvidenceGrades(TestCase):
    def setUp(self):
        self.rally = technical.latest(_market([101, 102, 103, 104, 106], 250))

    def test_november_26_continuous_size_discount(self):
        group = minimax()
        state = crowd.measure(group, START, details=True)
        self.assertEqual(state["phase"], "未共振")
        self.assertEqual(
            [state[k] for k in ("sample", "waiting", "low", "buyers", "small", "lost")],
            [11, 7, 7, 3, 2, 1],
        )
        grade = state["grade"]
        self.assertEqual((grade["phase"], grade["level"], grade["score"]), (crowd.FEAR, "弱", 60.9))
        self.assertEqual([p["points"] for p in grade["parts"]], [19.1, 22.3, 14.5, 5.0])
        self.assertEqual(grade["excess"], 10.0)
        for limit, score in [(3, 58.5), (5, 60.9), (8, 63.9)]:
            check = graded.evaluate(state, state["rows"], allowance=limit)
            self.assertEqual((check["score"], check["level"]), (score, "弱"))
        with self.assertRaises(ValueError):
            graded.evaluate(state, group, allowance=0)
        signal = model.judge(group, self.rally, START)
        self.assertEqual((signal["direction"], signal["level"]), ("long", "弱"))

    def test_original_answers_preserve_both_mismatches_in_sensitivity_check(self):
        report = json.loads((model.ROOT / "docs/windows.json").read_text(encoding="utf8"))
        days = [d for p in report["periods"] for d in p["days"] if d["model"]]
        self.assertEqual(len(days), 9)
        expected = {
            "2026-06-28": [56.2, 57.4, 59.6],
            "2026-09-16": [58.4, 60.2, 62.9],
            "2026-11-26": [58.5, 60.9, 63.9],
        }
        observed = {}
        for day in days:
            state = day["model"]
            self.assertEqual(state["phase"], "未共振")
            for limit in (3, 5, 8):
                result = graded.evaluate(state, state["rows"], allowance=limit)
                if limit == 5:
                    self.assertEqual(result, state["grade"])
                if result["level"] != "无":
                    self.assertEqual((result["phase"], result["level"]), (crowd.FEAR, "弱"))
                    observed.setdefault(day["date"], []).append(result["score"])
        self.assertEqual(observed, expected)

    def test_small_order_reference_is_not_a_veto(self):
        group = minimax()
        scores = []
        for size in (0.049999, 0.05, 0.050001, 0.08, 0.15, 0.4):
            add(group[7], size)
            g = crowd.measure(group, START)["grade"]
            self.assertEqual(g["phase"], crowd.FEAR)
            scores.append(g["score"])
        self.assertEqual(len(set(scores[:3])), 1)
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertLess(scores[-1], scores[2])
        self.assertEqual(
            [graded.level(x) for x in (0, 44.9, 45, 64.9, 65, 79.9, 80, 100)],
            ["无", "无", "弱", "弱", "中", "中", "强", "强"],
        )

    def test_high_score_still_requires_sample_cross_style_and_freshness(self):
        for kind in ("few", "same_style", "unavailable", "stale"):
            with self.subTest(kind=kind):
                group = voters(7 if kind == "few" else 10)
                add(group[-1], 0.01)
                if kind == "same_style":
                    for person in group:
                        person["archetype"] = "herd"
                if kind == "unavailable":
                    for person in group[:3]:
                        person["modelStatus"] = "refusal"
                signal = model.judge(group, self.rally, START, stale=kind == "stale")
                g = signal["crowd"]["grade"]
                self.assertGreater(g["score"], 45)
                self.assertEqual((signal["direction"], g["level"]), ("wait", "无"))

    def test_position_left_after_sale_or_covering_short_is_not_an_addition(self):
        group = voters()
        group[-2].update(before=0.20, weight=0.10, delta=-0.10, longDelta=-0.10, action="sell")
        group[-1].update(before=-0.10, weight=0, delta=0.10, longDelta=0, action="buy")
        for size, qualified in [(0, False), (0.001, False), (0.002, True)]:
            group[-1].update(weight=size, delta=0.10 + size, longDelta=size)
            state = crowd.measure(group, START)
            self.assertEqual(state["buyers"], int(qualified))
            self.assertEqual(state["grade"]["phase"] == crowd.FEAR, qualified)

    def test_majority_still_interested_and_minority_buying_required(self):
        panel = voters()
        for person in panel[-4:]:
            add(person, 0.02)
        self.assertEqual(crowd.measure(panel, START)["grade"]["phase"], crowd.FEAR)
        panel[5].update(constraint="仓位上限")
        self.assertEqual(crowd.measure(panel, START)["grade"]["level"], "无")
        add(panel[5], 0.02)
        self.assertEqual(crowd.measure(panel, START)["grade"]["level"], "无")

    def test_waiting_for_pullback_requires_prior_rally_and_tie_defers(self):
        panel = voters(8)
        for person in panel[:3]:
            person["barrier"] = "等回调"
        panel[6].update(attention="淡出", barrier="兴趣消退")
        add(panel[7], 0.075)
        self.assertEqual(crowd.measure(panel, START)["grade"]["phase"], crowd.FEAR)
        tied = crowd.measure(panel, START, rally=True)["grade"]
        self.assertEqual([c["score"] for c in tied["candidates"][:2]], [63.1, 63.1])
        self.assertEqual(tied["level"], "无")
        self.assertIn("同分", tied["reason"])
        add(panel[7], 0.15)
        self.assertEqual(crowd.measure(panel, START, rally=True)["grade"]["phase"], crowd.GRIND)

    def test_active_exits_are_unique_and_use_original_watchlist(self):
        group = voters(10)
        group[0].update(attention="淡出", barrier="兴趣消退")
        exits = group[:2] + group[6:] + group[6:]
        # The current answer wins for IDs already present, including an active observer.
        state = crowd.measure(group[:6], START, removed=exits, roster=11)
        g = state["grade"]
        self.assertEqual((state["sample"], g["removed"], g["lost"], g["sample"]), (6, 4, 5, 10))
        self.assertEqual((g["phase"], g["score"], g["level"]), (crowd.LOST, 45.5, "弱"))
        self.assertEqual(
            crowd.measure(group[:6], START, removed=exits, roster=12)["grade"]["level"], "无"
        )
        self.assertEqual(
            crowd.measure(group[:6], START, removed=exits, stale=True)["grade"]["level"], "无"
        )

    def test_missing_votes_do_not_imply_withdrawal(self):
        exits = voters(8)
        for evidence in ([], exits[:7], exits[:2] * 4):
            self.assertEqual(model.judge([], self.rally, START, removed=evidence)["direction"], "wait")
        active = model.judge([], self.rally, START, removed=exits, roster=10)
        self.assertEqual((active["phase"], active["level"]), (crowd.LOST, "强"))
        self.assertEqual(sum(active["counts"].values()), 0)
        self.assertEqual(model.judge([], {}, START, removed=exits)["direction"], "wait")

    def test_short_signals_need_live_votes_and_new_long_exposure(self):
        votes = _votes()
        self.assertEqual(model.judge(votes, self.rally, START)["direction"], "short")
        for changes in (
            dict(ts=START - model.DAY - 1),
            dict(ts=START + 1),
            dict(longDelta=0),
            dict(longDelta=-0.1, action="sell"),
            *(dict(modelStatus=s) for s in ("error", "refusal", "backoff", "quota")),
        ):
            with self.subTest(changes=changes):
                group = [dict(v, **changes) for v in votes]
                result = model.judge(group, self.rally, START)
                self.assertEqual((result["direction"], result["level"]), ("wait", "无"))

    def test_opposite_candidates_cannot_issue_a_direction(self):
        panel = minimax()
        for person in panel[6:10]:
            person["bias"] = "追涨"
        signal = model.judge(panel, self.rally, START)
        self.assertEqual(
            [p["name"] for p in signal["phases"] if p["qualified"]], ["极端高潮", crowd.FEAR]
        )
        self.assertEqual((signal["direction"], signal["level"]), ("wait", "无"))
        self.assertIn("相反", signal["reason"])

    def test_review_can_veto_but_never_flip_or_upgrade(self):
        panel = minimax()
        signal = model.judge(panel, self.rally, START)
        for reply in ("long", "wait", "short"):

            def ask(prompt):
                self.assertIn('"level":"弱"', prompt)
                self.assertIn('"longDelta":0.15', prompt)
                return dict(direction=reply, reason="测试", invalidation="证据不足", level="强")

            reviewed = agents.review(signal, panel, self.rally, "", ask=ask, live=True)
            expected = ("long", "弱") if reply == "long" else ("wait", "无")
            self.assertEqual((reviewed["direction"], reviewed["level"]), expected)
            self.assertEqual(reviewed["crowd"]["grade"]["score"], 60.9)
        self.assertEqual(signal["level"], "弱")

    def test_focus_cannot_force_a_paused_trader_to_open(self):
        with TemporaryDirectory() as tmp:
            app = runtime.Runtime(Path(tmp), focus="BTC")
            self.addCleanup(app.store.db.close)
            app.limit = 10
            person = dict(model.people()[0], symbols=["BTC"])
            account = model.new_account(person, START)
            app.persons = [person]
            app.accounts = {person["id"]: account}
            app.tape = {"BTC": [dict(self.rally, ts=START, close=106.0)]}
            watch.after(
                person,
                account,
                dict(
                    ts=START,
                    symbol="BTC",
                    nextWatch="休息",
                    engine="deepseek",
                    action="hold",
                    bias="中性",
                ),
            )
            account["next"] = START + 1  # Force a scheduling check while still resting.
            with patch.object(app, "call", side_effect=AssertionError("unexpected request")):
                app.simulate(START + 1)
            self.assertFalse(account["history"])
            self.assertGreater(account["next"], START + 1)
