"""Offline checks for market data, plus an opt-in live feed check."""

import os
import unittest
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from leek import market


def utc(iso):
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp())


def yahoo(ticker, starts, last):
    data = {
        key: [price] * len(starts)
        for key, price in zip(("open", "high", "low", "close", "volume"), (10, 12, 9, 11, 500))
    }
    return {
        "chart": {
            "result": [
                {
                    "meta": {"symbol": ticker, "regularMarketTime": utc(last)},
                    "timestamp": [utc(start) for start in starts],
                    "indicators": {"quote": [data], "adjclose": [{"adjclose": [8] * len(starts)}]},
                }
            ]
        }
    }


def kline(start):
    return [
        start * 1000,
        "0.0000036",
        "0.0000038",
        "0.0000035",
        "0.0000037",
        "50000000123",
        (start + 86400) * 1000 - 1,
    ]


class MarketTests(unittest.TestCase):
    def test_us_session_and_dst(self):
        data = yahoo("MU", ["2026-03-06T14:30", "2026-03-09T13:30"], "2026-03-09T20:00")
        with patch.object(market, "_read", return_value=(data, utc("2026-03-09T20:00"))):
            bars = market.fetch("MU")
        self.assertEqual([utc("2026-03-06T21:00"), utc("2026-03-09T20:00")], [b["ts"] for b in bars])
        self.assertTrue(all(b["complete"] for b in bars))
        self.assertEqual(11.0, bars[0]["close"])  # no dividend-adjusted close
        self.assertIsInstance(bars[0]["volume"], float)

    def test_hk_auction_delay_and_partial_timestamp(self):
        data = yahoo("0100.HK", ["2026-01-09T01:30"], "2026-01-09T08:08")
        with patch.object(market, "_read", return_value=(data, utc("2026-01-09T08:11"))):
            live = market.quote("0100.HK")
        self.assertFalse(live["complete"])
        self.assertEqual(utc("2026-01-09T08:08"), live["ts"])
        with patch.object(market, "_read", return_value=(data, utc("2026-01-09T09:00"))):
            final = market.quote("0100.HK")
        self.assertTrue(final["complete"])
        self.assertEqual(utc("2026-01-09T08:10"), final["ts"])

    def test_gold_skips_null_and_future(self):
        starts = ["2026-06-18T04:00", "2026-06-19T04:00", "2026-06-22T04:00"]
        data = yahoo("GC=F", starts, "2026-06-19T19:00")
        data["chart"]["result"][0]["indicators"]["quote"][0]["open"][1] = None
        with patch.object(market, "_read", return_value=(data, utc("2026-06-19T19:00"))) as read:
            bars = market.fetch("GOLD")
        self.assertIn("/GC%3DF?", read.call_args.args[0])
        self.assertEqual(["2026-06-18"], [b["date"] for b in bars])
        self.assertEqual(utc("2026-06-18T21:00"), bars[0]["ts"])

    def test_crypto_midnight_and_small_prices(self):
        today = utc("2026-12-12")
        data = [kline(today), kline(today - 86400), kline(today)]
        with patch.object(market, "_read", return_value=(data, today + 123)):
            yesterday, live = market.fetch("PEPE")
        self.assertTrue(yesterday["complete"])
        self.assertEqual(today, yesterday["ts"])
        self.assertEqual(0.0000037, yesterday["close"])
        self.assertFalse(live["complete"])
        self.assertEqual(today + 123, live["ts"])

    def test_fixed_date_range_is_inclusive(self):
        days = ["2026-05-04", "2026-05-05", "2026-05-06", "2026-05-07"]
        data = yahoo("KO", [d + "T13:30" for d in days], "2026-05-07T20:00")
        with patch.object(market, "_read", return_value=(data, utc("2026-05-08"))) as read:
            rows = market.fetch_history("KO", days[1], days[2])
        self.assertEqual(days[1:3], [b["date"] for b in rows])
        self.assertIn("period1=", read.call_args.args[0])
        self.assertIn("period2=", read.call_args.args[0])

    def test_crypto_pagination(self):
        first = utc("2022-01-01")
        data = [kline(first + i * 86400) for i in range(1001)]
        end = datetime.fromtimestamp(data[-1][0] / 1000, timezone.utc).date().isoformat()
        pages = [(data[:1000], utc("2025-01-01")), (data[1000:], utc("2025-01-01"))]
        with patch.object(market, "_read", side_effect=pages) as read:
            bars = market.fetch_history("BTC", "2022-01-01", end)
        self.assertEqual(len(bars), 1001)
        self.assertEqual(bars[-1]["date"], end)
        self.assertIn(f"startTime={data[-1][0]}", read.call_args.args[0])

    def test_before_listing_is_empty(self):
        error = HTTPError(
            "https://example.org",
            400,
            "Bad Request",
            {},
            BytesIO(b"Data doesn't exist for startDate = 123"),
        )
        with patch.object(market, "_read", side_effect=error):
            self.assertEqual([], market.fetch_history("0100.HK", "2024-02-01", "2024-03-01"))

    def test_mirror_and_bad_payload(self):
        start = utc("2025-05-01")
        fallback = ([kline(start)], start + 35)
        with patch.object(market, "_read", side_effect=[TimeoutError(), fallback]) as read:
            self.assertFalse(market.quote("BTC")["complete"])
        self.assertIn("data-api.binance.vision", read.call_args.args[0])
        for pos, value in [(1, "-1"), (2, "0.0"), (4, "NaN"), (5, "-1"), (6, 2)]:
            invalid = kline(start)
            invalid[pos] = value
            with patch.object(market, "_read", return_value=([invalid], start + 500)):
                with self.assertRaises(market.MarketError):
                    market.fetch("BTC")

    def test_invalid_params_never_make_network_requests(self):
        with patch.object(market, "_read") as read:
            with self.assertRaises(ValueError):
                market.fetch("UNKNOWN")
            with self.assertRaises(ValueError):
                market.fetch_history("AAPL", "2026-05-02", "2026-05-01")
            read.assert_not_called()

    @unittest.skipUnless(os.getenv("LEEK_LIVE_MARKET") == "1", "network check is opt-in")
    def test_live_sources(self):
        for symbol in ("GOLD", "BTC", "3690.HK", "0100.HK", "PEPE", "MU", "QQQ", "AAPL", "KO", "SOXX"):
            with self.subTest(symbol=symbol):
                bars = market.fetch_history(symbol, "2025-01-01", "2026-12-11")
                self.assertGreater(len(bars), 100)
                dates = [b["date"] for b in bars]
                self.assertEqual(dates, sorted(set(dates)))
                self.assertTrue(all(b["complete"] for b in bars))
                quote = market.quote(symbol)
                self.assertGreaterEqual(quote["ts"], bars[-1]["ts"])


if __name__ == "__main__":
    unittest.main()
