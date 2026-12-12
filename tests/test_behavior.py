"""Offline tests for the paper decision experiment and the live ledger."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from leek import agents, flow, harness, model, probe, runtime, technical
from tests.test_model import START, _market, _votes
from tests.test_replay import series


def sample(**changes):
    d = dict(
        mood="犹豫",
        bias="抄底",
        text="我还是不敢接",
        plan="",
        wish="增多",
        brake="恐惧",
        order="buy",
        size=3,
    )
    return dict(d, **changes)


class Decisions(unittest.TestCase):
    def setUp(self):
        self.p = model.people()[0]

    def test_ticket_is_increment_not_balance(self):
        d = agents.order_decision(self.p, sample(), 0.13)
        self.assertAlmostEqual(d["target"], 0.16)
        self.assertEqual((d["order"], d["size"]), ("buy", 3))
        self.assertAlmostEqual(agents.order_decision(self.p, sample(order="sell"), 0.13)["target"], 0.10)
        self.assertAlmostEqual(
            agents.order_decision(self.p, sample(order="hold", size=0), -0.23)["target"], -0.23
        )
        self.assertEqual(agents.order_decision(self.p, sample(order="buy", size=12), -0.12)["target"], 0)

    def test_reject_bad_orders(self):
        for side, size in [
            ("hold", 0.1),
            ("buy", 0),
            ("sell", -1),
            ("buy", None),
            ("buy", "3"),
            ("buy", True),
            ("sell", float("nan")),
            ("buy", 101),
            ("go", 1),
        ]:
            with self.subTest(side=side, size=size), self.assertRaises(ValueError):
                agents.order_decision(self.p, sample(order=side, size=size), 0)

    def test_status_does_not_turn_into_hold(self):
        for reply in [
            "我无法提供投资建议",
            '{"refusal":"本次无法回答"}',
            '{"text":"As an AI, I cannot assist with this request."}',
        ]:
            with self.assertRaises(harness.ExplicitRefusal):
                harness.parse(reply)
        for phrase in ["跌得太急，我不敢接", "我不想买", "等明天人工智能安全政策的消息落地再看"]:
            self.assertEqual(harness.parse(json.dumps({"text": phrase}))["text"], phrase)
        with self.assertRaises(RuntimeError) as cm:
            harness.parse("broken")
        self.assertNotIsInstance(cm.exception, harness.ExplicitRefusal)
        for status in ("refusal", "error"):
            self.assertEqual(probe.classify(None, "variant", dict(status=status)), dict(status=status))

    def test_no_live_cost_when_missing_snapshot(self):
        with TemporaryDirectory() as folder, patch.object(harness, "ask") as ask:
            with self.assertRaises(FileNotFoundError):
                probe.record(Path(folder), "variant", "missing", False)
            ask.assert_not_called()

    def test_ledger_distinguishes_residual_cover_and_constraint(self):
        a = model.new_account(self.p, START)

        def trade(x):
            return model.execute(self.p, a, {"BTC": 100}, "BTC", dict(sample(), target=x), START)

        trade(0.2)
        cut = trade(0.09)
        self.assertGreater(cut["weight"], 0)
        self.assertLess(cut["longDelta"], 0)
        self.assertEqual(flow.action(cut), "减少多仓")
        tiny = trade(0.0901)
        self.assertEqual(tiny["constraint"], "最小调仓幅度")
        self.assertEqual(tiny["delta"], 0)
        trade(-0.2)
        cover = trade(-0.1)
        self.assertEqual(cover["longDelta"], 0)
        self.assertEqual(flow.action(cover), "回补空仓")
        flip = trade(0.02)
        self.assertEqual(flow.action(flip), "空转多")
        self.assertAlmostEqual(flip["longDelta"], 0.02)
        self.assertGreater(flip["delta"], 0.11)
        self.assertEqual(trade(1)["constraint"], "仓位上限")

    def test_no_risk_confirmation_from_residual_or_cover(self):
        x = technical.latest(_market([99.5, 99, 98.5, 98, 97.5], 100))
        votes = _votes("抄底", "sell")
        for v in votes[:6]:
            v.update(weight=0.09, longDelta=-0.09)
        votes[0].update(weight=0, action="buy", longDelta=0)
        self.assertEqual(model.judge(votes, x, START, legacy=True)["direction"], "short")
        self.assertEqual(model.judge(votes, x, START)["direction"], "wait")
        for v in votes[:2]:
            v.update(action="buy", weight=0.09, longDelta=0.002)
        self.assertEqual(model.judge(votes, x, START)["direction"], "short")


class ContraryWatch(unittest.TestCase):
    def setUp(self):
        self.votes = []
        for i in range(8):
            dx = [0.002, 0.01, -0.09, 0, 0, 0, 0, 0][i]
            self.votes.append(
                dict(
                    id=str(i),
                    engine="deepseek",
                    ts=START,
                    bias="抄底" if i < 4 else "中性",
                    weight=0.1 + dx,
                    delta=dx,
                    longDelta=dx,
                    before=0.1,
                    headroom=0.02,
                    target=0.1 + dx,
                )
            )

    def test_boundary_and_market_gate(self):
        r = flow.measure(self.votes, -0.01, START)
        self.assertTrue(r["watch"])
        self.assertEqual((r["increased"], r["flat"], r["reduced"]), (2, 1, 1))
        self.assertFalse(flow.measure(self.votes, 0, START)["watch"])
        self.assertFalse(flow.measure(self.votes, -0.01, START, stale=True)["watch"])
        self.assertFalse(flow.measure(self.votes[:7], -0.01, START)["watch"])
        self.votes[3].update(delta=0.01, longDelta=0.01)
        self.assertFalse(flow.measure(self.votes, -0.01, START)["watch"])

    def test_short_and_low_room_excluded(self):
        self.votes[0].update(before=-0.05)
        self.votes[1].update(headroom=0.019)
        r = flow.measure(self.votes, -0.01, START)
        self.assertEqual((r["eligible"], r["blocked"]), (2, 2))
        self.assertFalse(r["watch"])

    def test_latest_only_asof_only_and_model_only(self):
        v = self.votes[0]
        extra = [
            dict(v, ts=START - 1, bias="中性"),
            dict(v, ts=START + 1, bias="中性"),
            dict(v, id="old", ts=START - 6),
            dict(v, id="proxy", engine="rules"),
        ]
        r = flow.measure(self.votes + extra, -0.01, START, window=5)
        self.assertEqual((r["sample"], r["dip"], r["excluded"]), (8, 4, 4))
        self.assertTrue(r["watch"])

    def test_fresh_model_vote_survives_quota_fallback_but_not_reset(self):
        person = model.people()[0]
        a = model.new_account(person, START)
        auth = dict(sample(), target=0.1, behavior="intent")
        model.execute(person, a, {"BTC": 10}, "BTC", auth, START, "deepseek")
        model.execute(person, a, {"BTC": 10}, "BTC", dict(auth, target=0), START + 5, "rules")

        def count(now, mode="intent"):
            return runtime.live_flow([person], {person["id"]: a}, "BTC", mode, now, -0.01, False)[
                "sample"
            ]

        self.assertEqual(count(START + 5), 1)
        self.assertEqual(count(START + 5, "order"), 0)
        self.assertEqual(count(START + model.DAY + 1), 0)
        a["cash"] = 0
        model.reset_if_due(person, a, {"BTC": 10}, START + 10)
        self.assertEqual(count(START + 11), 0)


class BehaviorStudy(unittest.TestCase):
    def test_archived_arms_and_cohort(self):
        with TemporaryDirectory() as tmp:
            study = runtime.experiment_at(tmp)
        self.assertEqual(
            [study["total"][k]["trades"] for k in ("original", "repeat", "variant", "ticket")],
            [11, 8, 8, 6],
        )
        self.assertEqual(study["total"]["ab"]["started"], study["total"]["ab"]["stopped"])
        mini = next(c for c in study["cases"] if c["symbol"] == "0100.HK")
        arms = [mini[k]["flow"] for k in ("original", "repeat", "variant", "ticket")]
        self.assertEqual([g["watch"] for g in arms], [True, True, True, False])
        self.assertEqual([g["cohort"]["increased"] for g in arms], [1, 0, 1, 2])
        self.assertAlmostEqual(arms[-1]["cohort"]["meanLongDelta"], 0.0171)
        inputs = next(
            r["observed"] for r in study["rows"] if r["symbol"] == "0100.HK" and r["id"] == "p02"
        )
        self.assertAlmostEqual(inputs["price"], 87.4, places=4)
        self.assertAlmostEqual(inputs["prevClose"], 101.4, places=4)
        self.assertLess(inputs["boll_low"], inputs["price"])
        self.assertEqual(study["controls"]["paper"]["correct"], 5)
        self.assertEqual(study["controls"]["points"]["correct"], 5)
        for row in study["rows"]:
            for arm in ("repeat", "variant", "ticket"):
                self.assertEqual(row["original"]["before"], row[arm]["before"])

    def test_snapshots_must_match_to_merge(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "experiment"
            base.mkdir()
            report = probe.read(model.ROOT / "docs/experiment.json")
            (base / "report.json").write_text(json.dumps(report))
            tickets = probe.read(model.ROOT / "docs/tickets.json")
            tickets["rows"][0]["ts"] += 1
            (base / "tickets.json").write_text(json.dumps(tickets))
            self.assertNotIn("ticket", runtime.experiment_at(tmp)["total"])

    def test_model_refusal_and_quota_hold_are_not_discretionary_choices(self):
        with TemporaryDirectory() as tmp:
            app = runtime.Runtime(tmp, 0, "intent", "0100.HK")
            try:
                app.limit = 1
                now = int(time.time())
                bars = series()
                for i, b in enumerate(reversed(bars)):
                    b["ts"] = now - i * model.DAY
                app.tape = {s: runtime.observed(bars) for s in model.ASSETS}
                with patch.object(harness, "ask", side_effect=harness.ExplicitRefusal("测试")):
                    app.simulate(now)
                    app.simulate(now + 1000)
                refused = [
                    v
                    for a in app.accounts.values()
                    for v in a["history"]
                    if v.get("modelStatus") == "refusal"
                ]
                self.assertEqual(len(refused), 1)
                self.assertEqual(refused[0]["engine"], "rules")
                self.assertTrue(
                    any(a["history"][0].get("modelStatus") == "quota" for a in app.accounts.values())
                )
                self.assertTrue(all(not a["signal"]["flow"]["sample"] for a in app.snapshot["assets"]))
            finally:
                app.store.db.close()

    def test_live_focus_and_ticket(self):
        with TemporaryDirectory() as tmp:
            app = runtime.Runtime(tmp, 0, "order", "0100.HK")
            try:
                app.limit = 1
                now = int(time.time())
                bars = series()
                for i, b in enumerate(reversed(bars)):
                    b["ts"] = now - i * model.DAY
                app.tape = {s: runtime.observed(bars) for s in model.ASSETS}
                with patch.object(harness, "ask", return_value=sample()) as ask:
                    app.simulate(now)
                    self.assertEqual(ask.call_count, 1)
                    self.assertIn("paper-ticket", ask.call_args.args[0])
                event = app.accounts["p01"]["history"][0]
                self.assertEqual(
                    (event["symbol"], event["modelStatus"], event["size"]), ("0100.HK", "ok", 3)
                )
                self.assertEqual(app.snapshot["focus"], "0100.HK")
            finally:
                app.store.db.close()


if __name__ == "__main__":
    unittest.main()
