"""Synthetic provider responses used only in the offline unit tests."""

from copy import deepcopy
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch

from leek import news


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def reply(ts, cid=2, author="reader", parent=1, target=1):
    return dict(
        id=cid,
        body="@StocktwitsNews test &amp; reply",
        user={"username": author},
        created_at=iso(ts),
        conversation={"parent_message_id": parent, "in_reply_to_message_id": target},
    )


def post(ts, tags=("MU", "SOXX"), title="Micron update"):
    return dict(
        id=1,
        body=title,
        user={"username": "StocktwitsNews"},
        links=[{"url": "https://stocktwits.com/news/test/1"}],
        symbols=[dict(symbol=k) for k in tags],
        created_at=iso(ts),
        conversation={"replies": 2},
    )


def thread(ts=10):
    return dict(parent=post(ts), messages=[reply(ts + 1), reply(ts + 2, cid=3, target=2)])


class NewsTests(TestCase):
    def test_only_direct_replies(self):
        raw = thread()
        raw["messages"].extend(
            [
                reply(12, 4, parent=22),
                reply(15, 5, author="StocktwitsNews"),
                reply(11, 6, author="bad/path"),
                {"id": 7},
            ]
        )
        self.assertIsNone(news._st_item(raw, "chips", 2))
        item = news._st_item(raw, "chips", 1)
        self.assertEqual(item["symbols"], ["MU", "SOXX"])
        self.assertEqual(
            item["comments"],
            [
                dict(
                    text="test & reply",
                    author="reader",
                    ts=11,
                    url="https://stocktwits.com/reader/message/2",
                )
            ],
        )
        self.assertTrue(item["thread_url"].endswith("StocktwitsNews/message/1"))

    def test_cutoff_then_dedup(self):
        item = news._st_item(thread(), "chips", 1)
        item["likeCount"] = 999
        item["comments"] += [
            dict(item["comments"][0], ts=9, text="before publication"),
            dict(item["comments"][0], ts=12, text="later"),
            dict(
                item["comments"][0],
                ts=11,
                text="  TEST  &  reply ",
                url="https://stocktwits.com/reader/message/3",
            ),
        ]
        later = news._st_item(thread(20), "chips", 1)
        later["id"] = "repost"
        raw = [later, item, deepcopy(item)]
        before = deepcopy(raw)
        self.assertEqual(news.asof(raw, 10), [])
        at_close = news.asof(raw, 11)
        self.assertEqual(len(at_close), 1)
        self.assertNotIn("likeCount", at_close[0])
        self.assertEqual(len(at_close[0]["comments"]), 1)
        self.assertEqual(at_close[0]["comments"][0]["text"], "test & reply")
        self.assertEqual(news.asof(raw, 21), [later])
        self.assertEqual(raw, before)

    def test_unpaired_unsafe_and_unknown_times_are_excluded(self):
        ok = news._st_item(thread(), "chips", 1)
        invalid = [
            None,
            {},
            dict(ok, ts=True),
            dict(ok, url="javascript:alert(1)"),
            dict(ok, comments=None),
            dict(ok, comments=[]),
        ]
        for change in [{"ts": None}, {"ts": "10"}, {"text": " "}, {"url": "http://test.invalid/"}]:
            invalid.append(dict(ok, comments=[dict(ok["comments"][0], **change)]))
        self.assertEqual(news.asof(invalid, 50), [])
        with self.assertRaises(ValueError):
            news._ts("2026-08-01T02:03:04")

    def test_tags_alone_do_not_qualify(self):
        self.assertIsNone(news._st_header(post(1, ["MU"], "Unrelated"), "chips"))
        self.assertIsNone(news._st_header(post(1, ["SOXX"], "Bitcoin"), "crypto"))
        self.assertIsNone(news._st_header(post(1, ["GLD"], "Goldman"), "gold"))
        for sector, ticker, title, symbol in [
            ("gold", "GLD", "Gold prices", "GOLD"),
            ("us", "KO", "Coca-Cola", "KO"),
            ("crypto", "PEPE.X", "PEPE token", "PEPE"),
            ("crypto", "BTC.X", "Bitcoin", "BTC"),
            ("hk", "MNMXF", "MiniMax IPO", "0100.HK"),
            ("hk", "MPNGY", "Meituan", "3690.HK"),
        ]:
            item = news._st_header(post(1, [ticker], title), sector)
            self.assertEqual(item["symbols"], [symbol])

    def test_community_link_requires_verified_domain(self):
        shared = post(10, ["GLD"], "poster's own opinion")
        shared["user"] = {"username": "poster"}
        shared["links"] = [{"url": "https://finance.yahoo.com/article/test", "title": "Gold prices"}]
        self.assertEqual(news._st_header(shared, "gold")["title"], "Gold prices")
        shared["links"][0]["url"] = "https://finance.yahoo.com.evil.invalid/article"
        self.assertIsNone(news._st_header(shared, "gold"))

    def test_history_filters_late_replies_in_real_code_path(self):
        raw = thread(100)
        raw["messages"].append(dict(reply(106, 7), body="after cutoff"))

        def source(url):
            if url.endswith("user/StocktwitsNews.json"):
                return {"messages": [raw["parent"]]}
            if url.endswith("conversation/1.json"):
                return raw
            return {}

        with patch.object(news, "_get", side_effect=source):
            self.assertEqual(news.history("chips", 100), [])
            items = news.history("chips", 105)
        self.assertEqual(len(items), 1)
        self.assertEqual([c["ts"] for c in items[0]["comments"]], [101])

    def test_hk_discussion_is_labeled_separately(self):
        c = dict(
            id=8,
            type="comment",
            story_id=5,
            parent_id=5,
            author="reader",
            created_at_i=42,
            text="<p>First &amp; only.</p>",
        )
        raw = dict(
            id=5,
            type="story",
            url="https://example.org/article",
            author="poster",
            title="MiniMax model",
            created_at_i=30,
            children=[
                c,
                dict(c, id=9, author="poster"),
                dict(c, id=10, parent_id=8),
                dict(c, id=11, text=None),
                dict(c, id=12, text="[deleted]"),
            ],
        )
        item = news._hn_item(raw, "MiniMax", 5)
        self.assertIn("技术社区", item["community"])
        self.assertEqual(item["symbols"], ["0100.HK"])
        self.assertEqual(len(item["comments"]), 1)
        self.assertEqual(item["comments"][0]["text"], "First & only.")
        self.assertIsNone(news._hn_item(dict(raw, title="Minimax chess engine"), "MiniMax", 5))

    def test_cursor_moves_to_range_without_guessing_timestamps(self):
        pages = [
            [dict(id=100000, created_at=iso(120000))],
            [dict(id=10000, created_at=iso(3000))],
            [dict(id=30000, created_at=iso(30010)), dict(id=29980, created_at=iso(29990))],
        ]
        with patch.object(news, "_page", side_effect=pages):
            self.assertEqual(news._seek("s", 30000), pages[-1])

    def test_offline_no_sample_data(self):
        with patch.object(news, "_get", return_value={}):
            for sector in ("hk", "crypto", "us", "gold", "chips"):
                self.assertEqual(news.fetch(sector), [])
            with self.assertRaises(ValueError):
                news.fetch("bad/sector")
