"""Compare independent close-time price labels and paper-trader votes, offline only."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path

from . import model, probe, replay, runtime, trend, windows

DROP = ("BTC", "2026-10-05", "2026-12-06", "九周连阴")
CASES = (DROP, *windows.PERIODS)
PRICE_SIDE = {"long": "up", "short": "down"}


def historical_votes(folder):
    """Rebuild only the original nine samples. Do not populate a missing date with rule votes."""
    _, jobs = windows.prepare(folder)
    votes = defaultdict(list)
    counts = Counter()
    for job in jobs:
        status, vote = windows.answer(job, folder / "windows/answers", online=False)
        counts[status] += 1
        group = votes[job[:2]]
        if status == "ok":
            group.append(vote)
    return votes, dict(counts)


def compare(price, verdict):
    """Keep signed price state separate from the counter-trend hypothesis."""
    side = verdict["direction"]
    context = (
        "wait"
        if side == "wait"
        else "flat"
        if price["direction"] == "flat"
        else "same"
        if PRICE_SIDE[side] == price["direction"]
        else "opposite"
    )
    crowd = verdict["crowd"]
    dip = next(p for p in verdict["phases"] if p["name"] == "阴跌")
    return dict(
        date=price["date"],
        price=price["label"],
        direction=price["direction"],
        phase=verdict["phase"],
        level=verdict["level"],
        side=side,
        context=context,
        score=verdict["score"] if side != "wait" else None,
        candidates={p["name"]: p["score"] for p in verdict["phases"] if p.get("qualified")},
        sample=crowd["sample"],
        newLost=crowd["lost"],
        removed=crowd["grade"]["removed"],
        dipBuyers=dip.get("people", 0),
        dipAdds=dip.get("riskOn", 0),
        dipQualified=dip.get("qualified", False),
    )


def summarize(rows, *, sampled=False):
    """Only consecutive daily decisions of the same phase form a run."""
    result = dict(
        days=len(rows),
        phases=dict(Counter(r["phase"] for r in rows)),
        context=dict(Counter(r["context"] for r in rows)),
        side=dict(Counter(r["side"] for r in rows)),
        dipQualified=sum(r["dipQualified"] for r in rows),
    )
    if sampled:
        result["samples"] = rows
        return result
    runs = []
    previous = None
    for row in rows:
        if row["side"] != "wait":
            if previous != row["phase"]:
                runs.append(dict(phase=row["phase"], start=row["date"], days=0))
            runs[-1].update(end=row["date"], days=runs[-1]["days"] + 1)
        previous = row["phase"]
    result["runs"] = runs
    return result


def compare_symbol(folder: Path, symbol, samples):
    bars = probe.read(folder / "replay/bars" / f"{symbol}.json")
    items = probe.read(folder / "windows/news" / f"{symbol}.json")
    # Use the same price warm-up as the trend dashboard, while leaving all 2026
    # trader inputs and the prompt digests unchanged.
    history = probe.read(folder / "trend/bars" / f"{symbol}.json")
    original = {b["date"]: b for b in runtime.observed([b for b in bars if b["complete"]])}
    extended = {b["date"]: b for b in history if b["complete"]}
    for date, b in original.items():
        if any(b[k] != extended.get(date, {}).get(k) for k in ("open", "high", "low", "close")):
            raise ValueError(f"{symbol} {date} 历史价格不匹配")
    price = {r["date"]: r for r in trend.series(symbol, history)}

    # Two separate histories, not a substitution for the current day's headlines.
    def path(feed):
        return windows.walk(symbol, bars, feed, enhanced=True, dynamic=True, with_verdict=True)

    daily = {}
    for day, no_news in zip(path(items), path(()), strict=True):
        date = day["date"]
        if date != no_news["date"] or date not in price:
            raise ValueError(f"{symbol} {date} 缺少同期对照")
        x = original[date]
        point = price[date]
        full = compare(point, day["verdict"])
        full.update(news=day["news"], freshComments=day["freshComments"])
        model_sample = None
        if (symbol, date) in samples:
            signal = model.judge(samples[symbol, date], x, x["ts"], rally=day["rule"]["rally"])
            model_sample = compare(point, signal)
        daily[date] = (full, compare(point, no_news["verdict"]), model_sample)
    return daily


def interval(case, daily):
    symbol, start, end, label = case
    chosen = [row for date, row in daily.items() if start <= date <= end]
    if not chosen or chosen[-1][0]["date"] != end:
        raise ValueError(f"{symbol} 缺少区间收盘 {end}")
    dynamic, control, model_rows = zip(*chosen)
    return dict(
        symbol=symbol,
        start=start,
        end=end,
        label=label,
        price=dict(Counter(row["direction"] for row in dynamic)),
        newsDays=sum(row["news"] > 0 for row in dynamic),
        freshReplies=sum(row["freshComments"] for row in dynamic),
        dynamic=summarize(dynamic),
        noNews=summarize(control),
        model=summarize([x for x in model_rows if x is not None], sampled=True),
        **({"daily": list(dynamic)} if case == DROP else {}),
    )


def run(folder):
    samples, counts = historical_votes(folder)
    streams = {
        symbol: compare_symbol(folder, symbol, samples) for symbol in dict.fromkeys(c[0] for c in CASES)
    }
    return dict(status=counts, periods=[interval(c, streams[c[0]]) for c in CASES])


if __name__ == "__main__":
    report = run(model.ROOT / "data")
    replay.save(model.ROOT / "docs/trend-crowd.json", report)
    for p in report["periods"]:
        print(p["symbol"], p["start"], p["price"], p["dynamic"]["phases"], p["model"]["phases"])
