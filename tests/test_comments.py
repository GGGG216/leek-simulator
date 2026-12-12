"""Only synthetic local fixtures; no platform access or model requests."""

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import comments
from leek.runtime import valid_items

CLOSE = int(datetime(2026, 6, 29, tzinfo=timezone.utc).timestamp())


def row(**changes):
    return {
        "symbol": "BTC",
        "source": "测试社区",
        "title": "测试帖",
        "post_time": "2026-06-28T23:00:00Z",
        "post_url": "https://example.org/p/1",
        "reply_time": "2026-06-29T08:00:00+08:00",
        "reply_url": "https://example.org/p/1#reply-11",
        "text": "回复，示例。",
        **changes,
    }


class CommentImportTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def import_rows(self, *items):
        path = self.folder / "comments.json"
        path.write_text(json.dumps(items), encoding="utf8")
        return comments.ingest(path, self.folder)

    def current(self, at=CLOSE):
        return valid_items(comments.load(self.folder, "BTC"), "crypto", at, "BTC")

    def test_csv_bom_multi_symbol_and_idempotence(self):
        path = self.folder / "输入 文件.csv"
        with path.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=comments.FIELDS)
            writer.writeheader()
            writer.writerows([row(), row(), row(symbol="0100.HK")])
        self.assertEqual(comments.load(self.folder, "BTC"), [])
        with patch("socket.socket.connect", side_effect=AssertionError("offline")):
            self.assertEqual(comments.ingest(path, self.folder), {"BTC": (1, 1), "0100.HK": (1, 1)})
            self.assertEqual(self.import_rows(row()), {"BTC": (1, 1)})
        self.assertEqual(self.current(CLOSE - 1), [])
        item = self.current()[0]
        self.assertEqual(item["url"], row()["post_url"])
        self.assertEqual(item["source"], row()["source"])
        self.assertEqual(
            item["comments"], [dict(text=row()["text"], url=row()["reply_url"], ts=CLOSE, author="匿名")]
        )
        self.assertEqual(comments.load(self.folder, "0100.HK")[0]["sector"], "hk")
        self.assertEqual(self.current(CLOSE + 31 * 86400), [])

    def test_merge_respects_each_reply_time(self):
        self.import_rows(row())
        later = row(
            reply_url="https://example.org/p/1#reply-12",
            reply_time="2026-06-29T00:00:00.001Z",
            text="收盘后",
        )
        minute = row(
            reply_url="https://example.org/p/1#reply-13",
            reply_time="2026-06-29T00:00Z",
            text="仅分钟精度",
        )
        self.assertEqual(self.import_rows(minute, later, row()), {"BTC": (1, 3)})
        self.assertEqual(len(self.current()[0]["comments"]), 1)
        self.assertEqual(len(self.current(CLOSE + 1)[0]["comments"]), 2)
        self.assertEqual(len(self.current(CLOSE + 59)[0]["comments"]), 3)

    def test_late_duplicate_title_cannot_hide_early_post(self):
        late = row(
            post_url="https://example.org/p/2",
            reply_url="https://example.org/p/2#reply-1",
            post_time="2026-06-29T00:01:00Z",
            reply_time="2026-06-29T00:02:00Z",
            text="晚一条",
        )
        self.import_rows(late, row())
        self.assertEqual(self.current()[0]["url"], row()["post_url"])
        self.assertEqual(self.current(CLOSE + 120)[0]["url"], late["post_url"])

    def test_no_retroactive_edit_or_reparenting_of_a_reply(self):
        self.import_rows(row())
        for change in [
            dict(text="编辑后"),
            dict(title="编辑后"),
            dict(post_url="https://example.org/p/2"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.import_rows(row(symbol="0100.HK"), row(**change))
            self.assertEqual(comments.load(self.folder, "0100.HK"), [])
            self.assertEqual(self.current()[0]["comments"][0]["text"], row()["text"])

    def test_bad_input_rejected_without_writing_archive(self):
        for change in [
            dict(post_time="2026-06-28T23:00:00"),
            dict(reply_time="2026-06-28T22:59:59Z"),
            dict(reply_time="2999-01-01T00:00:00Z"),
            dict(symbol="../OTHER"),
            dict(post_url="http://example.org/1"),
            dict(reply_url=row()["post_url"]),
            dict(post_url="https://user:password@example.org/1"),
            dict(reply_url="https://example.org/1?access_token=PRIVATE"),
            dict(post_url="https://example.org/1?%74oken%3DPRIVATE"),
            dict(text="Cookie: PRIVATE"),
            dict(unknown="PRIVATE"),
            dict(text=" "),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError) as error:
                self.import_rows(row(**change))
            self.assertNotIn("PRIVATE", str(error.exception))
        self.assertFalse((self.folder / "private-comments").exists())
        with self.assertRaises(ValueError):
            comments.load(self.folder, "../../BAD")
