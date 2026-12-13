"""Causal rolling panels. Human intervals only select report rows and model sampling dates."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

from . import agents, crowd, harness, probe, replay, watch
from .model import ASSETS, ROOT, execute, fallback, judge, reset_if_due, weight
from .runtime import observed, valid_items, warmup, withdrawals

PERIODS = (
    ("BTC", "2026-06-26", "2026-06-30", "无人问津"),
    ("BTC", "2026-07-07", "2026-08-17", "上涨后磨盘"),
    ("BTC", "2026-08-23", "2026-09-16", "上涨后磨盘"),
    ("0100.HK", "2026-11-21", "2026-12-01", "极端恐惧"),
    ("0100.HK", "2026-12-02", "2026-12-11", "反弹跟踪"),
)


def walk(
    symbol,
    bars,
    items=(),
    *,
    samples=(),
    pending=None,
    enhanced=False,
    dynamic=False,
    with_verdict=False,
    begin="2026-06-01",
):
    rows = observed([b for b in bars if b["complete"]])
    if any(a["ts"] >= b["ts"] or a["date"] >= b["date"] for a, b in zip(rows, rows[1:])):
        raise ValueError("日线乱序或重复")
    start = next((i for i, r in enumerate(rows) if r["date"] >= begin), len(rows))
    if start == len(rows):
        return []
    group = replay.panel(symbol)
    accounts = warmup(group, {symbol: rows[:start]}, rows[start]["ts"])
    result = []
    for i in range(start, len(rows)):
        x = rows[i]
        ts = x["ts"]
        prices = {symbol: x["close"]}
        links = valid_items(items, ASSETS[symbol][2], ts, symbol)
        votes = []
        explored = []
        due = sleeping = paused = absent = 0
        for p in group:
            a = accounts[p["id"]]
            if ts - a["updated"] < p["minutes"] * 60:
                continue
            due += 1
            if dynamic:
                if symbol not in watch.before(p, a, ts):
                    state = a["watch"]
                    if state["restUntil"] > ts:
                        sleeping += 1
                    elif state["states"][symbol]["state"] == "removed":
                        absent += 1
                    else:
                        paused += 1
                    continue
            reset_if_due(p, a, prices, ts)
            if pending is not None and x["date"] in samples:
                prompt = agents.trader_prompt(
                    p, a, symbol, prices, rows[: i + 1], links, masked=True, variant="attention"
                )
                pending.append((symbol, x["date"], ts, p, deepcopy(a), prices, prompt))
            d = crowd.proxy(p, fallback(p, a, prices, symbol, x, ts, links))
            event = execute(p, a, prices, symbol, d, ts)
            vote = dict(event, id=p["id"], archetype=p["archetype"])
            votes.append(vote)
            if enhanced:
                explored.append(crowd.explore(vote, x))
            if dynamic:
                watch.after(p, a, explored[-1] if enhanced else vote)
        rally = crowd.post_rally(rows[max(0, i - 59) : i + 1])
        original = crowd.measure(votes, ts, rally=rally, window=0)
        rule = crowd.measure(explored, ts, rally=rally, window=0) if enhanced else original
        if dynamic:
            exits = withdrawals(group, accounts, symbol, ts, "rules")
            rule = crowd.measure(
                explored if enhanced else votes,
                ts,
                rally=rally,
                window=0,
                removed=exits,
                roster=len(group),
            )
        prev = rows[i - 1]["ts"] if i else ts - 86400
        result.append(
            dict(
                date=x["date"],
                ts=ts,
                close=x["close"],
                ret1=x["ret1"],
                news=len(links),
                comments=sum(len(item["comments"]) for item in links),
                freshComments=sum(c["ts"] > prev for item in links for c in item["comments"]),
                freshPosts=sum(item["ts"] > prev for item in links),
                originalRule=original,
                rule=rule,
                model=None,
            )
        )
        if with_verdict:
            result[-1]["verdict"] = judge(
                explored if enhanced else votes,
                x,
                ts,
                rally=rally,
                removed=exits if dynamic else (),
                roster=len(group) if dynamic else None,
            )
        if dynamic:
            result[-1]["dynamic"] = dict(
                due=due,
                opened=len(votes),
                sleeping=sleeping,
                snoozed=paused,
                removed=len(exits),
                skippedRemoved=absent,
                roster=len(group),
                grade=rule["grade"],
            )
    return result


def prepare(folder, with_comments=False):
    work = []
    periods = []
    for s in dict.fromkeys(p[0] for p in PERIODS):
        bars = probe.read(folder / "replay/bars" / f"{s}.json")
        items = probe.read(folder / "windows/news" / f"{s}.json")
        if with_comments:
            from .comments import load

            items += load(folder, s)
        samples = set()
        intervals = [p for p in PERIODS if p[0] == s]
        for _, start, end, label in intervals:
            dates = [x["date"] for x in bars if x["complete"] and start <= x["date"] <= end]
            if not dates or dates[-1] != end:
                raise ValueError(f"{s} 缺少窗口收盘 {end}")
            if label != "反弹跟踪":
                samples.add(dates[(len(dates) - 1) // 2])
            samples.add(dates[-1])
        stream = walk(s, bars, items, samples=samples, pending=work, enhanced=True)
        separate = walk(s, bars, items, enhanced=True, dynamic=True)
        for item, other in zip(stream, separate, strict=True):
            if item["date"] != other["date"]:
                raise ValueError("动态与静态交易日不一致")
            item["dynamic"] = other["dynamic"]
        if with_comments:
            from . import activity

            activity.attach(stream, s, bars, activity.load(folder))
        for _, start, end, label in intervals:
            days = [x for x in stream if start <= x["date"] <= end]
            prev = next(x["close"] for x in reversed(stream) if x["date"] < start)
            periods.append(
                dict(
                    symbol=s,
                    start=start,
                    end=end,
                    label=label,
                    days=days,
                    ret=days[-1]["close"] / prev - 1,
                )
            )
    return periods, work


def answer(job, cache, online):
    s, date, ts, p, a, prices, prompt = job
    key = probe.sha(prompt)
    path = cache / f"{key}.json"
    if path.is_file():
        record = probe.read(path)
    elif (
        cache.parent.name == "private-windows"
        and (cache.parent.parent / "windows" / "answers" / path.name).is_file()
    ):
        # A local annotation without new model input must not trigger another paid call.
        record = probe.read(cache.parent.parent / "windows" / "answers" / path.name)
    elif online:
        try:
            record = dict(status="ok", answer=harness.ask(prompt))
        except harness.ExplicitRefusal:
            record = dict(status="refusal")
        except (ValueError, RuntimeError, TypeError, OSError):
            record = dict(status="error")
        replay.save(path, record)
    else:
        raise FileNotFoundError(f"缺少模型快照 {s} {date} {key}，可加 --rules 仅复算规则")
    if record["status"] != "ok":
        return record["status"], None
    try:
        raw = record["answer"]
        # The primary result requires every original field. In the sensitivity
        # check, a missing utterance is explicitly marked and never invented.
        absent = "text" not in raw
        d = agents.awareness_decision(
            p, dict(raw, text="未提交发言") if absent else raw, weight(a, prices, s)
        )
        v = execute(p, deepcopy(a), prices, s, d, ts, "deepseek")
        return ("missingText" if absent else "ok"), dict(v, id=p["id"], archetype=p["archetype"])
    except (TypeError, ValueError, KeyError, OverflowError, AttributeError):
        return "error", None


def run(folder, online=False, rules=False, with_comments=False):
    periods, jobs = prepare(folder, with_comments)
    if len(jobs) > 135:
        raise ValueError("超过抽样预算")
    cache = folder / ("private-windows" if with_comments else "windows")
    stats = Counter()
    by_date = {}
    if not rules:
        if online and not harness.available():
            raise RuntimeError("未配置 DeepSeek Harness")
        print("模型抽样任务", len(jobs), flush=True)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i, (job, res) in enumerate(
                zip(jobs, pool.map(lambda j: answer(j, cache / "answers", online), jobs)), 1
            ):
                status, vote = res
                stats[status] += 1
                by_date.setdefault((job[0], job[1]), []).append(res)
                if i % 10 == 0 or i == len(jobs):
                    print(i, stats, flush=True)
        for period in periods:
            for day in period["days"]:
                group = by_date.get((period["symbol"], day["date"]))
                if not group:
                    continue
                votes = [v for status, v in group if status == "ok"]
                extended = [v for status, v in group if status in ("ok", "missingText")]
                if len(extended) > len(votes):
                    check = crowd.measure(extended, day["ts"], rally=day["rule"]["rally"], window=0)
                    day["relaxedModel"] = dict(check, excluded=len(group) - len(extended))
                result = crowd.measure(
                    votes, day["ts"], rally=day["rule"]["rally"], window=0, details=True
                )
                result.update(
                    engine="deepseek",
                    excluded=len(group) - len(votes),
                    refusals=sum(status == "refusal" for status, _ in group),
                )
                day["model"] = result
    report = dict(periods=periods, stats=dict(stats), withComments=with_comments)
    replay.save(cache / "report.json", report)
    for p in periods:
        print(
            p["symbol"],
            p["start"],
            len(p["days"]),
            Counter(d["rule"]["phase"] for d in p["days"]),
            [(d["date"], d["model"]["phase"]) for d in p["days"] if d["model"]],
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="区间回放，默认只用快照")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--online", action="store_true", help="补齐最多 135 个 DeepSeek 任务")
    modes.add_argument("--rules", action="store_true", help="本地规则逐日模拟，不读取模型回答")
    parser.add_argument(
        "--with-comments",
        action="store_true",
        help="读取本地导入的评论，与 --online 同用会提交部分标题和回复给模型",
    )
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    try:
        run(args.data, args.online, args.rules, args.with_comments)
    except (RuntimeError, ValueError, OSError) as exc:
        parser.error(str(exc))
