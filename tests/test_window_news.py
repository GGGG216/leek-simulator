"""No network required. Exercise leakage and duplication in the rolling archive."""

import unittest

from leek.runtime import valid_items
from leek.window_news import combine


def article(pid, ts, reply, *, symbol="BTC"):
    return dict(
        id=pid,
        sector="crypto",
        symbols=[symbol],
        ts=ts,
        title=f"topic {pid}",
        url=f"https://example.com/news/{pid}",
        thread_url=f"https://example.com/thread/{pid}",
        comments=[
            dict(
                author="reader",
                ts=reply,
                text=f"reply {reply}",
                url=f"https://example.com/comment/{pid}/{reply}",
            )
        ],
    )


class WindowNewsTest(unittest.TestCase):
    def test_future_repost_cannot_erase_earlier_pair(self):
        early = article("original", 10, 13)
        late = dict(article("repost", 40, 42), url=early["url"])
        entries = combine("BTC", [late, early], 50)
        self.assertEqual(entries, [early])
        self.assertEqual(valid_items(entries, "crypto", 20, "BTC"), [early])

    def test_duplicate_pages_merge_only_in_the_same_thread(self):
        early = article("original", 10, 13)
        later = article("original", 10, 25)
        same_title = dict(article("second", 30, 32), title=early["title"])
        entries = combine("BTC", [later, early, same_title, early], 50)
        self.assertEqual(len(entries), 1)
        self.assertEqual([c["ts"] for c in entries[0]["comments"]], [13, 25])
        self.assertEqual(valid_items(entries, "crypto", 15, "BTC"), [early])
        self.assertEqual(valid_items(entries, "crypto", 12, "BTC"), [])

    def test_mismatched_or_future_entries_do_not_count(self):
        rows = [
            article("other", 10, 11, symbol="PEPE"),
            dict(article("wrong", 20, 21), sector="hk"),
            article("bad", 30, 29),
            article("future", 30, 45),
        ]
        self.assertEqual(combine("BTC", rows, 40), [])

    def test_earliest_complete_pair_and_cap(self):
        row = article("old", 10, 50)
        timely = dict(article("other", 11, 15), url=row["url"])
        self.assertEqual(combine("BTC", [row, timely], 60), [timely])
        history = [article("old", 10, t) for t in range(25, 10, -1)]
        result = combine("BTC", history, 30)
        self.assertEqual([c["ts"] for c in result[0]["comments"]], list(range(11, 17)))
