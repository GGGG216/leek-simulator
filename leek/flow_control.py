"""Independent price-only negative control. Run with python -m leek.flow_control."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from hashlib import sha256
from statistics import fmean, median

from .model import ASSETS, ROOT, execute, fallback
from .replay import CASES, panel
from .runtime import observed, warmup

START, END = "2026-06-01", "2026-11-30"
HOLD = 5
COST = 0.002
ARMS = ("belowHalf", "atLeastHalf")
EXCLUDE = {"MU" if c.symbol == "SOXX" else c.symbol: c.cutoff for c in CASES}


def fresh_votes(symbol, row, group, accounts):
    """Mirror replay.baseline, but retain only events generated at this close."""
    now = row["ts"]
    prices = {symbol: row["close"]}
    votes = []
    for p in group:
        a = accounts[p["id"]]
        if now - a["updated"] < p["minutes"] * 60:
            continue
        # As in baseline, fallback runs before execute. The ledger snapshots
        # before, headroom and signed delta after any reset, before fees.
        previous = a["last"].get(symbol)
        decision = fallback(p, a, prices, symbol, row, now, [])
        event = execute(p, a, prices, symbol, decision, now)
        same_cycle = previous and previous["cycle"] == event["cycle"]
        votes.append(
            dict(
                event,
                id=p["id"],
                archetype=p["archetype"],
                room=event["headroom"],
                priorTarget=previous["target"] if same_cycle else None,
            )
        )
    return votes


def screen(row, votes):
    """No future prices enter the screen. Fraction is over eligible dip votes only."""
    fresh = {v["id"]: v for v in votes if v["ts"] == row["ts"]}
    if len(fresh) < 8:
        return "tooFewVotes", []
    if row["ret5"] is None or row["ret5"] >= 0:
        return "notDown", []
    members = [
        dict(v, added=v["delta"] + 1e-12 >= 0.002)
        for v in fresh.values()
        if v["bias"] == "抄底" and v["before"] >= 0 and v["room"] + 1e-12 >= 0.02
    ]
    if len(members) < 3:
        return "tooFewDip", []
    not_added = sum(not v["added"] for v in members)
    return ARMS[int(2 * not_added >= len(members))], members


def event_exclusion(symbol, rows):
    """Protect the event cutoff and every holding bar from either window."""
    if symbol not in EXCLUDE:
        return set(), None
    cutoff = EXCLUDE[symbol]
    idx = next((i for i, r in enumerate(rows) if r["date"] == cutoff), None)
    if idx is None or idx + HOLD >= len(rows):
        raise ValueError(f"{symbol} 缺少事件窗口 {cutoff}")
    return set(range(idx - HOLD, idx + HOLD + 1)), [cutoff, rows[idx + HOLD]["date"]]


def walk(symbol, bars, extra_windows=()):
    rows = observed([b for b in bars if b["complete"]])
    if not rows or any(a["ts"] >= b["ts"] for a, b in zip(rows, rows[1:])):
        raise ValueError(f"{symbol} 快照为空、时间戳重复或乱序")
    blocked, window = event_exclusion(symbol, rows)
    group = panel(symbol)
    accounts = warmup(group, {symbol: []}, rows[0]["ts"])
    next_free = 0
    days = []
    trades = []
    for i, row in enumerate(rows):
        if row["ret20"] is None:
            continue
        votes = fresh_votes(symbol, row, group, accounts)
        if not START <= row["date"] <= END or i + HOLD >= len(rows):
            continue
        day = dict(date=row["date"], fresh=len(votes), taken=False)
        days.append(day)
        if i in blocked or any(
            row["date"] <= end and rows[i + HOLD]["date"] >= start for start, end in extra_windows
        ):
            day["status"] = "excluded"
            continue
        status, members = screen(row, votes)
        day["status"] = status
        if not members:
            continue
        if i < next_free:
            continue
        day["taken"] = True
        next_free = i + HOLD
        entry, exit_bar = rows[i + 1], rows[i + HOLD]
        n = sum(not v["added"] for v in members)
        trades.append(
            dict(
                symbol=symbol,
                cutoff=row["date"],
                arm=status,
                ret5=row["ret5"],
                fresh=len(votes),
                eligible=len(members),
                notAdded=n,
                fraction=n / len(members),
                entry=entry["date"],
                end=exit_bar["date"],
                net=exit_bar["close"] / entry["open"] - 1 - COST,
                contributors=[
                    dict(
                        id=v["id"],
                        style=v["archetype"],
                        before=v["before"],
                        room=v["room"],
                        after=v["weight"],
                        delta=v["delta"],
                        action=v["action"],
                        added=v["added"],
                        constraint=v.get("constraint"),
                        target=v.get("target"),
                        priorTarget=v.get("priorTarget"),
                    )
                    for v in members
                ],
            )
        )
    return days, trades, window


def counts(days):
    freq = Counter(d["status"] for d in days)
    fresh = len(days) - freq["excluded"] - freq["tooFewVotes"]
    return dict(
        closes=len(days),
        excluded=freq["excluded"],
        fresh8=fresh,
        down=fresh - freq["notDown"],
        **{arm: freq[arm] for arm in ARMS},
        taken=sum(d["taken"] for d in days),
    )


def performance(trades):
    summary = {}
    for arm in ARMS:
        batch = [t for t in trades if t["arm"] == arm]
        returns = [t["net"] for t in batch]
        wins = sum(x > 0 for x in returns)
        best = max(batch, key=lambda t: t["net"]) if wins else None
        rest = sorted(returns)[:-1] if best else []
        summary[arm] = dict(
            n=len(returns),
            wins=wins,
            meanNet=fmean(returns) if returns else None,
            winRate=wins / len(returns) if returns else None,
            exploratory=dict(
                medianNet=median(returns) if returns else None,
                distinctDates=len({t["cutoff"] for t in batch}),
                best={k: best[k] for k in ("symbol", "cutoff", "net")} if best else None,
                nWithoutBest=len(rest) if best else None,
                meanNetWithoutBest=fmean(rest) if rest else None,
            ),
        )
    return summary


def universe(tapes, extra_windows=()):
    symbols, events = {}, {}
    days, trades = [], []
    by_day = defaultdict(list)
    for symbol, bars in tapes.items():
        daily, picks, event = walk(symbol, bars, extra_windows)
        if event:
            events[symbol] = event
        symbols[symbol] = dict(samples=counts(daily), arms=performance(picks))
        days.extend(daily)
        trades.extend(picks)
        for d in daily:
            by_day[d["date"]].append(d)
    return dict(
        excludedEvents=events,
        samples=counts(days),
        arms=performance(trades),
        symbols=symbols,
        byDate={day: counts(batch) for day, batch in sorted(by_day.items())},
        trades=trades,
    )


def analyze(folder):
    tapes, hashes = {}, {}
    for symbol in ASSETS:
        blob = (folder / f"{symbol}.json").read_bytes()
        hashes[symbol] = sha256(blob).hexdigest()
        tapes[symbol] = json.loads(blob)
    primary = universe(tapes)
    # Post hoc check for cross-asset contamination. Reapply the same selection
    # procedure from scratch after excluding all three calendar intervals.
    strict = universe(tapes, tuple(primary["excludedEvents"].values()))
    return dict(
        mode="price-only-rules",
        start=START,
        end=END,
        holdBars=HOLD,
        roundTrip=COST,
        **primary,
        postHocAllSymbols=strict,
        sha256=hashes,
    )


if __name__ == "__main__":
    result = analyze(ROOT / "data/replay/bars")
    path = ROOT / "docs/flow-control.json"
    path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8"
    )
    print(result["samples"], result["arms"])
    print("Post hoc", result["postHocAllSymbols"]["samples"], result["postHocAllSymbols"]["arms"])
