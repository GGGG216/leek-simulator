"""Offline, retrospective audit. No signal code reads this module or its labels."""

from __future__ import annotations

import argparse
import hashlib
import json
from bisect import bisect_right
from collections import Counter
from datetime import date
from itertools import groupby
from math import fsum, sqrt
from statistics import median

from . import major
from .model import ASSETS, ROOT

FIRST = "2018-01-01"
LENGTH = 40
METHODS = {"major": "direction", "medium": "medium", "baseline": "baseline"}
CASES = (
    ("BTC", "九周连阴", "2026-10-05", "2026-12-06", "down"),
    ("0100.HK", "MiniMax 低位反弹", "2026-11-21", "2026-12-11", "up"),
    ("SOXX", "半导体回落", "2026-10-01", "2026-10-30", "down"),
)


def _merge(*batches):
    """Overlapping snapshots must agree. Only completed bars can replace a missing date."""
    by_day = {}
    for batch in batches:
        for bar in batch:
            if not bar["complete"]:
                continue
            day = bar["date"]
            previous = by_day.get(day)
            if previous and any(
                previous[k] != bar[k] for k in ("open", "high", "low", "close", "volume")
            ):
                raise ValueError(f"{day} 重叠行情不一致")
            by_day[day] = bar
    return [by_day[d] for d in sorted(by_day)]


def _load(folder, symbol):
    batches, hashes = [], {}
    for part in ("early", "bars"):
        if part == "early" and symbol in ("PEPE", "0100.HK"):
            continue
        path = folder / "trend" / part / f"{symbol}.json"
        raw = path.read_bytes()
        batches.append(json.loads(raw))
        hashes[part] = hashlib.sha256(raw).hexdigest()
    bars = _merge(*batches)
    readings = major.series(symbol, bars)
    rows = []
    for b, r in zip(bars, readings, strict=True):
        if b["date"] != r["date"] or (r["ready"] and not r["atr"] > 0):
            raise ValueError(f"{symbol} 价格与信号错位或 ATR 无效")
        rows.append(dict(r, close=b["close"]))
    duplicates = sum(b["complete"] for batch in batches for b in batch) - len(bars)
    return rows, dict(sha256=hashes, duplicates=duplicates, first=bars[0]["date"], last=bars[-1]["date"])


def _started(key, row, prior):
    if not row["ready"] or row[key] == "flat":
        return False
    if key == "direction":
        return row["started"]
    return prior is None or prior[key] != row[key]


def _outcome(rows, i, side):
    # A partial horizon remains excluded even when a threshold was already reached.
    if i + LENGTH >= len(rows):
        return "excluded"
    start = rows[i]
    threshold = 3 * start["atr"]
    sign = 1 if side == "up" else -1
    for row in rows[i + 1 : i + LENGTH + 1]:
        move = sign * (row["close"] - start["close"])
        if move >= threshold:
            return "follow"
        if move <= -threshold:
            return "reverse"
    return "pending"


def events(symbol, rows, key="direction"):
    """Follow starts through year boundaries. A recovery can extend an existing event."""
    result = []
    current = None
    for i, row in enumerate(rows):
        side = row[key]
        if not row["ready"] or side == "flat":
            continue
        if _started(key, row, rows[i - 1] if i else None):
            current = dict(
                symbol=symbol,
                date=row["date"],
                direction=side,
                duration=0,
                resumptions=0,
                outcome=_outcome(rows, i, side),
            )
            if row["date"] >= FIRST:
                result.append(current)
        if current is None:  # The control may already be active during warmup.
            continue
        current.update(end=row["date"], ongoing=i == len(rows) - 1)
        current["duration"] += 1
        if key == "direction":
            current["resumptions"] += int(row["resumed"])
            if (current["date"], current["duration"]) != (row["eventDate"], row["activeDays"]):
                raise ValueError(f"{symbol} {row['date']} 主趋势事件归属或持续期不一致")
    return result


def _peak(starts, year=None):
    """Maximum starts in (t - 365 days, t], including ties and the prior year's carry."""
    days = sorted(date.fromisoformat(e["date"]).toordinal() for e in starts)
    ends = days
    if year is not None:
        jan = date(year, 1, 1).toordinal()
        ends = [jan] + [d for d in days if jan < d < date(year + 1, 1, 1).toordinal()]
    count, end = max(
        ((bisect_right(days, d) - bisect_right(days, d - 365), -d) for d in ends),
        default=(0, 0),
    )
    return dict(max365=count, max365End=str(date.fromordinal(-end)) if count else None)


def _blocks(rows, offset, *, choppy=False):
    """Same 40-close definition as trend_eval, anchored anew in each calendar year."""
    for year, group in groupby(range(len(rows)), key=lambda i: rows[i]["date"][:4]):
        if year < FIRST[:4]:
            continue
        indices = list(group)
        for i in range(indices[0] + offset, indices[-1] - LENGTH + 2, LENGTH):
            block = rows[i : i + LENGTH]
            if i == 0 or not rows[i - 1]["ready"] or not all(x["ready"] for x in block):
                continue
            prior = rows[i - 1]
            path = [prior["close"]] + [x["close"] for x in block]
            net = path[-1] - path[0]
            distance = fsum(abs(b - a) for a, b in zip(path, path[1:]))
            unit = prior["atr"] * sqrt(LENGTH / 20)
            side = None
            if abs(net) >= 3 * unit and (abs(net) < 0.4 * distance) == choppy:
                side = "up" if net > 0 else "down"
            elif not choppy and abs(net) <= unit and abs(net) <= 0.2 * distance:
                side = "flat"
            yield prior, block, side


def _windows(blocks, key):
    counts, lags = Counter(), []
    for prior, block, side in blocks:
        counts["blocks"] += 1
        if side is None:
            continue
        if side == "flat":
            counts["rangeBlocks"] += 1
            counts["rangeDays"] += sum(x[key] != "flat" for x in block)
            continue
        counts["windows"] += 1
        counts[side + "Windows"] += 1
        matches = [j for j, x in enumerate(block) if x[key] == side]
        counts["sameDays"] += len(matches)
        if not matches:
            counts["missed"] += 1
            counts[side + "Missed"] += 1
            continue
        counts["detected"] += 1
        counts["majority"] += int(len(matches) > LENGTH // 2)
        lags.append(matches[0])
        if matches[0] < LENGTH // 2:
            counts["early"] += 1
            counts[side + "Early"] += 1
            counts["earlyStarts"] += int(
                any(
                    j < LENGTH // 2 and _started(key, block[j], block[j - 1] if j else prior)
                    for j in matches
                )
            )
    fields = (
        "blocks windows upWindows downWindows upEarly downEarly upMissed downMissed "
        "detected early earlyStarts majority missed sameDays rangeBlocks rangeDays"
    )
    return dict(lag=median(lags) if lags else None, **{k: counts[k] for k in fields.split()})


def _summary(starts, blocks, year=None):
    panel = {}
    if year:
        blocks = [b for b in blocks if b[1][0]["date"].startswith(str(year))]
    for method, key in METHODS.items():
        all_events = starts[method]
        group = [e for e in all_events if year is None or e["date"].startswith(str(year))]
        results = Counter(e["outcome"] for e in group)
        n_up = sum(e["direction"] == "up" for e in group)
        panel[method] = dict(
            events=len(group),
            up=n_up,
            down=len(group) - n_up,
            medianDuration=median(e["duration"] for e in group) if group else None,
            **{k: results[k] for k in ("follow", "reverse", "pending", "excluded")},
            **_peak(all_events, year),
            **_windows(blocks, key),
        )
    return panel


def _case(rows, symbol, title, start, end, side):
    period = [r for r in rows if start <= r["date"] <= end]
    if not period:
        raise ValueError(f"缺少 {symbol} {title} 日线")
    prior = next(r for r in reversed(rows) if r["date"] < start)
    change = round(100 * (period[-1]["close"] / prior["close"] - 1), 2)
    methods = {}
    for method, key in METHODS.items():
        same = [r for r in period if r["ready"] and r[key] == side]
        methods[method] = dict(
            first=same[0]["date"] if same else None,
            days=len(same),
            last=period[-1][key],
            starts=[
                r["date"]
                for i, r in enumerate(period)
                if r[key] == side and _started(key, r, period[i - 1] if i else prior)
            ],
        )
    return dict(
        symbol=symbol,
        title=title,
        start=start,
        end=end,
        direction=side,
        change=change,
        bars=len(period),
        **methods,
    )


def evaluate(tapes):
    """Score frozen, chronologically ordered rows. SOXX is reserved for the examples."""
    pool = {s: rows for s, rows in tapes.items() if s != "SOXX"}
    starts = {method: [] for method in METHODS}
    by_symbol, blocks = {}, []
    for symbol, rows in pool.items():
        observed = [r for r in rows if r["date"] >= FIRST]
        eligible = [r["date"] for r in observed if r["ready"]]
        local = {m: events(symbol, rows, k) for m, k in METHODS.items()}
        local_blocks = list(_blocks(rows, 0))
        for m, ev in local.items():
            starts[m].extend(ev)
        blocks.extend(local_blocks)
        by_symbol[symbol] = dict(
            first=observed[0]["date"],
            last=observed[-1]["date"],
            bars=len(observed),
            firstReady=eligible[0] if eligible else None,
            sessions=len(eligible),
            recent=local["major"][-10:][::-1],
            **_summary(local, local_blocks),
        )

    first = min(x["first"] for x in by_symbol.values())
    asof = max(x["last"] for x in by_symbol.values())
    years = []
    for year in range(int(FIRST[:4]), int(asof[:4]) + 1):
        counts = {}
        for s, rows in pool.items():
            active = [r for r in rows if r["ready"] and r["date"].startswith(str(year))]
            counts[s] = sum(r["started"] for r in active) if active else None
        years.append(dict(year=year, counts=counts, **_summary(starts, blocks, year)))

    offsets = []
    for offset in (0, 10, 20, 30):
        shifted = blocks if not offset else [b for rows in pool.values() for b in _blocks(rows, offset)]
        offsets.append(dict(offset=offset, **{m: _windows(shifted, k) for m, k in METHODS.items()}))

    # Keep large but indirect moves separate from the fixed one-way definition.
    choppy = [b for rows in pool.values() for b in _blocks(rows, 0, choppy=True)]
    archive = sorted(starts["major"], key=lambda e: (e["date"], e["symbol"]), reverse=True)
    return dict(
        first=first,
        asof=asof,
        bars=sum(x["bars"] for x in by_symbol.values()),
        symbols=list(pool),
        summary=_summary(starts, blocks),
        years=years,
        bySymbol=by_symbol,
        recent=archive[:20],
        offsets=offsets,
        choppy={m: _windows(choppy, k) for m, k in METHODS.items()},
        events=archive,
    )


def run(folder):
    tapes, manifest = {}, {}
    for s in (*ASSETS, "SOXX"):
        tapes[s], manifest[s] = _load(folder, s)
    cases = [_case(tapes[c[0]], *c) for c in CASES]
    return dict(**evaluate(tapes), cases=cases, manifest=manifest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="离线重算主趋势事件与对照统计")
    parser.add_argument("--check", action="store_true", help="与已发布的 JSON 校验，不改写")
    args = parser.parse_args()
    report = run(ROOT / "data")
    path = ROOT / "docs/major-results.json"
    if args.check:
        if report != json.loads(path.read_text(encoding="utf8")):
            raise SystemExit("回放与已发布的统计不一致")
    else:
        path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf8"
        )
    for method, row in report["summary"].items():
        print(
            method,
            "启动",
            row["events"],
            "前半段",
            row["early"],
            "/",
            row["windows"],
            "顺向、反向、未决、尾部不足",
            *(row[k] for k in ("follow", "reverse", "pending", "excluded")),
        )
