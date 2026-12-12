"""Synthetic account and crowd tests, with no network or external state."""

import unittest
from copy import deepcopy

from leek import model, technical

START = 1_700_000_000


class PaperAccountTests(unittest.TestCase):
    def setUp(self):
        self.p = dict(
            id="p02",
            capital=10_000,
            risk=0.6,
            minutes=30,
            archetype="technical",
            style="技术派",
            plan=True,
            horizon=10,
        )
        self.a = model.new_account(self.p, START)
        self.prices = {"AAPL": 100.0, "BTC": 50_000.0, "KO": 50.0}

    def trade(self, target, symbol="AAPL", seconds=0, schedule=False):
        d = dict(target=target, mood="平静", bias="中性", text="模拟决策", plan="")
        return model.execute(self.p, self.a, self.prices, symbol, d, START + seconds, schedule=schedule)

    def test_long_pays_both_fees_and_marks_to_market(self):
        event = self.trade(0.4)
        self.assertEqual(event["action"], "buy")
        self.assertEqual(event["turnover"], 4000)
        self.assertEqual(self.a["cash"], 5996)
        self.assertEqual(model.nav(self.a, self.prices), 9996)
        self.prices["AAPL"] = 110
        self.assertEqual(model.nav(self.a, self.prices), 10396)
        self.assertEqual(self.trade(0, seconds=1)["action"], "sell")
        self.assertAlmostEqual(self.a["cash"], 10_400 - 4 - 4.4)
        self.assertEqual(self.a["lots"], {})

    def test_short_sale_proceeds_are_offset_by_liability(self):
        event = self.trade(-0.4)
        self.assertEqual(event["action"], "sell")
        self.assertLess(event["weight"], 0)
        self.assertEqual(self.a["cash"], 13996)
        self.assertEqual(model.nav(self.a, self.prices), 9996)
        self.prices["AAPL"] = 90
        snapshot = model.present(self.p, self.a, self.prices)
        self.assertEqual(snapshot["nav"], 10396)
        self.assertAlmostEqual(snapshot["positions"][0]["pnl"], 0.1)
        self.assertEqual(self.trade(0, seconds=1)["action"], "buy")
        self.assertAlmostEqual(self.a["cash"], 10_400 - 4 - 3.6)
        self.assertEqual(self.a["lots"], {})

    def test_average_cost_then_reverse_direction(self):
        self.trade(0.2)
        self.prices["AAPL"] = 120
        self.trade(0.4, seconds=1)
        lot = self.a["lots"]["AAPL"]
        basis = (20 * 100 + (lot["qty"] - 20) * 120) / lot["qty"]
        self.assertAlmostEqual(lot["entry"], basis)
        self.assertEqual(lot["opened"], START)
        self.trade(0.1, seconds=2)
        self.assertAlmostEqual(self.a["lots"]["AAPL"]["entry"], basis)
        self.trade(-0.2, seconds=3)
        lot = self.a["lots"]["AAPL"]
        self.assertLess(lot["qty"], 0)
        self.assertEqual((lot["entry"], lot["opened"]), (120, START + 3))

    def test_portfolio_gross_cap_after_fees(self):
        fees = 0
        for i, (symbol, target) in enumerate(
            [
                ("AAPL", 0.33),
                ("BTC", -0.8),
                ("KO", 0.99),
                ("AAPL", -1.0),
                ("BTC", 1.0),
            ]
        ):
            event = self.trade(target, symbol, seconds=i)
            fees += event["turnover"] * model.FEE
            equity = model.nav(self.a, self.prices)
            gross = sum(abs(lot["qty"] * self.prices[s]) for s, lot in self.a["lots"].items())
            self.assertAlmostEqual(equity, self.p["capital"] - fees)
            self.assertLessEqual(gross, equity * self.p["risk"] + 1e-8)
            if i == 1:
                self.assertLess(self.a["lots"]["BTC"]["qty"], 0)
                self.assertGreater(gross / equity, 0.59)

    def test_reset_at_90_days_preserves_audit_trail(self):
        event = self.trade(0.3, schedule=True)
        due = START + 90 * model.DAY
        model.reset_if_due(self.p, self.a, self.prices, due - 1)
        self.assertEqual(self.a["cycles"], 0)
        self.assertEqual(self.a["visits"], 1)
        model.reset_if_due(self.p, self.a, self.prices, due)
        self.assertEqual(self.a["cycles"], 1)
        self.assertEqual(self.a["history"], [event])
        self.assertEqual(self.a["last_reset"]["before"], 9997)
        self.assertEqual(self.a["last_reset"]["reason"], "季度刷新")
        self.assertEqual((self.a["cash"], self.a["visits"]), (10_000, 0))
        self.assertEqual((self.a["started"], self.a["next"]), (due, due))
        self.assertEqual((self.a["lots"], self.a["last"]), ({}, {}))
        model.reset_if_due(self.p, self.a, self.prices, due)
        self.assertEqual(self.a["cycles"], 1)

    def test_risk_reset_uses_equity_including_short_loss(self):
        self.trade(-0.5)
        self.prices["AAPL"] = 279
        model.reset_if_due(self.p, self.a, self.prices, START + 1)
        self.assertEqual(self.a["cycles"], 0)
        self.prices["AAPL"] = 280
        event = self.trade(0, seconds=2)
        self.assertEqual(self.a["last_reset"]["reason"], "风险重置")
        self.assertEqual(self.a["last_reset"]["before"], 995)
        self.assertEqual(event["cycle"], 1)
        self.assertEqual(self.a["cash"], 10_000)
        self.assertEqual(self.a["lots"], {})

    def test_invalid_orders_do_not_poison_account(self):
        original = deepcopy(self.a)
        for target, price in [
            (float("nan"), 100),
            (float("inf"), 100),
            (0.4, float("nan")),
            (0.4, float("inf")),
            (0.4, 0),
            (0.4, -1),
        ]:
            with self.subTest(target=target, price=price):
                self.a = deepcopy(original)
                self.prices["AAPL"] = price
                with self.assertRaises(ValueError):
                    self.trade(target)
                self.assertEqual(self.a, original)

    def test_fallback_zero_rsi_is_not_missing(self):
        x = technical.latest(_market([100] * 5, 100))
        x["rsi"] = 0.0
        decision = model.fallback(self.p, self.a, self.prices, "AAPL", x, START, [])
        self.assertEqual(decision["bias"], "抄底")
        self.assertGreater(decision["target"], 0)


def _market(prices, volume):
    bars = [
        dict(
            ts=START - (len(prices) + 59 - i) * model.DAY,
            open=p,
            low=p - 0.5,
            high=p + 0.5,
            close=p,
            volume=100,
        )
        for i, p in enumerate([100] * 60 + prices)
    ]
    bars[-1]["volume"] = volume
    return bars


def _votes(bias="追涨", action="buy", supporters=6):
    return [
        dict(
            id=f"p{i + 1:02d}",
            ts=START - 1,
            archetype=("panic", "herd")[i % 2],
            action=action if i < supporters else "hold",
            bias=bias if i < supporters else "中性",
            weight=0.3 if i < supporters and action == "buy" else 0.0,
            longDelta=0.3 if i < supporters and action == "buy" else 0.0,
        )
        for i in range(10)
    ]


class ConsensusTests(unittest.TestCase):
    def setUp(self):
        self.rally = _market([101, 102, 103, 104, 106], 250)
        self.x = technical.latest(self.rally)

    def test_archived_five_synthetic_regimes(self):
        cases = [
            ("极端高潮", "short", "追涨", "buy", [101, 102, 103, 104, 106], 250),
            ("阴跌", "short", "抄底", "buy", [99.5, 99, 98.5, 98, 97.5], 100),
            ("极端恐惧", "long", "恐慌", "sell", [100, 99, 98, 97, 89], 250),
            (
                "上涨后磨盘",
                "long",
                "踏空",
                "hold",
                list(range(101, 111)) + [110.1, 109.8, 110, 109.9, 110],
                110,
            ),
            ("无人问津", "long", "冷淡", "hold", [100] * 5, 20),
        ]
        for phase, direction, bias, action, prices, volume in cases:
            with self.subTest(phase=phase):
                x = technical.latest(_market(prices, volume))
                result = model.judge(_votes(bias, action), x, START, legacy=True)
                self.assertEqual((result["phase"], result["direction"]), (phase, direction))
                self.assertEqual(sum(result["counts"].values()), 10)
                self.assertEqual(len(result["phases"]), 5)
                match = next(p for p in result["phases"] if p["name"] == phase)
                self.assertTrue(match["qualified"])
                self.assertEqual((match["people"], match["styles"]), (6, 2))
                self.assertGreaterEqual(result["score"], 65)
                self.assertLessEqual(result["score"], 100)

    def test_price_and_independent_risk_takers_are_both_required(self):
        for votes in [
            [],
            _votes()[:7],
            _votes(supporters=2),
            _votes(action="hold"),
            [dict(v, archetype="herd") for v in _votes()],
            _votes("恐慌", "sell"),
        ]:
            self.assertEqual(model.judge(votes, self.x, START)["direction"], "wait")
        for x in [None, {}, technical.latest(self.rally[:20])]:
            self.assertEqual(model.judge(_votes(), x, START)["direction"], "wait")

    def test_distinct_people_latest_vote_and_future_cutoff(self):
        original = _votes()
        expected = model.judge(original, self.x, START)
        old = [dict(v, action="sell", bias="恐慌", ts=START - 2) for v in original]
        future = [dict(v, action="sell", bias="恐慌", ts=START + 1) for v in original]
        extra = [dict(v, id="future_" + v["id"]) for v in future]
        for mixed in (old + original + future + extra, future + original + old + extra):
            self.assertEqual(model.judge(mixed, self.x, START), expected)
        few = model.judge(original[:2] * 5, self.x, START)
        self.assertEqual(few["direction"], "wait")
        self.assertEqual(sum(few["counts"].values()), 2)
        self.assertEqual(model.judge(future, self.x, START)["direction"], "wait")

    def test_no_future_prices_or_labels_in_consensus(self):
        expected = model.judge(_votes(), self.x, START)
        for price in (1, 1000):
            tomorrow = dict(
                open=price,
                low=price - 0.5,
                high=price + 0.5,
                close=price,
                volume=5000,
                ts=START + model.DAY,
            )
            x = technical.series(self.rally + [tomorrow])[-2]
            self.assertEqual(x, self.x)
            x.update(future_return=price / 106 - 1, symbol="test", label="future")
            self.assertEqual(model.judge(_votes(), x, START), expected)


if __name__ == "__main__":
    unittest.main()
