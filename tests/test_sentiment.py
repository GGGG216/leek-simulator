"""Offline fixtures for the public discussion classifier and time-window contract."""

import copy
import json
import unittest

from leek import sentiment
from leek.sentiment import DAY, WINDOW, classify, measure

NOW = 1_800_000_000


def message(i, text="尚无观点", *, source="A", ts=NOW, **kwargs):
    return dict(
        dict(
            symbol="BTC",
            source=source,
            author=f"user{i}",
            ts=ts,
            text=text,
            kind="post",
            timeBasis="published",
            url=f"https://example.org/{source}/{ts}/{i}",
            parentUrl="",
        ),
        **kwargs,
    )


def metric(report, key):
    return next(item for item in report["metrics"] if item["key"] == key)


def period(index, *, source="A", size=8, bulls=4):
    return [
        message(
            i, "看涨" if i < bulls else "看跌", ts=NOW - index * WINDOW - (i % 3) * DAY, source=source
        )
        for i in range(size)
    ]


class LanguageTests(unittest.TestCase):
    def test_short_messages_and_local_usage(self):
        cases = {
            "已經買入，計劃再加倉": ["plan", "bought"],
            "冇信心，唔敢接飛刀": ["fear", "wait"],
            "先觀望，等回調再買": ["wait", "pullback", "plan"],
            "拿不住了，兑现了一部分": ["fear", "exit"],
            "I'm losing hope. Staying in cash.": ["fear", "wait"],
            "More downside, I'm planning on adding.": ["bearish", "plan"],
            "Added more shares today": ["bought"],
            "Looking to purchase around $20.5": ["plan"],
            "It's over-priced, not buying here.": ["wait", "pullback"],
            "I no longer watch the news": [],
            "Nobody cares about it anymore": [],
            "I don't care about it anymore": ["abandon"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify(text), expected)

    def test_avoid_imputing_trades_or_direction(self):
        for text in (
            "Cant wait till Thursday!",
            "I don't think I'll buy the dip",
            "我唔敢睇好",
            "I bought calls and sold puts",
            "已经买入看跌期权",
            "I added this to my watchlist",
            "I entered a competition",
            "I picked up my phone",
            "I bought at $9.21?",
            "”Buy the dip!” he said",
            "$ABC $XYZ I'm bullish",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify(text), [])
        self.assertEqual(classify("$ABC $ABC I'm bullish"), ["bullish"])
        self.assertEqual(classify("I sold calls. I bought shares."), ["bought"])

    def test_labels(self):
        cases = {
            "短线看跌，但长线仍然看多": {"bullish", "bearish"},
            "已经大涨，怕踏空了，我想追高": {"chase"},
            "我想抄底": {"plan", "dip"},
            "RSI超卖了，准备分批买入": {"technicalDip", "dip", "plan"},
            "跌到支撑位我已买入": {"technicalDip", "dip", "bought"},
            "RSI超卖了": set(),
            "刚追高买了点": {"chase", "bought"},
            "今天大涨仍然没有信心，不敢下单": {"fear", "wait"},
            "嫌贵，还是等回调再买": {"wait", "pullback", "plan"},
            "已清仓，但仍在关注": {"exit"},
            "把它从自选里删了": {"abandon"},
            "还在关注，只看不买": {"wait"},
            "I’m bullish, but I’m waiting for a pullback.": {"bullish", "wait", "pullback"},
            "FOMO. I bought the dip at support": {"chase", "dip", "technicalDip", "bought"},
            "I have no confidence. I'm too scared to buy": {"fear", "wait"},
            "Bearish. I sold everything, removed this from my watchlist.": {
                "bearish",
                "exit",
                "abandon",
            },
            "公司发布了新产品": set(),
            "没几个人发言了": set(),
        }
        for text, tags in cases.items():
            with self.subTest(text=text):
                self.assertEqual(set(classify(text)), tags)

    def test_context_and_negation(self):
        for text in [
            "不看多也不看空，不打算追高",
            "别恐慌，不建议抄底",
            "我没买入，也没卖出",
            "我不准备买了，没清仓",
            "别再盲目抄底",
            "他说“我已经买入”，真的假的？",
            "我不再看空",
            "不是恐慌",
            "Not bullish, not bearish. Never chase the rally.",
            "I'm not going to buy this dip.",
            "I haven't bought anything.",
            "Don't panic. Not waiting for a pullback.",
            "https://example.org/bullish @bearish",
            "主力已买入",
            "They bought the top",
            "If I bought last week",
            "Do you think we should buy the dip?",
        ]:
            with self.subTest(text=text):
                self.assertEqual(classify(text), [])
        self.assertEqual(classify("不是害怕，只是太贵"), ["wait", "pullback"])
        self.assertEqual(classify("不看涨，但看空"), ["bearish"])
        self.assertEqual(classify("不敢抄底"), ["fear", "wait"])

    def test_intention_is_not_fill(self):
        cases = {
            "我准备加仓了": ["plan"],
            "我计划买入，但挂单没成交": ["plan", "unfilled"],
            "我想买，没买到": ["plan", "unfilled"],
            "已经买入了": ["bought"],
            "我昨天已经买了，今天想再买点": ["plan", "bought"],
            "Want to buy. My order was not filled.": ["plan", "unfilled"],
            "$BTC.X I just bought 0.05 BTC": ["bought"],
            "I want to buy the dip": ["dip", "plan"],
            "I didn't buy the dip": ["unfilled"],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(classify(text), expected)

    def test_ads_do_not_get_tags(self):
        for text in (
            "加V领牛股，我已买入",
            "看涨，扫码进群",
            "Bullish. Join my VIP group",
            "DM me for free signals",
            "Copy my trades, I bought the dip",
            "带你翻倍，今天已买入",
        ):
            self.assertEqual(classify(text), [])


class MeasurementTests(unittest.TestCase):
    def test_boundaries_as_of_and_parent_context(self):
        good = [
            message(1, "看多", ts=NOW - WINDOW + 1),
            message(
                2,
                "补充材料",
                kind="reply",
                parentTitle="看空，已清仓",
                parentUrl="https://example.org/1",
            ),
        ]
        bad = [
            message(3, "看跌", ts=NOW + 1),
            message(4, "看跌", ts=NOW - WINDOW),
            message(5, "看跌", observedAt=NOW + 1, url=good[0]["url"]),
            message(6, "看跌", symbol="GOLD"),
            message(7, "看跌", parentTs=NOW + 1),
            message(8, "看跌", timeBasis="observed", observedAt=NOW + 1),
            message(9, "看跌", timeBasis="observed", observedAt=NOW - WINDOW),
            message(10, "看跌", ts=None),
            message(11, "看跌", timeBasis="unknown"),
            message(12, "看跌", ts=NOW - 1, parentTs=NOW),
        ]
        report = measure(good + bad, "BTC", NOW)
        self.assertEqual(report, measure(good, "BTC", NOW))
        self.assertEqual(report["start"], NOW - WINDOW)
        self.assertEqual((report["raw"], report["posts"], report["replies"]), (2, 1, 1))
        self.assertEqual(metric(report, "bearish")["count"], 0)
        self.assertEqual(report["examples"][0]["parentTitle"], "看空，已清仓")
        self.assertEqual(report["examples"][0]["tags"], [])

    def test_filtering_and_account_denominator(self):
        rows = [
            message(1, "我长期仍然看好这个项目！"),
            message(2, " 我长期仍然，看好这个项目。https://example.org", source="B"),
            message(3, "看多", author="@USER1", likes=10000),
            message(4, "看涨", author="user1", kind="reply", replies=1000),
            message(5, "看跌", author="user1", source="B"),
            message(6, "只有一份财报"),
            message(7, "看涨", author=""),
            message(8, "看涨", author="[deleted]"),
            message(9, "看涨", author="匿名用户"),
            message(10, "加群带单看多"),
            message(11, "看涨", url=message(3)["url"]),
            message(12, "看多!!!", author="User1"),
        ]
        before = copy.deepcopy(rows)
        r = measure(iter(rows), "BTC", NOW)
        self.assertEqual(rows, before)
        self.assertEqual(r, measure(reversed(rows), "BTC", NOW))
        self.assertEqual(
            (r["raw"], r["sample"], r["duplicates"], r["anonymous"], r["spam"]), (12, 5, 3, 3, 1)
        )
        self.assertEqual((r["authors"], r["classified"], r["unknown"]), (3, 2, 1))
        self.assertEqual(metric(r, "bullish")["count"], 1)
        self.assertEqual(metric(r, "bullish")["pct"], 33.3)
        self.assertEqual(
            r["sources"][0], dict(source="A", sample=4, authors=2, posts=3, replies=1, classified=1)
        )
        self.assertEqual(
            r["sources"][1], dict(source="B", sample=1, authors=1, posts=1, replies=0, classified=1)
        )

    def test_coverage_and_no_missing_as_zero(self):
        for rows in ([], [message(1, "加群带单")], [message(1, ts=NOW - WINDOW)]):
            r = measure(rows, "BTC", NOW)
            self.assertEqual(r["status"], "缺测")
            self.assertEqual(r["classified"], 0)
            self.assertTrue(all(m["pct"] is None and m["delta"] is None for m in r["metrics"]))
        self.assertEqual(measure(period(0, size=7), "BTC", NOW)["status"], "样本不足")
        self.assertEqual(measure([message(i) for i in range(10)], "BTC", NOW)["status"], "样本不足")
        self.assertEqual(measure(period(0), "BTC", NOW)["status"], "单一来源")
        self.assertEqual(measure(period(0) + period(0, source="B"), "BTC", NOW)["status"], "多源样本")

    def test_published_reference_matches_source_weights_and_excludes_observed(self):
        # Now A:B = 3:1. Earlier the proportions were reversed. Hold the source mix fixed.
        rows = period(0, size=6, bulls=6) + period(0, source="B", size=2, bulls=2)
        for i in range(1, 8):
            rows.extend(period(i, size=2, bulls=2))
            rows.extend(period(i, source="B", size=6, bulls=0))
            rows.extend(period(i, source="C", size=20, bulls=0))
        rows.extend(period(8))  # starts exactly on the excluded boundary
        rows.append(
            message(
                42,
                "看跌",
                source="D",
                timeBasis="observed",
                observedAt=NOW - 100,
                linkBasis="thread",
                kind="reply",
                parentUrl="https://example.org/thread",
                commentId="42",
            )
        )
        report = measure(rows, "BTC", NOW)
        self.assertEqual(report["baselineDays"], 21)
        self.assertIn("1 条仅知首见", report["quality"])
        m = metric(report, "bullish")
        self.assertEqual((m["pct"], m["publishedPct"], m["baseline"], m["delta"]), (88.9, 100, 75, 25))
        item = next(row for row in report["examples"] if row["source"] == "D")
        self.assertEqual((item["ts"], item["linkBasis"], item["commentId"]), (NOW - 100, "thread", "42"))

    def test_incomplete_reference_remains_unknown(self):
        past = period(1) + period(2) + period(3)
        for rows in (
            period(0) + period(1) + period(2),
            period(0) + [dict(r, timeBasis="observed") for r in past],
            [dict(r, timeBasis="observed") for r in period(0)] + past,
            period(0) + [dict(r, observedAt=NOW + 1) for r in past],
            period(0) + period(0, source="B") + past,
            period(0, size=7) + past,
        ):
            self.assertTrue(
                all(
                    m["baseline"] is None and m["delta"] is None
                    for m in measure(rows, "BTC", NOW)["metrics"]
                )
            )
        self.assertEqual(measure(period(0) + past, "BTC", NOW)["baselineDays"], 9)
        self.assertEqual(metric(measure(period(0) + past, "BTC", NOW), "bullish")["delta"], 0.0)

    def test_example_limits_strata_and_summary(self):
        rows = [message(i, "看多") for i in range(100)]
        rows.append(
            message(1000, "稀有文本：我已买入", author="特别账号", source="稀有来源", ts=NOW - 300)
        )
        rows.append(message(1001, "我害怕，不敢下单", kind="reply", ts=NOW - 500))
        r = measure(rows, "BTC", NOW, limit=5)
        self.assertEqual(len(r["examples"]), 5)
        self.assertEqual({m["source"] for m in r["examples"]}, {"A", "稀有来源"})
        self.assertTrue(any("fear" in row["tags"] for row in r["examples"]))
        self.assertEqual(len(measure(rows, "BTC", NOW, limit=200)["examples"]), 80)
        self.assertFalse(measure(rows, "BTC", NOW, limit=0)["examples"])
        self.assertEqual(measure(rows, "BTC", NOW, limit=0)["metrics"], r["metrics"])
        self.assertEqual([m["key"] for m in r["metrics"]], list(sentiment.LABELS))
        for fragment in ("稀有文本", "特别账号", "稀有来源", "example.org", "我害怕"):
            self.assertNotIn(fragment, r["summary"])
        json.dumps(r, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
