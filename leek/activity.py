"""Local discussion counts, independent of the selected post / reply sample."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from statistics import fmean

from .comments import SECRET

FIELDS = ("symbol", "date", "source", "coverage", "replies")


def load(folder):
    path = Path(folder) / "private-comments" / "activity.csv"
    records = {}
    if not path.is_file():
        return records
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError("每日统计表头与 docs/activity-template.csv 不符")
        for i, row in enumerate(reader, 2):
            if None in row or None in row.values():
                raise ValueError(f"第 {i} 行列数不符")
            s, day, source, status, n = (row[k].strip() for k in FIELDS)
            if s not in ("BTC", "0100.HK") or date.fromisoformat(day).isoformat() != day:
                raise ValueError(f"第 {i} 行日期或代码无效")
            if not 1 <= len(source) <= 60 or SECRET.search(source):
                raise ValueError(f"第 {i} 行请仅填公开讨论区名称")
            if (
                status not in ("complete", "gap")
                or (status == "gap" and n)
                or (status == "complete" and not (n.isascii() and n.isdecimal() and len(n) <= 10))
            ):
                raise ValueError(f"第 {i} 行完整采集需填非负整数，缺失必须留空")
            key = s, source, day
            if key in records:
                raise ValueError(f"第 {i} 行同一平台、标的、交易日重复")
            records[key] = int(n) if n else None
    return records


def attach(stream, symbol, bars, records):
    """Each date may only use that source's complete prior trading sessions."""
    dates = [r["date"] for r in bars if r["complete"]]
    index = {d: i for i, d in enumerate(dates)}
    for s, _, d in records:
        if s == symbol and dates[0] <= d <= dates[-1] and d not in index:
            raise ValueError(f"{symbol} 的 {d} 不是交易日，请按上一收盘至本次收盘汇总")
    for row in stream:
        day = row["date"]
        i = index[day]
        # A new source in a future file must not change an earlier observation.
        sources = sorted({src for s, src, d in records if s == symbol and d <= day})
        activity = []
        for source in sources:
            current = records.get((symbol, source, day))
            prior = [records.get((symbol, source, d)) for d in dates[max(0, i - 20) : i]]
            base = fmean(prior) if len(prior) == 20 and None not in prior else None
            activity.append(
                dict(
                    source=source,
                    replies=current,
                    status="未完整覆盖"
                    if current is None
                    else "当日零回复"
                    if current == 0
                    else "有回复",
                    ratio=current / base if current is not None and base else None,
                )
            )
        if activity:
            row["activity"] = activity
