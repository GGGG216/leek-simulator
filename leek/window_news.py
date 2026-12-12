"""Build point-in-time discussion samples for the two annotated instruments."""

from __future__ import annotations

import json
from pathlib import Path

from . import news
from .model import ROOT

# Search dates are data-retrieval anchors only. Daily eligibility uses bar close timestamps.
ANCHORS = {
    "BTC": ("06-26", "06-30", "07-08", "07-16", "07-26", "08-05", "08-14", "08-26", "09-05", "09-16"),
    "0100.HK": ("11-23", "12-01", "12-11"),
}
SECTOR = {"BTC": "crypto", "0100.HK": "hk"}


def combine(symbol, items, cutoff):
    """A later repost cannot displace an earlier post or bring its comments forward."""
    threads = {}
    for item in items:
        if item.get("symbols") != [symbol] or item.get("sector") != SECTOR[symbol]:
            continue
        paired = news.asof([item], cutoff)
        if not paired:
            continue
        clean = paired[0]
        key = clean["id"], clean["url"], clean["thread_url"], clean["ts"]
        if key not in threads:
            threads[key] = clean
        else:
            threads[key]["comments"].extend(clean["comments"])
    # An article is first observable when the original post and at least one direct
    # reply are both available. Never mix two distinct comment threads.
    ordered = sorted(
        threads.values(), key=lambda r: (min(c["ts"] for c in r["comments"]), r["ts"], r["id"])
    )
    kept = []
    seen_ids, seen_urls, seen_titles = set(), set(), set()
    for row in ordered:
        url = row["url"].split("#", 1)[0]
        title = " ".join(row["title"].casefold().split())
        if row["id"] in seen_ids or url in seen_urls or title in seen_titles:
            continue
        seen_ids.add(row["id"])
        seen_urls.add(url)
        seen_titles.add(title)
        kept.append(row)
    return [dict(r, comments=r["comments"][:6]) for r in news.asof(kept, cutoff)]


def build(symbol, folder: Path, fetch=news.history):
    replay = folder / "replay"
    bars = json.loads((replay / "bars" / f"{symbol}.json").read_text(encoding="utf8"))
    closes = {
        row["date"][5:]: row["ts"] for row in bars if row["complete"] and row["date"].startswith("2026-")
    }
    items = json.loads((replay / "news" / f"{symbol}.json").read_text(encoding="utf8"))
    for md in ANCHORS[symbol]:
        items.extend(news.asof(fetch(SECTOR[symbol], closes[md]), closes[md]))
    return combine(symbol, items, closes[ANCHORS[symbol][-1]])


def save(symbol, folder, items):
    target = folder / "windows" / "news" / f"{symbol}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    tmp.replace(target)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="按历史截断日下载帖子，写入独立测试目录。")
    parser.add_argument("--out", type=Path, required=True, help="输出目录，将在其下创建 windows/news")
    args = parser.parse_args()
    for symbol in ANCHORS:
        records = build(symbol, ROOT / "data")
        save(symbol, args.out, records)
        print(symbol, len(records), sum(len(i["comments"]) for i in records))
