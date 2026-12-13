"""Independent calendar check for the v0.4 rules. No model calls, no threshold search."""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from statistics import fmean

from . import technical
from .model import ASSETS, ROOT
from .replay import save
from .window_control import COST, HOLD, PHASES, performance
from .windows import walk

BEGIN, END = "2026-04-01", "2026-05-15"
PERIODS = ((BEGIN, "2026-04-15"), ("2026-04-16", "2026-04-30"), ("2026-05-01", END))
LEVELS = ("弱", "中", "强")
POLICIES = ("rotation", "strict", "static", "dynamic")


def observations(symbol, bars):
    """Cut the panel at the last signal close. Only settlement sees later bars."""
    past = [b for b in bars if b["complete"] and b["date"] <= END]
    if sum(b["date"] < BEGIN for b in past) < 42:
        raise ValueError(f"{symbol} 缺少均线或账户热身行情")
    static = walk(symbol, past, enhanced=True, begin=BEGIN)
    dynamic = walk(symbol, past, enhanced=True, dynamic=True, begin=BEGIN)
    atr = {b["date"]: x["atr"] for b, x in zip(past, technical.series(past), strict=True)}
    rows = []
    for a, b in zip(static, dynamic, strict=True):
        if a["date"] != b["date"]:
            raise ValueError("交易日不一致")
        dyn = b["dynamic"]
        row = dict(
            symbol=symbol,
            cutoff=a["date"],
            atr=atr[a["date"]],
            strict=a["rule"]["phase"],
            staticVotes=a["rule"]["sample"],
        )
        for mode, g in (("static", a["rule"]["grade"]), ("dynamic", dyn["grade"])):
            if g["level"] not in (*LEVELS, "无") or (g["level"] in LEVELS) != (g["phase"] in PHASES):
                raise ValueError("未知强度或阶段")
            row[mode] = {k: g[k] for k in ("phase", "level", "score")}
        row["participation"] = {
            k: dyn[k] for k in ("due", "opened", "sleeping", "snoozed", "skippedRemoved")
        }
        rows.append(row)
    return rows


def triggered(row, policy):
    if policy == "rotation":
        return True
    if policy == "strict":
        return row["strict"] in PHASES
    if policy not in POLICIES:
        raise ValueError("未知对照")
    return row[policy]["level"] in LEVELS


def select(rows, policy):
    """Single symbol. Never restart the five-bar clock on a period boundary."""
    if policy not in POLICIES:
        raise ValueError("未知对照")
    if len({r["symbol"] for r in rows}) > 1 or any(
        a["cutoff"] >= b["cutoff"] for a, b in zip(rows, rows[1:])
    ):
        raise ValueError("每个标的须单独按时间递增")
    picks = []
    free = 0
    for i, r in enumerate(rows):
        if i >= free and triggered(r, policy):
            picks.append(dict(symbol=r["symbol"], cutoff=r["cutoff"], index=i))
            free = i + HOLD
    return picks


def direction(close, atr, future):
    """Post-event labels only. Require a majority on the same side and one ATR at the end."""
    if len(future) != HOLD:
        raise ValueError("确认区间长度不符")
    if atr is None or atr <= 0:
        return "unresolved"
    for sign, label in ((1, "confirmed"), (-1, "opposite")):
        changes = [sign * (b["close"] - close) for b in future]
        if changes[-1] >= atr and sum(x > 0 for x in changes) > HOLD // 2:
            return label
    return "unresolved"


def check_tape(rows, tape):
    dates = [r["cutoff"] for r in rows]
    tape = [r for r in tape if r["complete"] and BEGIN <= r["date"] < "2026-06-01"]
    if (
        not dates
        or dates != [b["date"] for b in tape if b["date"] <= END]
        or len(tape) < len(rows) + HOLD
        or any(a["date"] >= b["date"] for a, b in zip(tape, tape[1:]))
    ):
        raise ValueError("信号与行情不符或缺少五月内的退出日")
    return tape


def settle(rows, tape, policy):
    trades = select(rows, policy)
    tape = check_tape(rows, tape)
    for trade in trades:
        i = trade.pop("index")
        entry, exit_bar = tape[i + 1], tape[i + HOLD]
        trade.update(
            entry=entry["date"],
            exit=exit_bar["date"],
            entryOpen=entry["open"],
            exitClose=exit_bar["close"],
            net=exit_bar["close"] / entry["open"] - 1 - COST,
            atr=rows[i]["atr"],
            signalClose=tape[i]["close"],
            outcome=direction(tape[i]["close"], rows[i]["atr"], tape[i + 1 : i + HOLD + 1]),
        )
        if policy == "strict":
            trade["phase"] = rows[i]["strict"]
        elif policy in ("static", "dynamic"):
            trade.update(rows[i][policy])
    return trades


def outcomes(trades):
    counts = Counter(t["outcome"] for t in trades)
    return dict(
        n=len(trades),
        confirmed=counts["confirmed"],
        opposite=counts["opposite"],
        unresolved=counts["unresolved"],
    )


def summary(trades, sessions, policy):
    alerts = [r for r in sessions if triggered(r, policy)]
    by_period = []
    for start, end in PERIODS:
        chosen = [t for t in trades if start <= t["cutoff"] <= end]
        by_period.append(
            dict(
                start=start,
                end=end,
                samples=sum(start <= r["cutoff"] <= end for r in sessions),
                triggered=sum(start <= r["cutoff"] <= end for r in alerts),
                **outcomes(chosen),
            )
        )
    return dict(
        triggered=len(alerts),
        direction=outcomes(trades),
        periods=by_period,
        rawDirection=outcomes(alerts),
        phaseDirections={k: outcomes([t for t in trades if t.get("phase") == k]) for k in PHASES},
        levelDirections={k: outcomes([t for t in trades if t.get("level") == k]) for k in LEVELS},
        **performance(trades),
        meanWithoutLargest=fmean(sorted(t["net"] for t in trades)[:-1]) if len(trades) > 1 else None,
        bySymbol={s: performance([t for t in trades if t["symbol"] == s]) for s in ASSETS},
    )


def analyze(folder):
    sessions = []
    hashes = {}
    trades = {p: [] for p in POLICIES}
    for s in ASSETS:
        raw = (folder / f"{s}.json").read_bytes()
        hashes[s] = sha256(raw).hexdigest()
        bars = json.loads(raw)
        days = observations(s, bars)
        for p in POLICIES:
            trades[p].extend(settle(days, bars, p))
        # Include every session for audit, even if it was skipped by the cooldown.
        tape = check_tape(days, bars)
        for i, row in enumerate(days):
            row["outcome"] = direction(tape[i]["close"], row["atr"], tape[i + 1 : i + HOLD + 1])
        sessions.extend(days)
    participation = Counter()
    for row in sessions:
        participation.update(row["participation"])
    return dict(
        start=BEGIN,
        end=END,
        cost=COST,
        hold=HOLD,
        samples=len(sessions),
        calendarDates=len({r["cutoff"] for r in sessions}),
        staticVotes=sum(r["staticVotes"] for r in sessions),
        dynamicVisits=dict(participation),
        sameTradeDates=len(
            {(t["symbol"], t["cutoff"]) for t in trades["static"]}
            & {(t["symbol"], t["cutoff"]) for t in trades["dynamic"]}
        ),
        policies={p: summary(t, sessions, p) for p, t in trades.items()},
        trades=trades,
        sampleCounts={m: dict(Counter(r[m]["level"] for r in sessions)) for m in ("static", "dynamic")},
        insufficient={
            m: sum(r[m]["phase"] == "样本不足" for r in sessions) for m in ("static", "dynamic")
        },
        days=sessions,
        sha256=hashes,
    )


if __name__ == "__main__":
    result = analyze(ROOT / "data/replay/bars")
    save(ROOT / "docs/spring-check.json", result)
    print({k: v for k, v in result.items() if k not in ("policies", "trades", "sha256", "days")})
    for p, v in result["policies"].items():
        print(p, v["triggered"], v["direction"])
        print(v["periods"])
        print(v["phaseDirections"], v["levelDirections"])
