"""Synthetic public search responses. No external calls, credentials, or account data."""

import json
import os
import traceback
from datetime import datetime, timezone
from http.client import BadStatusLine
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from leek import x_feed
from leek.model import ASSETS, DAY

NOW = int(datetime(2026, 12, 13, tzinfo=timezone.utc).timestamp())
TOKEN = "synthetic-only-test-token"
ENV = {"LEEK_X_ENABLE": "1", "X_BEARER_TOKEN": TOKEN}


def post(pid="101", **changes):
    return {
        "id": pid,
        "text": "$BTC 下跌后会反弹吗？",
        "author_id": "123456789",
        "lang": "zh",
        "created_at": "2026-12-12T23:59:59.000Z",
        **changes,
    }


class XFeedTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "BTC.json"
        mock = patch("leek.x_feed.HTTPSConnection")
        self.addCleanup(mock.stop)
        self.https = mock.start()
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        env = patch.dict(os.environ, {}, clear=True)
        self.addCleanup(env.stop)
        env.start()

    def load(self, page, symbol="BTC", now=NOW):
        self.path.write_text(json.dumps(page), encoding="utf8")
        return x_feed.load(self.path, symbol, now)

    def test_requires_independent_credential_opt_in_and_symbol(self):
        for env in (
            {},
            {"LEEK_X_ENABLE": "1", "DEEPSEEK_API_KEY": TOKEN},
            {"X_BEARER_TOKEN": TOKEN},
            {**ENV, "LEEK_X_ENABLE": "true"},
            {**ENV, "LEEK_X_SYMBOLS": ""},
            {**ENV, "X_BEARER_TOKEN": "bad\r\nheader"},
            {**ENV, "LEEK_X_SYMBOLS": "UNKNOWN"},
        ):
            with patch.dict(os.environ, env):
                self.assertFalse(x_feed.enabled())
                with self.assertRaises(RuntimeError):
                    x_feed.fetch("BTC", NOW)
        with patch.dict(os.environ, ENV):
            self.assertTrue(x_feed.enabled())
            self.assertTrue(x_feed.enabled("BTC"))
            self.assertFalse(x_feed.enabled("MU"))
            with self.assertRaises(RuntimeError):
                x_feed.fetch("MU", NOW)
            with self.assertRaises(ValueError):
                x_feed.fetch("BTC -is:reply", NOW)
            with self.assertRaises(ValueError):
                x_feed.fetch("BTC", None)
            with patch.dict(os.environ, LEEK_X_SYMBOLS="MU, 0100.hk, BAD"):
                self.assertTrue(x_feed.enabled("MU"))
                self.assertTrue(x_feed.enabled("0100.HK"))
                self.assertFalse(x_feed.enabled("BTC"))
                self.assertFalse(x_feed.enabled("BAD"))
        self.https.assert_not_called()

    @patch.dict(os.environ, ENV)
    def test_search_single_get_fixed_origin_and_seven_day_cutoff(self):
        data = [
            post(),
            post("102", created_at="2026-12-05T23:59:59Z"),
            post("103", text="$BTC " + TOKEN),
        ]
        self.response.read.return_value = json.dumps(
            {"data": data, "meta": {"next_token": "x"}}
        ).encode()
        items = x_feed.fetch("BTC", NOW)
        self.assertEqual(items, self.load({"data": [post()]}))
        self.https.assert_called_once_with("api.x.com", timeout=7)
        self.conn.request.assert_called_once()
        method, path = self.conn.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(path).path, "/2/tweets/search/recent")
        self.assertNotIn(TOKEN, path)
        headers = self.conn.request.call_args.kwargs["headers"]
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        params = parse_qs(urlsplit(path).query)
        self.assertEqual(params["max_results"], ["10"])
        for term in ("$BTC", "-is:retweet", "lang:en", "lang:zh-CN", "lang:zh-TW"):
            self.assertIn(term, params["query"][0])
        self.assertIn("referenced_tweets.id", params["expansions"][0])
        self.conn.close.assert_called_once()

    @patch.dict(os.environ, ENV)
    def test_does_not_follow_redirects_or_reveal_error_details(self):
        for status in (302, 401, 403, 429, 500):
            self.response.status = status
            self.response.read.return_value = TOKEN.encode()
            self.conn.request.reset_mock()
            with self.assertRaisesRegex(RuntimeError, str(status)) as err:
                x_feed.fetch("BTC", NOW)
            self.assertNotIn(TOKEN, str(err.exception))
            self.conn.request.assert_called_once()
        self.response.read.assert_not_called()
        for error in (OSError(TOKEN), BadStatusLine(TOKEN)):
            self.conn.getresponse.side_effect = error
            with self.assertRaises(RuntimeError) as err:
                x_feed.fetch("BTC", NOW)
            self.assertNotIn(TOKEN, "".join(traceback.format_exception(err.exception)))

    def test_all_nine_symbols_exact_tags_and_language(self):
        tags = {
            "GOLD": "GC_F",
            "BTC": "btc",
            "3690.HK": "03690.HK",
            "0100.HK": "0100.HK",
            "PEPE": "PEPE",
            "MU": "MU",
            "QQQ": "QQQ",
            "AAPL": "AAPL",
            "KO": "KO",
        }
        self.assertEqual(set(tags), set(ASSETS))
        for symbol, tag in tags.items():
            with self.subTest(symbol=symbol):
                data = [
                    post("1", text=f"出现了${tag}波动", lang="zh-TW"),
                    post("2", text=f"${tag}. Sell?", lang="en"),
                    post("3", text=f"${tag}X"),
                    post("4", text=f"${tag}.X"),
                    post("5", text=f"${tag}", lang="fr"),
                    post("6", text=f"https://example.org/${tag}"),
                    post("7", text=f"#{tag}"),
                    post("8", text=f"${tag}", lang=None),
                ]
                self.assertEqual([i["symbol"] for i in self.load({"data": data}, symbol)], [symbol] * 2)
        self.assertEqual(self.load({"data": [post(text="$GOLD")]}, "GOLD"), [])
        self.assertEqual(self.load({"data": [post(text="$100")]}, "0100.HK"), [])
        self.https.assert_not_called()

    def test_reply_parent_expansion_is_context_only(self):
        parent = post("55", author_id="44", text="怎么看？", created_at="2026-12-12T23:00:00Z")
        refs = [{"type": "replied_to", "id": "55"}, {"type": "quoted", "id": "52"}]
        reply = post("102", referenced_tweets=refs, conversation_id="51")
        original = post(created_at="2026-12-13T07:00:00+08:00")
        items = self.load({"data": [original, reply, reply], "includes": {"tweets": [parent]}})
        self.assertEqual([i["kind"] for i in items], ["reply", "post"])
        self.assertEqual(items[0]["source"], "X")
        self.assertEqual(items[0]["url"], "https://x.com/i/status/102")
        self.assertEqual(items[0]["parentUrl"], "https://x.com/i/status/55")
        self.assertEqual(items[0]["parentTitle"], parent["text"])
        self.assertEqual(items[1]["parentUrl"], "")
        self.assertEqual(items[0]["author"], items[1]["author"])
        self.assertNotIn(original["author_id"], str(items))
        self.assertEqual(items[1]["ts"], NOW - 3600)
        self.assertEqual(self.load({"data": [reply]})[0]["parentTitle"], "")
        parent["created_at"] = "2026-12-12T23:59:59.001Z"
        self.assertEqual(self.load({"data": [reply], "includes": {"tweets": [parent]}}), [])

    def test_public_api_posts_field_names_and_fractional_time(self):
        parent = post("55", author_id="44", created_at="2026-12-12T23:59:58.5Z")
        reply = post(referenced_posts=[{"type": "replied_to", "id": "55"}])
        retweet = post("102", referenced_posts=[{"type": "retweeted", "id": "55"}])
        page = {"data": [reply, retweet], "includes": {"posts": [parent]}}
        self.assertEqual([i["parentTitle"] for i in self.load(page)], [parent["text"]])
        page["includes"]["users"] = [{"id": "44", "withheld": {"country_codes": ["CA"]}}]
        self.assertEqual(self.load(page), [])

    def test_utc_cutoff_before_dedup_and_offline_window(self):
        data = [
            post(created_at="2026-12-13T00:00:00.001Z"),
            post(created_at="2026-12-12T23:59:59.501Z"),
            post("102", created_at="2026-11-19T00:00:00Z"),
            post("103", created_at="2026-11-18T23:59:59Z"),
            post("104", created_at="2026-12-12T15:00:00"),
        ]
        self.assertEqual([item["ts"] for item in self.load({"data": data})], [NOW, NOW - 24 * DAY])
        self.https.assert_not_called()

    def test_private_incomplete_unrelated_and_retweet_rows_are_excluded(self):
        data = [
            None,
            post(author_id="1000"),
            post("1", protected=True),
            post("2", withheld={"country_codes": ["en"]}),
            post("3", conversation_id="20"),
            post("4", referenced_tweets=[{"type": "retweeted", "id": "20"}]),
            post("5", referenced_tweets=[{"type": "replied_to", "id": "5"}]),
            post("6", referenced_tweets=[{"type": "replied_to", "id": "20/evil"}]),
            post("7", text="$BTC Bearer " + TOKEN),
            post("8", author_id=None),
            post("9", author_id=[]),
            post("../10"),
            post("11", text="$BTC ?api_key=" + TOKEN),
            post("12", lang="de"),
            post("13", scopes={"followers": True}),
        ]
        users = [{"id": "1000", "protected": True}]
        self.assertEqual(self.load({"data": data, "includes": {"users": users}}), [])

    def test_no_matches_distinct_from_bad_pages_and_private_archives(self):
        self.assertEqual(self.load({"meta": {"result_count": 0}}), [])
        self.assertEqual(self.load({"data": []}), [])
        for page in (
            {},
            {"errors": [{"detail": TOKEN}]},
            {"data": None},
            {"data": [], "status": 429},
            {"data": [], "meta": {"result_count": 5}},
            [{"tweet": post()}],
            {"data": [post(dm_conversation_id="1300")]},
            {"data": [post()], "includes": {"users": None}},
        ):
            with self.assertRaises(ValueError) as err:
                self.load(page)
            self.assertNotIn(TOKEN, str(err.exception))
        self.path.write_text(TOKEN, encoding="utf8")
        with self.assertRaises(ValueError) as err:
            x_feed.load(self.path, "BTC", NOW)
        self.assertNotIn(TOKEN, str(err.exception))
        self.https.assert_not_called()
