"""Dated public samples for comparison, never inputs to old DSH decisions or the live ledger."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256

from . import discussions, sentiment
from .model import DAY, ROOT
from .replay import save

# Fixed original samples plus the first 40-session BTC confirmation.
DATES = {
    "BTC": ("06-28", "06-30", "07-27", "08-17", "09-04", "09-16", "10-15", "10-25", "11-01", "12-04"),
    "0100.HK": ("11-26", "12-01", "12-11"),
    "MU": ("10-08", "10-20"),
}


def collect(folder, *, fetch=False):
    for symbol, dates in DATES.items():
        bars = json.loads((folder / "replay/bars" / (symbol + ".json")).read_text(encoding="utf8"))
        for md in dates:
            on = "2026-" + md
            end = next(b["ts"] for b in bars if b["date"] == on and b["complete"])
            key = folder / "discussion-audit" / (symbol + "-" + on + ".json")
            if not key.exists():
                if not fetch:
                    raise FileNotFoundError("本机未保存讨论样本。使用 --fetch 按固定日期抽样公开讨论。")
                try:
                    items = discussions.history(symbol, end - DAY + 1, end)
                except RuntimeError:
                    yield dict(symbol=symbol, date=on, status="请求失败", cutoff=end)
                    continue
                save(key, items)
            items = json.loads(key.read_text(encoding="utf8"))
            yield analyze(items, symbol, on, end)


def analyze(items, symbol, on, end):
    # Backfills are only a retrospective publication-time sample; undated replies are excluded.
    rows = [
        r
        for r in items
        if r.get("timeBasis", "published") == "published"
        and r.get("symbol") == symbol
        and end - DAY < r["ts"] <= end
    ]
    report = sentiment.measure(rows, symbol, end, limit=0)
    return dict(
        symbol=symbol,
        date=on,
        cutoff=end,
        status=report["status"],
        raw=report["raw"],
        sample=report["sample"],
        authors=report["authors"],
        classified=report["classified"],
        posts=report["posts"],
        replies=report["replies"],
        declared=report["declared"],
        sources=report["sources"],
        counts={r["key"]: r["count"] for r in report["metrics"]},
        hash=sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="对照公开讨论与历史阶段，输出去除用户内容的统计")
    parser.add_argument("--fetch", action="store_true", help="读取缺少的公开样本，不请求 X 或 DeepSeek")
    args = parser.parse_args()
    result = []
    for record in collect(ROOT / "data", fetch=args.fetch):
        result.append(record)
        print(
            record["symbol"],
            record["date"],
            record["status"],
            record.get("sample"),
            record.get("authors"),
            flush=True,
        )
    save(ROOT / "docs/social-replay.json", dict(records=result))
