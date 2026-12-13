"""Hold fixed the v0.3 static panel and vary only the gate for a five-session long."""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from statistics import fmean

from . import graded
from . import window_control as old
from .model import ASSETS, ROOT
from .replay import CASES, save
from .windows import walk

LEVELS = ("弱", "中", "强")
POLICIES = ("rotation", "strict", "graded", "mediumPlus", "strongOnly")
ACCEPT = {"graded": LEVELS, "mediumPlus": LEVELS[1:], "strongOnly": LEVELS[2:]}


def panel(symbol, bars, blocked):
    """Produce labels before assigning any payoff. One walk for all five policies."""
    closed = [b for b in bars if b["complete"]]
    labels = {d["date"]: d["rule"] for d in walk(symbol, bars, enhanced=True)}
    dates = [row["date"] for row in closed]
    decisions = old.select(dates, labels, blocked)
    statuses = Counter(d["status"] for d in decisions)
    records = []
    for d in decisions:
        if d["status"] in ("excluded", "noExit"):
            continue
        x = labels[d["date"]]
        g = x["grade"]
        if g["level"] not in (*LEVELS, "无") or (g["level"] in LEVELS) != (g["phase"] in old.PHASES):
            raise ValueError("阶段或信号等级无效")
        records.append(
            dict(
                symbol=symbol,
                cutoff=d["date"],
                index=d["index"],
                strict=x["phase"],
                phase=g["phase"],
                level=g["level"],
                score=g["score"],
                excess=g.get("excess"),
                counts=d["counts"],
            )
        )
    return records, dict(
        closes=len(decisions),
        excluded=statuses["excluded"],
        noExit=statuses["noExit"],
        eligible=len(records),
    )


def triggers(row, policy):
    if policy == "rotation":
        return True
    if policy == "strict":
        return row["strict"] in old.PHASES
    # The grade carries evidence requirements independent of the score threshold.
    return row["level"] in ACCEPT[policy]


def choose(records, policy):
    """Per-symbol non-overlap, shared among the phases and strengths within a policy."""
    free = {}
    picks = []
    last = {}
    for row in records:
        s, i = row["symbol"], row["index"]
        if i <= last.get(s, -1):
            raise ValueError("候选记录未按交易日递增")
        last[s] = i
        if i < free.get(s, 0) or not triggers(row, policy):
            continue
        picks.append(row)
        free[s] = i + old.HOLD
    return picks


def settle(records, tapes):
    """Compute all-day diagnostics only after schedules are fixed."""
    series = {s: [r for r in tape if r["complete"]] for s, tape in tapes.items()}
    for row in records:
        tape = series[row["symbol"]]
        i = row["index"]
        if row["cutoff"] != tape[i]["date"]:
            raise ValueError("日期与收盘索引不符")
        entry, exit_bar = tape[i + 1], tape[i + old.HOLD]
        row.update(
            entry=entry["date"],
            entryOpen=entry["open"],
            end=exit_bar["date"],
            exitClose=exit_bar["close"],
            net=exit_bar["close"] / entry["open"] - 1 - old.COST,
        )


def describe(records, base):
    summary = old.performance(records)
    # Drop exactly one largest net return. Do not reschedule or fill the vacated slot.
    best = max(records, key=lambda r: r["net"], default=None)
    trimmed = list(records)
    if best:
        trimmed.remove(best)
    worst = min(records, key=lambda r: r["net"], default=None)
    others = list(records)
    if worst:
        others.remove(worst)
    mix = fmean(base[r["symbol"]] for r in records) if records else None
    return dict(
        **summary,
        best={k: best[k] for k in ("symbol", "cutoff", "net")} if best else None,
        nWithoutBest=len(trimmed),
        meanWithoutBest=fmean(t["net"] for t in trimmed) if trimmed else None,
        worst={k: worst[k] for k in ("symbol", "cutoff", "net")} if worst else None,
        meanWithoutWorst=fmean(t["net"] for t in others) if others else None,
        sameMixMean=mix,
        overSameMix=summary["meanNet"] - mix if mix is not None else None,
    )


def size_only(row):
    """Diagnostic inside new fear triggers. All other v0.3 fear tests must hold."""
    # A qualifying v0.4 fear signal already requires a waiting majority,
    # 8 valid voters and 3 low-confidence voters from 2 different styles.
    c = row["counts"]
    return (
        row["phase"] == "极端恐惧"
        and row["strict"] == "未共振"
        and c.get("buyers", 0) > c.get("small", 0)
        and 3 * c["buyers"] <= c["sample"]
        and 2 * c["low"] >= c["waiting"]
    )


def summarize(records, picks, policy, base):
    enabled = [r for r in records if triggers(r, policy)]
    total = dict(triggered=len(enabled), occupied=len(enabled) - len(picks), **describe(picks, base))
    symbols = {}
    for s in base:
        possible = [r for r in enabled if r["symbol"] == s]
        trades = [r for r in picks if r["symbol"] == s]
        symbols[s] = dict(
            triggered=len(possible), occupied=len(possible) - len(trades), **describe(trades, base)
        )
    result = dict(total=total, symbols=symbols)
    if policy != "rotation":
        key = "strict" if policy == "strict" else "phase"
        result["phases"] = {
            p: dict(
                triggered=sum(t[key] == p for t in enabled),
                **describe([r for r in picks if r[key] == p], base),
            )
            for p in old.PHASES
        }
    if policy == "graded":
        result["levels"] = {
            level: dict(
                triggered=sum(t["level"] == level for t in enabled),
                **describe([r for r in picks if r["level"] == level], base),
            )
            for level in LEVELS
        }
        result["postHocSizeOnly"] = dict(
            triggered=sum(size_only(r) for r in enabled),
            **describe([r for r in picks if size_only(r)], base),
        )
        result["byStrict"] = {
            name: dict(
                triggered=sum((r["strict"] in old.PHASES) == keep for r in enabled),
                **describe([r for r in picks if (r["strict"] in old.PHASES) == keep], base),
            )
            for name, keep in [("strictTriggered", True), ("newSignal", False)]
        }
    return result


def compare(tapes, blocked):
    records = []
    counts = Counter()
    for symbol in ASSETS:
        rows, stats = panel(symbol, tapes[symbol], blocked)
        records.extend(rows)
        counts.update(stats)
    # Each selection is independent. A weak alert may occupy the all-grade arm
    # without censoring a subsequent stronger signal in the other arms.
    schedules = {p: choose(records, p) for p in POLICIES}
    settle(records, tapes)
    grouped = {s: [r for r in records if r["symbol"] == s] for s in ASSETS}
    base = {s: fmean(r["net"] for r in group) if group else None for s, group in grouped.items()}
    all_days = dict(
        total=describe(records, base), symbols={s: describe(group, base) for s, group in grouped.items()}
    )
    studies = {p: summarize(records, chosen, p, base) for p, chosen in schedules.items()}
    for r in records:
        r["selected"] = []
    for policy, schedule in schedules.items():
        for r in schedule:
            r["selected"].append(policy)
    # A simultaneous trigger need not be an actual matched entry: an earlier
    # trade may still occupy one policy on the same close.
    overlap = {}
    for name, a, b in [("both", True, True), ("onlyGraded", False, True), ("onlyStrict", True, False)]:
        group = [
            r for r in records if ("strict" in r["selected"]) == a and ("graded" in r["selected"]) == b
        ]
        overlap[name] = describe(group, base)
    return dict(
        entryOverlap=overlap,
        calendar=dict(counts),
        eligibleDates=len({r["cutoff"] for r in records}),
        allDays=all_days,
        policies=studies,
        days=records,
    )


def analyze(folder):
    symbols = list(dict.fromkeys([*ASSETS, *(case.symbol for case in CASES)]))
    blobs = {s: (folder / f"{s}.json").read_bytes() for s in symbols}
    tapes = {s: json.loads(data) for s, data in blobs.items()}
    blocked = old.intervals(tapes)
    return dict(
        mode="price-only-rules",
        panel="static-enhanced",
        start=old.START,
        end=old.END,
        holdBars=old.HOLD,
        roundTrip=old.COST,
        direction="long",
        entry="nextOpen",
        exit="fifthClose",
        excludedIntervals=blocked,
        acceptedLevels=ACCEPT,
        levelSource="rule.grade.level",
        minimumScore={
            band: min(i / 10 for i in range(1001) if graded.level(i / 10) == band) for band in LEVELS
        },
        sha256={s: sha256(data).hexdigest() for s, data in blobs.items()},
        **compare(tapes, blocked),
    )


if __name__ == "__main__":
    report = analyze(ROOT / "data/replay/bars")
    save(ROOT / "docs/graded-control.json", report)
    print(report["calendar"])
    print("All days", report["allDays"]["total"])
    for policy, results in report["policies"].items():
        print(policy, results["total"])
    print(report["policies"]["graded"]["levels"])
