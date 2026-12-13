"""Reproducible chart cases and historical metrics. Defaults to local, immutable inputs."""

from __future__ import annotations

import argparse
import hashlib
from collections import Counter
from itertools import groupby

from . import market, probe, replay, trend, trend_crowd, trend_eval, trend_probe
from .model import ASSETS, ROOT

SYMBOLS = (*ASSETS, "SOXX")
HISTORICAL = tuple(s for s in SYMBOLS if s not in {"PEPE", "0100.HK"})
CASES = (
    ("BTC", "九周连阴", "2026-10-05", "2026-12-06", "周"),
    ("0100.HK", "低位反弹", "2026-11-21", "2026-12-11", "日"),
    ("SOXX", "半导体回落", "2026-10-01", "2026-10-30", "日"),
    ("BTC", "六月冷清", "2026-06-26", "2026-06-30", "日"),
    ("BTC", "第一段磨盘", "2026-07-07", "2026-08-17", "日"),
    ("BTC", "第二段磨盘", "2026-08-23", "2026-09-16", "日"),
)


def _load(folder, early, fetch):
    tapes = {}
    manifest = {}
    for s in HISTORICAL if early else SYMBOLS:
        start, end = (
            (("2018-02-09" if s == "BTC" else "2017-10-01"), "2020-12-31")
            if early
            else ("2020-10-01", "2026-12-12")
        )
        path = folder / "trend" / ("early" if early else "bars") / (s + ".json")

        def get():
            return [b for b in market.fetch_history(s, start, end) if b["complete"]]

        data = replay.cached(path, get, offline=not fetch)
        if not data or any(not b["complete"] or not start <= b["date"] <= end for b in data):
            raise ValueError(f"{s} 日期或日线状态有误")
        stamps = trend.series(s, data)
        tapes[s] = [
            dict(**b, **{k: v for k, v in p.items() if k != "date"})
            for b, p in zip(data, stamps, strict=True)
        ]
        manifest[s] = dict(
            first=data[0]["date"],
            last=data[-1]["date"],
            bars=len(data),
            source=data[0]["source"],
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
    return tapes, manifest


def _events(rows):
    points = []

    def note(row, label, detail=None):
        points.append(dict(date=row["date"], label=label, detail=detail or row["detail"]))

    head = rows[0]
    if head["direction"] != "flat" and head["duration"] > 1:
        note(
            head,
            "延续" + ("上行" if head["direction"] == "up" else "下行"),
            f"区间开始前已确认，至当日连续 {head['duration']} 根。",
        )
    seen = set()
    for i, row in enumerate(rows):
        if (
            row.get("alertStart")
            and row["alert"] != row["direction"]
            and ("burst-" + row["alert"]) not in seen
        ):
            note(row, "短线上破" if row["alert"] == "up" else "短线下破", row["alertDetail"])
            seen.add("burst-" + row["alert"])
        if row["direction"] == "flat" and row["watch"] != "flat" and row["watch"] not in seen:
            note(row, ("下行" if row["watch"] == "down" else "上行") + "预警")
            seen.add(row["watch"])
        if row["duration"] == 1 and row["direction"] != "flat":
            note(row, ("上行" if row["direction"] == "up" else "下行") + "确认")
        elif i and row["duration"] == 1 and row["direction"] == "flat":
            note(row, "原趋势解除")
        if (
            row["label"].endswith("加速")
            and i
            and not rows[i - 1]["label"].endswith("加速")
            and row["duration"] > 1
        ):
            note(row, row["label"])
        if (
            row["label"] in ("下行中反弹", "上行中回撤", "上涨后整理", "下跌后整理")
            and row["label"] not in seen
        ):
            note(row, row["label"])
            seen.add(row["label"])
    if not points:
        note(head, head["label"])
    return points


def _crowd_note(symbol, start, end, periods):
    hits = [p for p in periods if p["symbol"] == symbol and start <= p["start"] and p["end"] <= end]
    if not hits:
        return "仅回放价格结构，这段未逐日运行散户模型。"
    runs = [r for p in hits for r in p["dynamic"]["runs"]]
    counts = Counter()
    for p in hits:
        counts.update(p["dynamic"]["phases"])
    days = sum(p["model"]["days"] for p in hits)
    model = [r for p in hits for r in p["model"]["samples"] if r["side"] != "wait"]
    dip = next((r for r in runs if r["phase"] == "阴跌"), None)
    if hits[0]["label"] in ("上涨后磨盘", "无人问津", "极端恐惧"):
        goal = hits[0]["label"]
        summary = f"规则散户在标注期内有 {hits[0]['dynamic']['phases'].get(goal, 0)} / {hits[0]['dynamic']['days']} 天符合{goal}。"
    elif dip:
        summary = f"规则散户 {dip['start'][5:]} 首次出现阴跌，区间内共 {counts['阴跌']} 天。"
    else:
        summary = f"规则散户共有 {len(runs)} 段候选，同阶段连续日合并。"
    longest = max(runs, key=lambda r: r["days"], default=None)
    if longest and longest["phase"] == "无人问津" and longest["days"] > 1:
        summary += (
            f"{longest['start'][5:]} 起的 {longest['days']} 天无人问津合计一段，含持续移出自选的记录。"
        )
    if not days:
        return summary
    summary += f"DeepSeek 抽样 {days} 天，"
    if not model:
        return summary + "五类合并后均观望。"
    return (
        summary
        + "、".join(f"{r['date'][5:]} {r['phase']}（{r['level']} {r['score']} 分）" for r in model)
        + "。"
    )


def case(tapes, periods, symbol, title, start, end, unit):
    all_rows = tapes[symbol]
    rows = [r for r in all_rows if start <= r["date"] <= end]
    if not rows:
        raise ValueError(f"{symbol} 所选样本为空")
    prev = next((r for r in reversed(all_rows) if r["date"] < start), None)
    bars = (
        trend.weekly(symbol, rows)
        if unit == "周"
        else [{k: r[k] for k in ("date", "open", "high", "low", "close")} for r in rows]
    )
    timeline = []
    for d, group in groupby(rows, key=lambda r: r["direction"]):
        g = list(group)
        timeline.append(
            dict(
                start=g[0]["date"],
                end=g[-1]["date"],
                direction=d,
                label={"up": "上行", "down": "下行", "flat": "未定向"}[d],
                days=len(g),
            )
        )
    counts = Counter(r["direction"] for r in rows)
    tight = sum(r["consolidating"] for r in rows)
    after = sum(r["label"] == "上涨后整理" for r in rows)
    change = round(100 * (rows[-1]["close"] / (prev["close"] if prev else bars[0]["open"]) - 1), 2)
    summary = f"{len(rows)} 根日线中，上行 {counts['up']} 天，下行 {counts['down']} 天，未定向 {counts['flat']} 天。"
    summary += f"其中 {tight} 天短线整理" + (f"，{after} 天保留前段涨幅的一半以上。" if after else "。")
    if unit == "周":
        summary += f"至 {rows[-1]['date'][5:]} 收盘才可确认连续 {rows[-1]['weeksDown']} 周收阴。"
    return dict(
        symbol=symbol,
        title=title,
        start=start,
        end=end,
        change=change,
        unit=unit,
        bars=bars,
        events=_events(rows),
        timeline=timeline,
        summary=summary,
        crowdNote=_crowd_note(symbol, start, end, periods),
    )


def _longest(tapes, symbol, year, side):
    """Pick display examples mechanically. Does not feed back into the engine."""
    rows = [r for r in tapes[symbol] if r["date"].startswith(str(year))]
    parts = [list(g) for x, g in groupby(rows, key=lambda r: r["direction"]) if x == side]
    if not parts:
        return []
    part = max(parts, key=len)[:40]
    return [
        (
            symbol,
            str(year) + (" 持续上涨" if side == "up" else " 持续回落"),
            part[0]["date"],
            part[-1]["date"],
            "日",
        )
    ]


def run(folder, fetch=False, comparison=None):
    history, first = _load(folder, True, fetch)
    tapes, second = _load(folder, False, fetch)

    def evaluate(key, length=20):
        return trend_eval.evaluate(history, key, [(2018, 2020)], length=length) + trend_eval.evaluate(
            tapes, key, length=length
        )

    if comparison is None:
        comparison = (
            trend_crowd.run(folder)["periods"]
            if (folder / "windows/answers").is_dir()
            else probe.read(ROOT / "docs/trend-crowd.json")["periods"]
        )
    audit = (
        trend_probe.run(folder)["days"]
        if (folder / "trend/answers").is_dir()
        else probe.read(ROOT / "docs/trend-probe.json")["days"]
    )
    examples = [*CASES, *_longest(tapes, "BTC", 2022, "down"), *_longest(tapes, "QQQ", 2024, "up")]
    seen = {(s, b["date"]) for tape in (history, tapes) for s, rows in tape.items() for b in rows}
    cases = [case(tapes, comparison, *c) for c in examples]
    for panel in cases:
        panel["checkpoints"] = [
            dict(r, price=next(x["label"] for x in tapes[panel["symbol"]] if x["date"] == r["date"]))
            for r in audit
            if r["symbol"] == panel["symbol"] and panel["start"] <= r["date"] <= panel["end"]
        ]
    return dict(
        asof=max(r["last"] for r in second.values()),
        bars=len(seen),
        symbols=len(tapes),
        cases=cases,
        horizons={
            str(n): dict(
                fast=evaluate("fast", n),
                metrics=evaluate("direction", n),
                baseline=evaluate("baseline", n),
                tactical=evaluate("tactical", n),
            )
            for n in (10, 40)
        },
        fast=evaluate("fast"),
        metrics=evaluate("direction"),
        baseline=evaluate("baseline"),
        tactical=evaluate("tactical"),
        manifest=dict(early=first, recent=second),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="重算历史趋势与独立对照")
    parser.add_argument("--fetch", action="store_true", help="补齐缺失的公开行情，不接入模型")
    opts = parser.parse_args()
    result = run(ROOT / "data", opts.fetch)
    replay.save(ROOT / "docs/trends.json", result)
    for c in result["cases"]:
        print(c["title"], c["change"], c["summary"])
    for r in result["metrics"]:
        print(
            r["period"],
            "早期识别",
            r["early"],
            "/",
            r["windows"],
            "反向",
            r["falseStarts"],
            "/",
            r["starts"],
        )
