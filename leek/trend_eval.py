"""Retrospective price-path evaluation. Imported by the report only, never by signals."""

from __future__ import annotations

from collections import Counter
from math import fsum, sqrt
from statistics import median

PERIODS = ((2021, 2024), (2025, 2025), (2026, 2026))


def _outcome(rows, i, side):
    unit = rows[i]["atr"]
    origin = rows[i]["close"]
    for x in rows[i + 1 : i + 11]:
        move = (x["close"] - origin) * side
        if move >= 2 * unit:
            return "follow"
        if move <= -2 * unit:
            return "falseStarts"
    return "pending"


def _tally(c, delay, rows, key, length):
    # Bind all time comparisons to the same symbol and calendar year.
    last_nonflat = "flat"
    for i, x in enumerate(rows):
        if not x["ready"]:
            continue
        c["sessions"] += 1
        d = x[key]
        if d == "flat":
            continue
        c["active"] += 1
        if last_nonflat != "flat" and last_nonflat != d:
            c["turns"] += 1
        last_nonflat = d
        previous = x["previous"][key] if x["previous"] else "flat"
        if previous == d:
            continue
        if i + 10 >= len(rows):
            c["excludedStarts"] += 1
            continue
        c["starts"] += 1
        c[_outcome(rows, i, 1 if d == "up" else -1)] += 1
    half = length // 2
    for i in range(0, len(rows) - length + 1, length):
        block = rows[i : i + length]
        prior = block[0]["previous"]
        if not prior or not prior["ready"] or not all(x["ready"] for x in block):
            c["warmup"] += 1
            continue
        c["blocks"] += 1
        path = [prior["close"]] + [x["close"] for x in block]
        distance = fsum(abs(a - b) for a, b in zip(path, path[1:]))
        net = path[-1] - path[0]
        atr = prior["atr"] * sqrt(length / 20)
        if abs(net) < 3 * atr or abs(net) < 0.4 * distance:
            if abs(net) <= atr and abs(net) <= 0.2 * distance:
                c["rangeBlocks"] += 1
                c["rangeDays"] += sum(x[key] != "flat" for x in block)
            continue
        side = "up" if net > 0 else "down"
        c["windows"] += 1
        c[side] += 1
        matches = [j for j, x in enumerate(block) if x[key] == side]
        c["sameDays"] += len(matches)
        c["warnEarly"] += int(any(x.get("watch") == side or x[key] == side for x in block[:half]))
        c[side + "Early"] += int(bool(matches) and matches[0] < half)
        if not matches:
            continue
        c["detected"] += 1
        c[side + "Detected"] += 1
        c["early"] += int(matches[0] < half)
        c["majority"] += int(len(matches) > half)
        delay.append(matches[0])


def _summarize(c, delay, period):
    keys = "windows warnEarly upEarly downEarly detected starts falseStarts turns follow pending excludedStarts early majority up down upDetected downDetected sessions active blocks warmup rangeBlocks rangeDays sameDays"
    return dict(
        period=period,
        **{k: c[k] for k in keys.split()},
        lag=median(delay) if delay else None,
        flips=round(100 * c["turns"] / max(1, c["sessions"]), 2),
    )


def evaluate(tapes, key="direction", periods=PERIODS, *, length=20):
    """Input already has frozen directions, closes and ATRs. No model functions here."""
    if length not in (10, 20, 40):
        raise ValueError("仅评估 10、20、40 根的窗口")
    metrics = []
    for first, last in periods:
        c = Counter()
        delay = []
        for rows in tapes.values():
            years = {year: [] for year in range(first, last + 1)}
            for i, row in enumerate(rows):
                y = int(row["date"][:4])
                if y in years:
                    years[y].append(dict(row, previous=rows[i - 1] if i else None))
            for group in years.values():
                _tally(c, delay, group, key, length)
        metrics.append(_summarize(c, delay, str(first) if first == last else f"{first}–{last}"))
    return metrics
