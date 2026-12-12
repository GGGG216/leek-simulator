import json
import math
import unittest
from datetime import date, timedelta

from leek.technical import latest, series


def bars(prices, wick=0.1):
    return [
        {
            "date": (date(2022, 1, 1) + timedelta(days=i)).isoformat(),
            "ts": 1640995200 + i * 86400,
            "open": c,
            "high": c + wick,
            "low": c - wick,
            "close": c,
            "volume": 10.0,
        }
        for i, c in enumerate(prices)
    ]


class IndicatorTests(unittest.TestCase):
    def test_empty_and_warmup(self):
        self.assertEqual(series([]), [])
        self.assertEqual(latest([]), {})
        rows = series(bars(range(100, 161)))
        for first, keys in [
            (1, "ret1"),
            (3, "ret3"),
            (4, "ma5 range5"),
            (5, "ret5 up5"),
            (9, "ma10"),
            (10, "ret10"),
            (13, "atr atr_pct"),
            (14, "rsi"),
            (19, "ma20 boll_up boll_mid boll_low width draw20 pos20"),
            (20, "ret20 vol_ratio prev20_high prev20_low"),
            (59, "ma60"),
            (60, "ret60"),
        ]:
            for key in keys.split():
                with self.subTest(key=key):
                    self.assertIsNone(rows[first - 1][key])
                    self.assertIsNotNone(rows[first][key])
        self.assertEqual(rows[23]["trend"], "样本不足")
        self.assertEqual(rows[24]["trend"], "上升趋势")

    def test_rolling_features(self):
        data = bars(range(100, 161), wick=0.5)
        data[-1]["volume"] = 30.0
        r = latest(data)
        for n in (5, 10, 20, 60):
            self.assertEqual(r[f"ma{n}"], 160 - (n - 1) / 2)
        for n in (1, 3, 5, 10, 20, 60):
            self.assertAlmostEqual(r[f"ret{n}"], n / (160 - n))
        sigma = math.sqrt(33.25)  # Population variance of 20 consecutive integers.
        self.assertEqual(r["boll_mid"], 150.5)
        self.assertAlmostEqual(r["boll_up"], 150.5 + 2 * sigma)
        self.assertAlmostEqual(r["boll_low"], 150.5 - 2 * sigma)
        self.assertAlmostEqual(r["width"], 4 * sigma / 150.5)
        self.assertAlmostEqual(r["draw20"], 160 / 160.5 - 1)
        self.assertAlmostEqual(r["pos20"], 19.5 / 20)
        self.assertAlmostEqual(r["range5"], 160.5 / 155.5 - 1)
        self.assertEqual(r["up5"], 5)
        self.assertEqual(r["vol_ratio"], 3)
        self.assertEqual(r["rsi"], 100)

    def test_macd_seed_and_histogram(self):
        start, following = series(bars([100.0, 110.0]))
        for key in ("dif", "dea", "macd"):
            self.assertEqual(start[key], 0.0)
        dif = 20 / 13 - 20 / 27
        self.assertAlmostEqual(following["dif"], dif)
        self.assertAlmostEqual(following["dea"], 0.2 * dif)
        self.assertAlmostEqual(following["macd"], 1.6 * dif)

    def test_wilder_rsi_and_true_range_with_gap(self):
        data = bars(
            [
                44.34,
                44.09,
                44.15,
                43.61,
                44.33,
                44.83,
                45.10,
                45.42,
                45.84,
                46.08,
                45.89,
                46.03,
                45.61,
                46.28,
                46.28,
                46.00,
            ]
        )
        rows = series(data)
        self.assertAlmostEqual(rows[14]["rsi"], 70.464135, places=6)
        self.assertAlmostEqual(rows[15]["rsi"], 66.249619, places=6)
        rows = series(bars([100] * 14 + [120], wick=1))
        self.assertEqual(rows[13]["atr"], 2)
        self.assertAlmostEqual(rows[14]["atr"], (13 * 2 + 21) / 14)
        self.assertAlmostEqual(rows[14]["atr_pct"], rows[14]["atr"] / 120)

    def test_flat_market_no_volume_and_small_prices(self):
        data = bars([1.997] * 61, wick=0)
        for bar in data:
            bar["volume"] = 0
        r = latest(data)
        self.assertEqual((r["rsi"], r["atr"], r["width"], r["up5"]), (50, 0, 0, 0))
        self.assertIsNone(r["vol_ratio"])
        self.assertIsNone(r["pos20"])
        self.assertEqual(r["candle"], "一字线")
        scaled = latest(bars([v * 1e-8 for v in range(100, 161)], wick=0.5e-8))
        self.assertAlmostEqual(scaled["ma20"] * 1e8, 150.5)
        self.assertAlmostEqual(scaled["pos20"], 19.5 / 20)
        self.assertGreater(scaled["macd"], 0)
        uptrend = bars([33 * (1 + 0.01 * i) for i in range(45)], wick=0)
        self.assertEqual(latest(uptrend)["rsi"], 100.0)

    def test_prefix_invariance(self):
        data = bars([100 + 9 * math.sin(i / 3) + i / 10 for i in range(140)])
        original = [dict(bar) for bar in data]
        rows = series(data)
        self.assertEqual(len(rows), len(data))
        for end in range(1, len(data) + 1):
            self.assertEqual(series(data[:end]), rows[:end])
        self.assertEqual(data, original)
        json.dumps(rows, allow_nan=False)


class ChartTests(unittest.TestCase):
    def test_pivot_delay_and_plateau(self):
        rows = series(bars([100, 101, 103, 103, 101, 100]))
        self.assertTrue(all(row["pivot_high"] is None for row in rows[:5]))
        self.assertEqual(rows[5]["pivot_high"], 103.1)
        self.assertEqual(rows[5]["resistance"], 103.1)

    def test_confirmed_turns_define_structure(self):
        rising = [100, 105, 110, 104, 98, 108, 120, 111, 105, 110, 112]
        self.assertEqual(latest(bars(rising))["structure"], "高低点抬升")
        self.assertEqual(latest(bars([220 - p for p in rising]))["structure"], "高低点下移")
        converging = [100, 105, 110, 104, 98, 103, 106, 103, 100, 102, 104]
        self.assertEqual(latest(bars(converging))["structure"], "高低点收敛")

    def test_double_bottom_top_and_role_reversal(self):
        prices = [100, 95, 90, 95, 100, 95, 90, 95, 99, 101]
        rows = series(bars(prices))
        self.assertEqual(rows[-3]["structure"], "拐点不足")
        self.assertEqual(rows[-2]["structure"], "双底雏形")
        self.assertEqual(rows[-2]["resistance"], 100.1)
        self.assertEqual(rows[-1]["structure"], "双底突破颈线")
        self.assertEqual(rows[-1]["support"], 100.1)
        self.assertIsNone(rows[-1]["resistance"])
        rows = series(bars([200 - p for p in prices]))
        self.assertEqual(rows[-2]["structure"], "双顶雏形")
        self.assertEqual(rows[-1]["structure"], "双顶跌破颈线")
        self.assertEqual(rows[-1]["resistance"], 99.9)
        self.assertIsNone(rows[-1]["support"])

    def test_prior_range_breakout_and_intraday_rejection(self):
        data = bars(range(150, 120, -1))
        r = latest(data)
        self.assertEqual(r["trend"], "下降趋势")
        self.assertEqual(r["breakout"], "跌破前20日低点")
        self.assertEqual(r["resistance"], 121.9)
        self.assertIsNone(r["support"])
        self.assertEqual(r["rsi"], 0)
        self.assertEqual(r["up5"], 0)
        data[-1].update(open=122, high=123, close=122.5)
        self.assertEqual(latest(data)["breakout"], "探低回升")

    def test_candles(self):
        data = bars([100, 104])
        data[0].update(open=103, high=104)
        data[1].update(open=99, low=98)
        self.assertEqual(latest(data)["candle"], "阳包阴")
        data[1].update(open=103, low=98)
        self.assertEqual(latest(data)["candle"], "长下影线")
        data[1].update(open=104)
        self.assertEqual(latest(data)["candle"], "十字星")


if __name__ == "__main__":
    unittest.main()
