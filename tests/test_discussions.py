"""Synthetic public responses. These tests make no network requests."""

import html
import json
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote

from leek import discussions as d
from leek.model import ASSETS


def message(pid, ts, body="$BTC.X test &amp; more", **kw):
    data = dict(
        id=pid,
        created_at=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
        body=body,
        user=dict(username="writer", id=5),
        likes=dict(total=99),
        symbols=[{"symbol": "BTC.X"}],
    )
    return dict(data, **kw)


def reply(pid, ts, target=10, uid=6, **kw):
    return message(
        pid,
        ts,
        "@writer some reply",
        user=dict(username="reader", id=uid),
        conversation=dict(parent_message_id=10, in_reply_to_message_id=target, parent=False),
        **kw,
    )


def card(**kw):
    post = dict(
        tweetId="12",
        authorId="22",
        symbols=["00100"],
        gmtCreate=9001,
        gmtModify=10001,
        plainDigest="$MINIMAX-W(00100)$ 等回调",
        commentCount=1,
        auditStatus="PASSED",
    )
    return dict(cardType="TWEET", cardId="TWEET.12", cardData=[dict(post, **kw)])


def tiger_pages():
    comment = dict(
        objectId=12,
        supId=0,
        prevId=0,
        authorId=23,
        text="我还没买",
        commentType="valid",
        gmtCreate=11001,
    )
    return {
        d._TIGER + "stock/00100": dict(
            symbol="00100",
            tab="community",
            data=dict(
                stockData=dict(market="HK", symbol="00100"),
                tweetData={
                    "list": [
                        card(),
                        card(subscribersOnly=True, plainDigest="hidden"),
                        card(symbols=["03690"]),
                        card(symbols=["00100", "03690"]),
                        card(commentAndTweetFlag=True),
                        card(auditStatus="REJECTED"),
                        card(repostId=1),
                        card(gmtModify=12001),
                    ]
                },
            ),
        ),
        d._TIGER + "post/12": dict(
            data=dict(id=12, author=dict(id=22), symbols=["00100"], gmtCreate=9001, gmtModify=10001),
            commentList=[
                comment,
                dict(comment, supId=10),
                dict(comment, objectId=11),
                dict(comment, authorId=22),
                dict(comment, gmtModify=12001),
                dict(comment, commentType="hidden"),
                dict(comment, gmtCreate=9000),
            ],
        ),
    }


class TestDiscussions(TestCase):
    def test_streams_for_all_symbols_and_no_invalid_query(self):
        self.assertEqual(set(d._CODES), set(ASSETS))
        self.assertEqual(d._CODES["BTC"], ("BTC.X",))
        self.assertIn("GLD", d._CODES["GOLD"])
        with patch.object(d, "_get") as get:
            for args in [("UNKNOWN", 0, 1), ("MU", 6, 2), ("BTC", True, 12), ("KO", -10, 20)]:
                with self.assertRaises(ValueError):
                    d.history(*args)
            get.assert_not_called()

    def test_only_matched_direct_replies_and_unpaired_posts(self):
        parent = message(10, 10, conversation=dict(parent_message_id=10, replies=8, parent=True))
        replies = [
            reply(11, 11),
            reply(11, 11),
            reply(13, 12, target=11),
            reply(14, 12, uid=5),
            reply(15, 13),
            reply(16, 9),
            reply(17, 12, symbols=[{"symbol": "AAPL"}]),
            dict(reply(18, 12), body="@writer [deleted]"),
            dict(reply(19, 12), body="@writer"),
        ]
        page = dict(
            symbol={"symbol": "BTC.X"},
            messages=[
                parent,
                parent,
                message(8, 8),
                message(9, 9),
                message(21, 13),
                message(1, 7),
                message(30, 11, body="$BTC.X $ETH.X"),
                message(31, 11, body="$BTC.X https://example.org"),
                message(32, 11, user=dict(username="bad/path", id=8)),
                message(33, 11, user=dict(username="StocktwitsNews", id=9)),
                message(34, 11, user=dict(username="press", id=99, official=True)),
                message(35, 11, symbols=[{"symbol": "MU"}]),
                message(
                    36, 11, body="$MU rally $BTC.X", symbols=[{"symbol": "MU"}, {"symbol": "BTC.X"}]
                ),
                message(37, 11, body="password=private"),
                reply(39, 11),
                None,
            ],
        )
        pages = {
            d._ST + "symbol/BTC.X.json": page,
            d._ST + "conversation/10.json": dict(parent=parent, messages=replies),
        }
        with patch.object(d, "_get", side_effect=pages.__getitem__):
            rows = d.history("BTC", 8, 12)
            self.assertEqual([r["ts"] for r in rows], [11, 10, 9, 8])
            self.assertEqual([r["kind"] for r in rows], ["reply", "post", "post", "post"])
            self.assertEqual(rows[0]["parentUrl"], rows[1]["url"])
            self.assertEqual(rows[0]["text"], "some reply")
            self.assertEqual(rows[1]["text"], "$BTC.X test & more")
            self.assertEqual(rows[1]["url"], "https://stocktwits.com/writer/message/10")
            self.assertNotIn("likes", rows[1])
            self.assertNotIn("replies", rows[1])
            self.assertEqual(rows[1]["author"], rows[2]["author"])
            self.assertNotEqual(rows[0]["author"], rows[1]["author"])
            self.assertNotEqual(rows[1]["author"], "writer")
            pages[d._ST + "conversation/10.json"]["parent"] = dict(parent, id=75)
            self.assertTrue(all(row["kind"] == "post" for row in d.history("BTC", 8, 12)))

    def test_seek_verifies_dates_and_clips_future_fraction(self):
        def get(url):
            if "max=" in url:
                rows = [message(99, 10.01), message(98, 10), message(97, 9)]
            else:
                rows = [message(200, 100), message(199, 99)]
            return {"symbol": {"symbol": "BTC.X"}, "messages": rows}

        with patch.object(d, "_get", side_effect=get):
            rows = d.history("BTC", 10, 10)
        self.assertEqual([r["ts"] for r in rows], [10])
        self.assertTrue(rows[0]["url"].endswith("/98"))
        with self.assertRaises(ValueError):
            d._stamp({"created_at": "2026-10-15T12:00:00"})

    def test_hk_requires_exact_market_card_and_public_post_version(self):
        pages = tiger_pages()
        with patch.object(d, "_get", side_effect=pages.__getitem__):
            rows = d.fetch("0100.HK", 12)
            self.assertEqual([r["ts"] for r in rows], [12, 11])
            self.assertEqual(rows[0]["source"], "老虎社区")
            self.assertEqual(rows[0]["parentUrl"], "https://www.laohu8.com/post/12")
            self.assertEqual(unquote(rows[0]["url"]), rows[0]["parentUrl"] + "#:~:text=我还没买")
            self.assertEqual(rows[0]["linkBasis"], "thread")
            self.assertEqual(rows[1]["text"], "$MINIMAX-W(00100)$ 等回调")
            self.assertEqual(len(d.history("0100.HK", 11, 11)), 1)
            pages[d._TIGER + "post/12"]["data"]["gmtModify"] = 12001
            self.assertEqual(len(d.fetch("0100.HK", 12)), 1)
            pages[d._TIGER + "stock/00100"]["data"]["stockData"]["market"] = "US"
            with self.assertRaises(RuntimeError):
                d.fetch("0100.HK", 12)

    def test_no_sample_distinct_from_unavailable_or_wrong_stream(self):
        with patch.object(d, "_get", return_value=dict(symbol=dict(symbol="MU"), messages=[])):
            self.assertEqual(d.fetch("MU", 30), [])
            with self.assertRaises(RuntimeError):
                d.fetch("KO", 30)
        with patch.object(d, "_get", side_effect=RuntimeError("private")):
            with self.assertRaises(RuntimeError) as error:
                d.fetch("BTC", 30)
            self.assertNotIn("private", str(error.exception))

    def test_public_responses_only(self):
        with patch.object(d, "build_opener") as opener:
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            url = d._TIGER + "stock/00100"
            for window, flag in enumerate(["need_auth", "need_login_tip", "subscribersOnly"]):
                obj = json.dumps({"data": {flag: True}})
                response.read.return_value = (
                    f'<textarea id="__APP_DATA__">{html.escape(obj)}</textarea>'.encode()
                )
                with self.assertRaises(RuntimeError):
                    d._request(url, window)
            response.read.return_value = b'{"response":{"status":429},"messages":[]}'
            with self.assertRaises(RuntimeError):
                d._request(d._ST + "symbol/BTC.X.json", 0)

    def test_stocktwits_pages_follow_oldest_id_and_deduplicate_boundary(self):
        first = message(100, 9)
        second = message(99, 8)
        pages = {
            d._ST + "symbol/BTC.X.json": dict(symbol={"symbol": "BTC.X"}, messages=[first]),
            d._ST + "symbol/BTC.X.json?max=100": dict(
                symbol={"symbol": "BTC.X"}, messages=[first, second]
            ),
        }
        with patch.object(d, "_get", side_effect=pages.__getitem__):
            self.assertEqual([r["ts"] for r in d.fetch_st("BTC", 10)], [9, 8])

    def test_sina_time_and_noise(self):
        expected = int(datetime(2026, 11, 26, 8, 0, 59, tzinfo=timezone.utc).timestamp())
        self.assertEqual(d._sina_stamp('<time class="time">11-26 16:00</time>', 2026), expected)
        self.assertEqual(d._sina_stamp('<time class="time">2026-11-26 16:00</time>', 2027), expected)
        for uid, text in [
            (1, ""),
            (3031084391, "消息"),
            (2, "【公告】"),
            (3, "编辑于 12:05"),
            (4, "其他市场(03690)"),
        ]:
            with self.assertRaises(ValueError):
                d._sina_text(f'<div class="content">{text}</div>', "00100", uid)

    def test_sina_dated_archive_requires_detail_and_matching_parent(self):
        start = int(datetime(2026, 11, 26, 0, 0, tzinfo=timezone.utc).timestamp())
        end = start + 8 * 3600
        cfg = dict(
            stockMarket="hk",
            stockCode="00100",
            stockType="hk",
            bid=123,
            tid=99,
            latestPostsRelateValue=end + 300,
        )

        def page(content):
            return "var PAGE_CONFIG = " + json.dumps(cfg) + ";\n" + content, 2026

        def reply(uid=11, minute="15:56", pid=99, extra=""):
            return f'<article class="reply-post j-post" data-bid="123" data-tid="{pid}" data-pid="1" data-uid="{uid}"><time class="time">11-26 {minute}</time><div class="content">{extra}还不敢买</div></article>'

        index = "bid:'123' var papercode = \"0100hk\""
        row = '<tr class=""><td><a href="/?s=thread&tid=99&bid=123">截断标题</a></td><td>11月26日 </td></tr>'
        block = '<section class="s-mainpost"><a href="/user_10.html">用户</a><time class="time">11-26 15:55</time><div class="content">先看看</div><footer>'
        replies = (
            reply()
            + reply(uid=10)
            + reply(pid=88)
            + reply(minute="16:00")
            + reply(extra='<span class="user open-user"></span>')
        )
        base = d._SINA_INDEX + "?s=bar&name=0100hk&type=0&page="
        pages = {
            d._SINA + "list_hk00100.html": page(""),
            base + "1": (index + row * 2, 2026),
            base + "2": (index, 2026),
            d._SINA + "view_123_99.html": page(block + replies),
        }
        with patch.object(d, "_get", side_effect=pages.__getitem__):
            rows = d._sina("0100.HK", start, end, True)
            self.assertEqual([i["text"] for i in rows], ["先看看", "还不敢买"])
            self.assertEqual(rows[1]["parentUrl"], rows[0]["url"])
            self.assertEqual(rows[1]["linkBasis"], "thread")
            cfg["tid"] = 98
            pages[d._SINA + "view_123_99.html"] = page(block)
            self.assertEqual(d._sina("0100.HK", start, end, True), [])
            cfg["stockCode"] = "03690"
            pages[d._SINA + "list_hk00100.html"] = page("")
            with self.assertRaises(RuntimeError):
                d.fetch_sina("0100.HK", end)

    def test_st_declared_requires_single_matching_symbol_and_no_reshare(self):
        data = message(10, 10, entities={"sentiment": {"basic": "Bullish"}})
        self.assertEqual(d._st_row("BTC", data)["declared"], "bullish")
        for fields in [
            {"entities": None},
            {"entities": {"sentiment": {"basic": "bullish"}}},
            {"entities": {"sentiment": {"basic": "Neutral"}}},
            {"entities": {"sentiment": None}},
            {"symbols": []},
            {"symbols": [{"symbol": "MU"}]},
            {"symbols": [{"symbol": "BTC.X"}, {"symbol": "MU"}]},
            {"reshare_message": {"id": 5}},
            {"body": "RT @someone $BTC.X looks good"},
        ]:
            self.assertNotIn("declared", d._st_row("BTC", dict(data, **fields)))

    def test_st_conversation_does_not_require_or_inherit_parent_stance(self):
        parent = message(10, 10)
        post = d._st_row("BTC", dict(parent, entities={"sentiment": {"basic": "Bearish"}}))
        thread = dict(
            parent=parent,
            messages=[
                reply(11, 11),
                reply(12, 12, entities={"sentiment": {"basic": "Bullish"}}),
                reply(13, 13, entities={"sentiment": {"basic": "Bearish"}}, symbols=[]),
            ],
        )
        with patch.object(d, "_get", return_value=thread):
            rows = d._st_replies("BTC", 10, post, 13)
        self.assertEqual(post["declared"], "bearish")
        self.assertEqual([i.get("declared") for i in rows], [None, "bullish", None])
