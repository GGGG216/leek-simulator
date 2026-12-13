"""Causal 40-session regimes. Each start is an observation, never a trading instruction."""

from __future__ import annotations

from collections import deque
from datetime import date
from math import fsum

from . import trend

WINDOW = 40
FLAT = "flat"


def series(symbol, bars, *, readings=None):
    """Produce one immutable record per completed bar. Only preceding rows are used."""
    tape = [b for b in bars if b["complete"]]
    prices = [b["close"] for b in tape]
    if any(a["date"] >= b["date"] for a, b in zip(tape, tape[1:])):
        raise ValueError("日线日期乱序或重复")
    if readings is None:
        readings = trend.series(symbol, tape)
    direction = prior = weak = opposed = 0
    active_days = streak = 0
    event_day = None
    event_index = -WINDOW
    event_direction = 0
    rolling = deque()
    out = []
    means = []
    for i, (b, p) in enumerate(zip(tape, readings, strict=True)):
        on = b["date"]
        if p["date"] != on:
            raise ValueError("行情和技术数据错位")
        ordinal = date.fromisoformat(on).toordinal()
        while rolling and rolling[0] <= ordinal - 365:
            rolling.popleft()
        c = prices[i]
        atr = p["atr"]
        means.append(fsum(prices[max(0, i + 1 - WINDOW) : i + 1]) / min(WINDOW, i + 1))
        ready = i >= WINDOW + 4 and p["ready"] and atr > 0
        point = dict(
            date=on,
            ready=ready,
            direction=FLAT,
            started=False,
            resumed=False,
            ended=False,
            eventDate=None,
            duration=0,
            activeDays=0,
            count365=len(rolling),
            medium=p["direction"],
            baseline=p["baseline"],
            atr=atr,
            label="预热中",
            candidate=FLAT,
            detail="需要 45 根收盘日线和有效的 ATR。",
        )
        out.append(point)
        if not ready:
            continue
        block = tape[i - 39 : i + 1]
        high = max(x["high"] for x in block)
        low = min(x["low"] for x in block)
        rank = (c - low) / (high - low) if high > low else 0.5
        slope = (means[i] - means[i - 5]) / atr
        dev = (c - means[i]) / atr
        move10 = (c - prices[i - 10]) / atr
        move40 = (c - prices[i - 40]) / atr
        which = 1 if rank >= 0.8 else -1 if rank <= 0.2 else 0
        support = (
            which
            and p["direction"] == trend.NAMES[which]
            and (which * dev >= 1 and which * slope > 0 and (which * move40 >= 3 or which * move10 >= 2))
        )
        candidate = which if support else 0
        extreme = c > max(x["high"] for x in tape[i - 40 : i]) or c < min(
            x["low"] for x in tape[i - 40 : i]
        )
        confirmed = candidate if candidate and (candidate == prior or extreme) else 0
        prior = candidate
        before = direction
        opposed = opposed + 1 if dev * direction < -0.5 else 0
        weak = (
            weak + 1
            if direction and (dev * direction < 0.25 or p["direction"] != trend.NAMES[direction])
            else 0
        )
        if confirmed:
            direction = confirmed
        elif opposed >= 2 or weak >= 8:
            direction = 0
        if before != direction:
            point["ended"] = bool(before)
            streak = weak = opposed = 0
            if direction:
                if direction == event_direction and i - event_index < WINDOW:
                    point["resumed"] = True
                else:
                    event_direction = direction
                    event_day = on
                    event_index = i
                    rolling.append(ordinal)
                    active_days = 0
                    point["started"] = True
        if direction:
            active_days += 1
            streak += 1
        side = "上行" if direction == 1 else "下行"
        if not direction:
            label = (
                "上行待确认"
                if candidate == 1
                else "下行待确认"
                if candidate
                else "趋势解除"
                if before
                else "未定向"
            )
        elif point["started"]:
            label = side + "启动"
        elif point["resumed"]:
            label = side + "恢复"
        else:
            label = side + ("暂歇" if weak else "延续")
        detail = f"收盘位于近 40 根区间的 {rank:.0%}，偏离 MA40 {dev:+.2f} ATR。均线五日变化 {slope:+.2f} ATR，十日位移 {move10:+.2f} ATR。"
        if point["started"]:
            detail += "收盘越过此前 40 根边界。" if extreme else "连续两日满足确认条件。"
        if point["resumed"]:
            detail += "同方向 40 根内恢复，沿用原事件。"
        point.update(
            direction=trend.NAMES[direction],
            eventDate=event_day if direction else None,
            activeDays=active_days if direction else 0,
            duration=streak,
            count365=len(rolling),
            label=label,
            candidate=trend.NAMES[candidate],
            detail=detail,
            rank=round(rank * 100, 1),
            ma40=means[i],
            ret40=round((c / prices[i - 40] - 1) * 100, 2),
            move40=round(move40, 2),
            move10=round(move10, 2),
            slope=round(slope, 2),
        )
    return out


def latest(symbol, bars, *, readings=None):
    rows = series(symbol, bars, readings=readings)
    if not rows:
        return None
    starts = [dict(date=r["date"], direction=r["direction"]) for r in rows if r["started"]]
    days = (date.fromisoformat(rows[-1]["date"]) - date.fromisoformat(rows[0]["date"])).days
    return dict(rows[-1], recent=starts[-10:][::-1], historyDays=days + 1)
