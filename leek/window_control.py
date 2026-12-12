"""Cross-asset calendar exclusions for the three crowd phases. No network or models."""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from statistics import fmean, median

from .model import ASSETS, FEE, ROOT
from .replay import CASES
from .windows import PERIODS, walk

START, END = "2026-06-01", "2026-11-30"
HOLD = 5
COST = 2 * FEE
PHASES = ("极端恐惧", "上涨后磨盘", "无人问津")
ANNOTATED = tuple((s, start, end) for s, start, end, phase in PERIODS if phase in PHASES)


def intervals(tapes):
    """Freeze the old case cutoffs and their five subsequent sessions as well."""
    result = [dict(symbol=s, start=start, end=end) for s, start, end in ANNOTATED]
    for case in CASES:
        dates = [r["date"] for r in tapes[case.symbol] if r["complete"] and r["date"] >= case.cutoff]
        if len(dates) <= HOLD or dates[0] != case.cutoff:
            raise ValueError(f"{case.symbol} 缺少截止日或后续 5 个交易日 {case.cutoff}")
        result.append(dict(symbol=case.symbol, start=case.cutoff, end=dates[HOLD]))
    return result


def overlaps(begin, end, blocked):
    # Calendar span includes weekends even for markets that do not trade on weekends.
    return any(begin <= b["end"] and end >= b["start"] for b in blocked)


def select(dates, labels, blocked):
    """Choose entries using calendar dates and point-in-time labels. No exit prices."""
    if any(x >= y for x, y in zip(dates, dates[1:])):
        raise ValueError("交易日重复或乱序")
    days = []
    free = 0
    for i, day in enumerate(dates):
        if not START <= day <= END:
            continue
        if i + HOLD >= len(dates):
            status = "noExit"
        elif overlaps(day, dates[i + HOLD], blocked):
            status = "excluded"
        else:
            phase = labels[day]["phase"]
            if phase == "样本不足":
                status = "insufficient"
            elif phase == "未共振":
                status = "quiet"
            elif phase not in PHASES:
                raise ValueError(f"未知阶段 {phase}")
            elif i < free:
                status = "occupied"
            else:
                # A new signal at the fifth close enters at the *following* open.
                status = "taken"
                free = i + HOLD
        days.append(dict(date=day, index=i, status=status))
        if status not in ("excluded", "noExit"):
            days[-1]["phase"] = labels[day]["phase"]
            days[-1]["counts"] = {
                k: labels[day][k]
                for k in ("sample", "waiting", "low", "buyers", "small", "missed", "lost")
                if k in labels[day]
            }
    return days


def score(symbol, bars, labels, blocked):
    """Evaluate accepted days only, sharing one five-bar position across phases."""
    rows = [b for b in bars if b["complete"]]
    days = select([r["date"] for r in rows], labels, blocked)
    picks = []
    for d in days:
        if d["status"] != "taken":
            continue
        i = d["index"]
        entry, exit_bar = rows[i + 1], rows[i + HOLD]
        raw = exit_bar["close"] / entry["open"] - 1
        picks.append(
            dict(
                symbol=symbol,
                cutoff=d["date"],
                phase=d["phase"],
                direction="long",
                entry=entry["date"],
                entryOpen=entry["open"],
                end=exit_bar["date"],
                exitClose=exit_bar["close"],
                net=raw - COST,
                counts=d["counts"],
            )
        )
    return days, picks


def performance(trades):
    values = [t["net"] for t in trades]
    wins = sum(x > 0 for x in values)
    return dict(
        n=len(values),
        dates=len({t["cutoff"] for t in trades}),
        symbols=len({t["symbol"] for t in trades}),
        wins=wins,
        winRate=wins / len(values) if values else None,
        meanNet=fmean(values) if values else None,
        medianNet=median(values) if values else None,
    )


def coverage(days):
    """Describe ingredients without reclassifying any phase."""
    rows = [d["counts"] for d in days if d["status"] in ("quiet", "taken", "occupied")]
    if not rows or any("waiting" not in r for r in rows):
        return None
    return dict(
        majorityWaiting=sum(2 * r["waiting"] > r["sample"] for r in rows),
        majorityLost=sum(2 * r["lost"] > r["sample"] for r in rows),
        anySmallBuy=sum(r["small"] > 0 for r in rows),
        maxLow=max(r["low"] for r in rows),
        maxMissed=max(r["missed"] for r in rows),
        maxLostFraction=max(r["lost"] / r["sample"] for r in rows),
    )


def summarize(days, trades):
    freq = Counter(d["status"] for d in days)
    eligible = len(days) - freq["excluded"] - freq["noExit"]
    return dict(
        closes=len(days),
        excluded=freq["excluded"],
        noExit=freq["noExit"],
        eligible=eligible,
        insufficient=freq["insufficient"],
        quiet=freq["quiet"],
        triggered=freq["taken"] + freq["occupied"],
        occupied=freq["occupied"],
        coverage=coverage(days),
        performance=performance(trades),
        phases={
            phase: dict(
                triggered=sum(d.get("phase") == phase for d in days),
                **performance([t for t in trades if t["phase"] == phase]),
            )
            for phase in PHASES
        },
    )


def universe(tapes, blocked, *, enhanced):
    """Each variant starts without a position or an inherited holding window."""
    all_days, all_picks, by_symbol = [], [], {}
    for s in ASSETS:
        tape = tapes[s]
        labels = {r["date"]: r["rule"] for r in walk(s, tape, enhanced=enhanced)}
        days, picks = score(s, tape, labels, blocked)
        by_symbol[s] = summarize(days, picks)
        all_days.extend(days)
        all_picks.extend(picks)
    return dict(
        total=summarize(all_days, all_picks),
        eligibleDates=len({d["date"] for d in all_days if d["status"] not in ("excluded", "noExit")}),
        symbols=by_symbol,
        trades=all_picks,
    )


def analyze(folder):
    symbols = list(dict.fromkeys([*ASSETS, *(c.symbol for c in CASES)]))
    blobs = {s: (folder / f"{s}.json").read_bytes() for s in symbols}
    tapes = {s: json.loads(blob) for s, blob in blobs.items()}
    blocked = intervals(tapes)
    return dict(
        mode="price-only-rules",
        start=START,
        end=END,
        holdBars=HOLD,
        roundTrip=COST,
        excludedIntervals=blocked,
        **universe(tapes, blocked, enhanced=False),
        postHocEnhanced=universe(tapes, blocked, enhanced=True),
        sha256={s: sha256(blob).hexdigest() for s, blob in blobs.items()},
    )


if __name__ == "__main__":
    report = analyze(ROOT / "data/replay/bars")
    (ROOT / "docs/window-control.json").write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf8"
    )
    print(report["total"])
    print("Post hoc", report["postHocEnhanced"]["total"])
