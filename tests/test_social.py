"""Public data can inform, but cannot substitute for, observed paper actions."""

import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from leek import agents, model, runtime, semantic, sentiment, social, social_replay

NOW = 1797200000


def post(i=1, **extra):
    return dict(
        dict(
            kind="post",
            symbol="BTC",
            text=f"{i} 我准备抄底。",
            source="Stocktwits",
            ts=NOW - i,
            author=f"Observer{i}",
            url="https://stocktwits.com/test/message/" + str(i),
        ),
        **extra,
    )


class DiscussionTests(TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"LEEK_X_ENABLE": "0"})
        env.start()
        self.addCleanup(env.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = runtime.Storage(temp.name)
        self.addCleanup(self.store.db.close)
        self.hub = social.Hub(self.store)
        self.journal = self.hub.journal

    def test_first_seen_only_including_overlapping_batches(self):
        self.journal.record("BTC", [post(), post(text="edited")], NOW)
        self.journal.record("BTC", [post(text="edit2")], NOW + 60)
        self.assertFalse(self.journal.asof("BTC", NOW - 1))
        rows = self.journal.asof("BTC", NOW + 120)
        self.assertEqual([v["text"] for v in rows], [post()["text"]])
        self.assertNotIn("Observer", json.dumps(rows))
        self.assertEqual(
            social.sanitize("BTC", post(author="@observer1"), NOW)["author"], rows[0]["author"]
        )
        self.assertFalse(self.journal.asof("BTC", NOW + 24 * model.DAY))
        self.journal.prune(NOW + 91 * model.DAY)
        self.assertFalse(self.journal.asof("BTC", NOW))

    def test_undated_reply_never_backfills_or_reenters(self):
        reply = post(
            kind="reply",
            ts=NOW - 300,
            source="Binance Square",
            parentUrl=post(5)["url"],
            linkBasis="thread",
            commentId="213",
            timeBasis="observed",
        )
        self.journal.record("BTC", [reply], NOW)
        self.journal.record("BTC", [dict(reply, ts=NOW + 600)], NOW + 600)
        report = self.hub.measure("BTC", NOW)
        self.assertEqual(report["examples"][0]["ts"], NOW)
        self.assertEqual(report["examples"][0]["commentId"], "213")
        self.assertEqual(self.hub.measure("BTC", NOW + 3 * model.DAY)["authors"], 0)
        summary = social_replay.analyze(
            [reply, post(6, ts=NOW + 1), post(4, ts=NOW - model.DAY), post()], "BTC", "test", NOW
        )
        self.assertEqual(summary["raw"], 1)
        self.assertNotIn("Observer", str(summary))

    def test_reject_malformed_time_links_and_credentials(self):
        for opts in (
            dict(symbol="KO"),
            dict(source="fake"),
            dict(kind="reply"),
            dict(ts=NOW + 1),
            dict(observedAt=NOW + 1),
            dict(parentTs=NOW),
            dict(timeBasis="guessed"),
            dict(url="https://guest@example.com"),
            dict(url="javascript:void(0)"),
            dict(url="https://x.com/?token%3Da"),
            dict(text="authorization: test"),
        ):
            self.assertIsNone(social.sanitize("BTC", post(**opts), NOW), opts)

    def test_provider_error_keeps_old_content_does_not_leak_exception(self):
        self.journal.record("BTC", [post()], NOW)
        self.hub.scan("BTC", "Stocktwits", Mock(side_effect=RuntimeError("not-for-display")), NOW)
        report = self.hub.measure("BTC", NOW)
        self.assertEqual(report["sample"], 1)
        self.assertIn("请求失败", str(report["feeds"]))
        self.assertNotIn("not-for-display", str(report))
        self.assertFalse(social.public_summary(report))
        self.assertIn("不足", social.context(report, {}, None))

    def test_x_cooldown_preserved_on_failure_and_restart(self):
        fn = Mock(side_effect=RuntimeError)
        self.hub.scan("BTC", "X", fn, NOW)
        after_restart = social.Hub(self.store)
        after_restart.scan("BTC", "X", fn, NOW + social.X_COOLDOWN - 1)
        fn.assert_called_once()
        after_restart.scan("BTC", "X", fn, NOW + social.X_COOLDOWN)
        self.assertEqual(fn.call_count, 2)
        self.assertNotIn("X", dict(self.hub.providers("BTC")))

    def test_local_file_can_be_removed(self):
        path = self.hub.local_path("BTC")
        path.parent.mkdir()
        path.write_text("invalid", encoding="utf8")
        self.assertIn("导入失败", str(self.hub.measure("BTC", NOW)["feeds"]))
        with patch.object(social.x_feed, "load", return_value=[post(source="X")]):
            self.assertEqual(self.hub.measure("BTC", NOW)["sample"], 1)
        self.assertFalse(self.journal.asof("BTC", NOW))
        path.unlink()
        self.assertEqual(self.hub.measure("BTC", NOW)["sample"], 0)

    def test_aggregate_only_and_judge_cannot_upgrade(self):
        rows = [post(i, text=f"private word {i} 我准备抄底") for i in range(1, 10)]
        report = sentiment.measure(rows, "BTC", NOW)
        summary = social.public_summary(report)
        self.assertIn("抄底", summary)
        self.assertNotIn("private word", summary)
        self.assertNotIn("Observer", summary)
        self.assertNotIn("https", summary)
        ask = Mock(return_value=dict(brief="多名账号表达意愿。"))
        agents.sector("crypto", [], NOW, ask, public_mood=summary)
        self.assertIn(summary, ask.call_args.args[0])
        signal = dict(phase="极端恐惧", reason="原始", direction="wait", phases=[])
        ask.return_value = dict(direction="long")
        result = agents.review(signal, [{}], {}, "", ask, live=True, public_mood=summary)
        self.assertEqual(result["direction"], "wait")
        self.assertIn(summary, ask.call_args.args[0])
        self.assertNotEqual(runtime.reviewed_key(signal, []), runtime.reviewed_key(signal, [], summary))
        self.assertIn("不能相减", social.context(report, dict(observations=[{"phase": "阴跌"}]), None))

    def test_declared_direction_never_counts_as_purchase(self):
        self.journal.record(
            "BTC",
            [
                post(2, declared="bullish", text="expecting volatility"),
                post(3, source="X", declared="bullish", text="weekly volatility"),
            ],
            NOW,
        )
        r = self.hub.measure("BTC", NOW)
        self.assertEqual((r["declared"], r["classified"]), (1, 1))
        self.assertEqual(r["examples"][0]["tags"], ["bullish"])
        self.assertFalse(r["examples"][1]["tags"])

    def test_no_inference_of_uninterest_from_missing_live_articles(self):
        person = next(x for x in model.people() if x["archetype"] == "herd")
        a = model.new_account(person, NOW)
        data = dict(ret1=0, ret3=0, ret5=0, pos20=0.4, vol_ratio=0)
        args = (person, a, {"BTC": 3}, "BTC", data, NOW, [])
        self.assertNotEqual(model.fallback(*args, discussion={})["bias"], "冷淡")
        lost = dict(authors=10, classified=5, metrics=[dict(key="abandon", pct=40)])
        self.assertEqual(model.fallback(*args, discussion=lost)["bias"], "冷淡")
        self.assertNotEqual(model.fallback(*args, discussion=dict(lost, authors=4))["bias"], "冷淡")


class SemanticTests(TestCase):
    def test_redaction_deduplication_and_cutoff(self):
        body = "I just bought 1 BTC @person https://example.org"
        rows = [
            post(2, author=post()["author"]),
            post(text=body),
            post(3, source="X"),
            post(4, ts=NOW + 1),
            post(5, timeBasis="observed"),
            post(6, text="authorization: test"),
        ]
        self.assertEqual(semantic.panel(rows, NOW), ["I just bought 1 BTC"])

    def test_quote_required_for_each_label(self):
        texts = ["I am scared"]
        value = dict(
            hits=[
                [0, "fear", "scared"],
                [0, "fear", "scared"],
                [0, "bullish", "made up"],
                [-1, "wait", "am scared"],
                [0, "alien", "I am"],
                [0, "fear", None],
                {},
            ]
        )
        result = semantic.compare(texts, value)
        self.assertEqual(result["model"], dict(authors=1, counts=dict(fear=1)))
        with self.assertRaises(ValueError):
            semantic.compare(texts, {})
