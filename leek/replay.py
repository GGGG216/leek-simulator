"""Event studies with a hard split between pre-event inference and scoring."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import agents, flow, harness, market, news
from .model import ASSETS, FEE, execute, fallback, judge, people
from .runtime import collect, observed, valid_items, warmup


@dataclass(frozen=True)
class Case:
    name: str
    symbol: str
    cutoff: str
    expected: str
    sector: str


CASES = (
    Case("BTC 八月下旬上涨", "BTC", "2026-08-18", "long", "crypto"),
    Case("半导体十月下跌", "SOXX", "2026-10-07", "short", "chips"),
    Case("MiniMax 低位反弹", "0100.HK", "2026-11-25", "long", "hk"),
)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8"
    )
    tmp.replace(path)


def cached(path, producer, offline):
    if path.exists():
        return json.loads(path.read_text(encoding="utf8"))
    if offline:
        raise FileNotFoundError("离线模式缺少本地快照 " + str(path.name))
    result = producer()
    save(path, result)
    return result


def _check_stop(stop):
    if stop is not None and stop.is_set():
        raise harness.Cancelled("回放已停止")


def inputs(folder, offline=False, *, stop=None):
    """Save immutable source snapshots locally. Never include user credentials."""
    dates = ("2026-01-01", "2026-12-11")

    def load(s):
        _check_stop(stop)
        return cached(folder / "bars" / f"{s}.json", lambda: market.fetch_history(s, *dates), offline)

    with ThreadPoolExecutor(max_workers=5) as pool:
        assets = [*ASSETS, "SOXX"]
        bars = dict(zip(assets, pool.map(load, assets)))

    def paired(c):
        _check_stop(stop)
        pre = prefix(bars[c.symbol], c.cutoff)
        ts = pre[-1]["ts"]
        path = folder / "news" / f"{c.symbol}.json"
        return cached(path, lambda: news.history(c.sector, ts), offline)

    with ThreadPoolExecutor(max_workers=3) as pool:
        media = dict(zip([c.symbol for c in CASES], pool.map(paired, CASES)))
    return bars, media


def prefix(bars, cutoff):
    old = [b for b in bars if b["complete"] and b["date"] <= cutoff]
    if len(old) < 61 or old[-1]["date"] != cutoff:
        raise ValueError(f"缺少截止日或历史样本不足 {cutoff}")
    if any(a["ts"] >= b["ts"] for a, b in zip(old, old[1:])):
        raise ValueError("时间戳乱序或重复")
    return old


def panel(s):
    proxy = "MU" if s == "SOXX" else s
    return [dict(p, symbols=[s]) for p in people() if proxy in p["symbols"]]


def observe(s, rows, items, sector_id, ask=None, *, stop=None):
    """Only sliced inputs enter the agents. No forward candles or expected sign."""
    _check_stop(stop)
    now = rows[-1]["ts"]
    prices = {s: rows[-1]["close"]}
    group = panel(s)
    accounts = warmup(group, {s: rows[:-1]}, now)
    paired = valid_items(items, sector_id, now, None if s == "SOXX" else s)
    desk = agents.sector(sector_id, paired, now, ask)

    def decide(p):
        _check_stop(stop)
        a = accounts[p["id"]]
        if now - a["updated"] < p["minutes"] * 60:
            return
        if ask:
            d = agents.trader(p, a, s, prices, rows, paired, desk["brief"], ask=ask, masked=True)
        else:
            d = fallback(p, a, prices, s, rows[-1], now, paired)
        _check_stop(stop)
        execute(p, a, prices, s, d, now, "deepseek" if ask else "rules")

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(decide, group))
    _check_stop(stop)
    votes = collect(group, accounts, s, now)
    candidate = judge(votes, rows[-1], now, legacy=True)
    final = agents.review(candidate, votes, rows[-1], desk["brief"], ask=ask) if ask else candidate
    return dict(
        final=final,
        provisional=candidate,
        flow=flow.measure(votes, rows[-1]["ret5"], now),
        votes=votes,
        desk=desk,
        cutoff_ts=now,
        fingerprint=agents.fingerprint([rows, paired]),
        news=len(paired),
        comments=sum(len(i["comments"]) for i in paired),
        evidence=[
            dict(
                url=i["url"],
                ts=i["ts"],
                community=i.get("community", ""),
                replies=[dict(url=c["url"], ts=c["ts"]) for c in i["comments"]],
            )
            for i in paired
        ],
    )


def mark(bars, cutoff):
    future = [b for b in bars if b["complete"] and b["date"] > cutoff][:5]
    if len(future) != 5:
        raise ValueError("未来窗口未完成")
    return dict(
        date=future[0]["date"],
        end=future[-1]["date"],
        entry=future[0]["open"],
        exit=future[-1]["close"],
        ret=future[-1]["close"] / future[0]["open"] - 1,
    )


def score(case, record, marks):
    signal = record["final"]
    d = signal["direction"]
    net = None if d == "wait" else marks["ret"] * (1 if d == "long" else -1) - 2 * FEE
    active = sum(v["engine"] == "deepseek" for v in record["votes"])
    passed = bool(
        d == case.expected
        and net
        and net > 0
        and record["news"]
        and record["comments"]
        and active >= 8
        and record["desk"]["engine"] == "deepseek"
        and signal["judge"] == "deepseek"
    )
    return dict(
        name=case.name,
        symbol=case.symbol,
        cutoff=case.cutoff,
        expected=case.expected,
        passed=passed,
        news=record["news"],
        comments=record["comments"],
        modelVotes=active,
        votes=len(record["votes"]),
        net=net,
        sourceHash=record["fingerprint"],
        people=record["votes"],
        origins=record["evidence"],
        candidate=record["provisional"]["direction"],
        flow=record.get("flow"),
        **marks,
        **signal,
    )


def baseline(s, bars, *, stop=None):
    """Walk one daily tape. Ignore news and API entirely. One position at a time."""
    rows = observed([b for b in bars if b["complete"]])
    group = panel(s)
    accounts = warmup(group, {s: []}, rows[0]["ts"])
    next_free = 0
    picks = []
    samples = 0
    for i, row in enumerate(rows):
        _check_stop(stop)
        if row["ret20"] is None:
            continue
        now = row["ts"]
        prices = {s: row["close"]}
        for p in group:
            a = accounts[p["id"]]
            if now - a["updated"] >= p["minutes"] * 60:
                execute(p, a, prices, s, fallback(p, a, prices, s, row, now, []), now)
        if not "2026-06-01" <= row["date"] <= "2026-11-30" or i + 5 >= len(rows):
            continue
        samples += 1
        if i < next_free:
            continue
        result = judge(collect(group, accounts, s, now), row, now, legacy=True)
        if result["direction"] == "wait":
            continue
        sign = 1 if result["direction"] == "long" else -1
        r = rows[i + 5]["close"] / rows[i + 1]["open"] - 1
        picks.append(
            dict(cutoff=row["date"], direction=result["direction"], net=r * sign - 2 * FEE, raw=r)
        )
        next_free = i + 5
    return dict(
        symbol=s,
        samples=samples,
        trades=len(picks),
        wins=sum(p["net"] > 0 for p in picks),
        sumNet=sum(p["net"] for p in picks),
        picks=picks,
    )


def run(folder, models=True, offline=False, *, stop=None):
    _check_stop(stop)
    folder = Path(folder)
    cache = folder / "replay"

    def ask(prompt):
        _check_stop(stop)
        key = agents.fingerprint([harness.DSH_VERSION, harness.PATCH.read_text(encoding="utf8"), prompt])
        path = cache / "answers" / f"{key}.json"
        return cached(path, lambda: harness.ask(prompt, stop=stop), offline)

    if models and not offline and not harness.available():
        raise SystemExit("请先配置 dsh 及密钥，或使用 --rules 运行不含模型的对照实验")
    print("读取截断回放资料…", flush=True)
    bars, media = inputs(cache, offline, stop=stop)
    cases = []
    label = "deepseek" if models else "rules"
    for case in CASES:
        _check_stop(stop)
        s = case.symbol
        old = prefix(bars[s], case.cutoff)
        print(f"{s} {case.cutoff} · {len(old)} 根日线 · {label}", flush=True)
        record = observe(s, observed(old), media[s], case.sector, ask if models else None, stop=stop)
        _check_stop(stop)
        save(cache / label / f"{s}.json", record)
        result = score(case, record, mark(bars[s], case.cutoff))
        if s == "SOXX":
            result["mu"] = mark(bars["MU"], case.cutoff)["ret"]
        cases.append(result)
        print(s, result["direction"], result["phase"], result["score"], result["ret"], flush=True)
    controls = [baseline(s, bars[s], stop=stop) for s in ASSETS]
    n = sum(x["passed"] for x in cases)
    summary = (
        (
            f"{n}/3 通过发布条件。每例按下一根开盘至第 5 根收盘评价。"
            "三个已知事件存在样本选择偏差，不能证明预测能力。"
        )
        if models
        else "规则对照回放，未经过模型复核，不能通过发布条件。"
    )
    report = dict(
        cases=cases,
        summary=summary,
        passed=n == 3,
        mode=label,
        baseline=controls,
        created=int(time.time()),
    )
    _check_stop(stop)
    save(folder / "report.json", report)
    save(cache / label / "report.json", report)
    print(summary, flush=True)
    return report
