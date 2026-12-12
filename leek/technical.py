"""Causal daily-bar indicators and chart descriptions. See docs/technical.md."""

from collections import deque
from math import fsum, sqrt
from typing import NamedTuple


class _Point(NamedTuple):
    index: int
    kind: str
    price: float


def _mean(values):
    # Keep a flat series exactly flat even for tiny or non-integer quotes.
    base = values[0]
    return base + fsum(value - base for value in values) / len(values)


def _pivots(highs, lows):
    """Report the middle bar of a *finished* 5-bar window, never backfill it."""
    if len(highs) < 5:
        return None, None
    h, low = highs[-3], lows[-3]
    peak = h >= max(highs[-5:-3]) and h > max(highs[-2:])
    trough = low <= min(lows[-5:-3]) and low < min(lows[-2:])
    return h if peak else None, low if trough else None


def _record_turn(turns, point):
    # A fresh extreme of the same kind refines the unfinished leg.
    if not turns or turns[-1].kind != point.kind:
        turns.append(point)
    elif (point.kind == "H" and point.price >= turns[-1].price) or (
        point.kind == "L" and point.price <= turns[-1].price
    ):
        turns[-1] = point


def _structure(turns, close, atr):
    """Describe alternating highs/lows, including the state of a neckline."""
    tolerance = max(0.003 * close, 0.5 * (atr or 0))
    if len(turns) >= 3:
        left, neck, right = turns[-3], turns[-2], turns[-1]
        if right.index - left.index >= 4 and abs(right.price - left.price) <= tolerance:
            top, bottom = max(left.price, right.price), min(left.price, right.price)
            if right.kind == "H" and bottom - neck.price >= 2 * tolerance and close <= top:
                return "双顶跌破颈线" if close < neck.price else "双顶雏形"
            if right.kind == "L" and neck.price - top >= 2 * tolerance and close >= bottom:
                return "双底突破颈线" if close > neck.price else "双底雏形"
    if len(turns) < 4:
        return "拐点不足"

    a, b, c, d = turns[-4], turns[-3], turns[-2], turns[-1]
    dh, dl = c.price - a.price, d.price - b.price
    if c.kind == "L":
        dh, dl = dl, dh
    if dh > tolerance and dl > tolerance:
        return "高低点抬升"
    if dh < -tolerance and dl < -tolerance:
        return "高低点下移"
    if dh < -tolerance and dl > tolerance:
        return "高低点收敛"
    if dh > tolerance and dl < -tolerance:
        return "高低点扩张"
    return "区间震荡"


def _levels(pivots, close, prev_high, prev_low):
    """Nearest prior extremes on each side. A crossed level changes roles."""
    support = resistance = None
    candidates = [(p.kind, p.price) for p in pivots]
    if prev_high is not None:
        candidates.extend([("H", prev_high), ("L", prev_low)])
    for kind, price in candidates:
        if price < close or (price == close and kind == "L"):
            if support is None or price > support:
                support = price
        elif resistance is None or price < resistance:
            resistance = price
    return support, resistance


def _breakout(high, low, close, prev_high, prev_low):
    if prev_high is None:
        return None
    if close > prev_high:
        return "突破前20日高点"
    if close < prev_low:
        return "跌破前20日低点"
    if high > prev_high and low < prev_low:
        return "日内穿越区间两端"
    if high > prev_high:
        return "冲高回落"
    if low < prev_low:
        return "探低回升"
    return None


def _candle(bar, prev, atr):
    o, h, low, c = (bar[k] for k in ("open", "high", "low", "close"))
    span, body = h - low, abs(c - o)
    if span == 0:
        return "一字线"
    if body <= 0.1 * span:
        return "十字星"
    if prev:
        po, pc = prev["open"], prev["close"]
        if pc < po and o <= pc and c >= po and body > po - pc:
            return "阳包阴"
        if pc > po and o >= pc and c <= po and body > pc - po:
            return "阴包阳"
    upper, lower = h - max(c, o), min(c, o) - low
    if lower >= 2 * body and upper <= 0.15 * span:
        return "长下影线"
    if upper >= 2 * body and lower <= 0.15 * span:
        return "长上影线"
    if prev and h < prev["high"] and low > prev["low"]:
        return "内包线"
    if atr is not None and body >= atr and body >= 0.75 * span:
        return "长阳线" if c > o else "长阴线"
    return "阳线" if c > o else "阴线"


def _trend(close, ma5, ma10, ma20, previous_ma20):
    if previous_ma20 is None:
        return "样本不足"
    if close > ma20 and ma5 > ma10 > ma20 > previous_ma20:
        return "上升趋势"
    if close < ma20 and ma5 < ma10 < ma20 < previous_ma20:
        return "下降趋势"
    return "震荡整理"


def series(bars: list[dict]) -> list[dict]:
    """One result per ascending, positive OHLC bar. Returns are fractional."""
    rows = []
    highs, lows, closes, volumes = [], [], [], []
    turns, pivots = deque(), deque()
    fast = slow = dea = 0.0
    gain = loss = tr_sum = 0.0
    atr = rsi = None

    for i, bar in enumerate(bars):
        high, low, close = (bar[k] for k in ("high", "low", "close"))
        previous = closes[-1] if i else close
        prev_high = max(highs[-20:]) if i >= 20 else None
        prev_low = min(lows[-20:]) if i >= 20 else None
        prev_volume = fsum(volumes[-20:]) / 20 if i >= 20 else None
        highs.append(high)
        lows.append(low)
        closes.append(close)
        volumes.append(bar["volume"])
        row = {f"ret{n}": close / closes[-1 - n] - 1 if i >= n else None for n in (1, 3, 5, 10, 20, 60)}
        for n in (5, 10, 20, 60):
            row[f"ma{n}"] = _mean(closes[-n:]) if i + 1 >= n else None

        mid = row["ma20"]
        upper = lower = width = pos20 = draw20 = None
        if mid is not None:
            deviation = sqrt(fsum((v - mid) ** 2 for v in closes[-20:]) / 20)
            upper, lower = mid + 2 * deviation, mid - 2 * deviation
            width = 4 * deviation / mid
            top, bottom = max(highs[-20:]), min(lows[-20:])
            pos20 = (close - bottom) / (top - bottom) if top > bottom else None
            draw20 = close / top - 1

        if i == 0:
            fast = slow = close
        fast += (close - fast) * (2 / 13)
        slow += (close - slow) * (2 / 27)
        dif = fast - slow
        dea += (dif - dea) * (2 / 10)

        # Wilder seeds: 14 true ranges, but 14 changes need 15 closes.
        tr = max(high, previous) - min(low, previous)
        if i < 14:
            tr_sum += tr
            if i == 13:
                atr = tr_sum / 14
        else:
            atr = (13 * atr + tr) / 14
        up, down = max(close - previous, 0), max(previous - close, 0)
        if i <= 14:
            gain += up
            loss += down
            if i == 14:
                gain /= 14
                loss /= 14
        else:
            gain = (13 * gain + up) / 14
            loss = (13 * loss + down) / 14
        if i >= 14:
            rsi = 100 * (gain / (gain + loss)) if gain + loss else 50.0

        peak, trough = _pivots(highs, lows)
        for history in (pivots, turns):
            while history and i - history[0].index >= 60:
                history.popleft()
        for kind, price in (("H", peak), ("L", trough)):
            if price is not None:
                point = _Point(i - 2, kind, price)
                pivots.append(point)
                # An outside bar may mark both. Its intraday order is unknown.
                if peak is None or trough is None:
                    _record_turn(turns, point)
        support, resistance = _levels(pivots, close, prev_high, prev_low)
        structure = _structure(turns, close, atr)
        breakout = _breakout(high, low, close, prev_high, prev_low)
        candle = _candle(bar, bars[i - 1] if i else None, atr)
        trend = _trend(close, row["ma5"], row["ma10"], mid, rows[-5]["ma20"] if i >= 5 else None)
        pattern = " · ".join(part for part in (structure, breakout, candle) if part)
        row.update(
            boll_up=upper,
            boll_mid=mid,
            boll_low=lower,
            width=width,
            dif=dif,
            dea=dea,
            macd=2 * (dif - dea),
            rsi=rsi,
            atr=atr,
            atr_pct=atr / close if atr is not None else None,
            vol_ratio=bar["volume"] / prev_volume if prev_volume else None,
            pos20=pos20,
            draw20=draw20,
            up5=sum(closes[j] > closes[j - 1] for j in range(i - 4, i + 1)) if i >= 5 else None,
            range5=max(highs[-5:]) / min(lows[-5:]) - 1 if i >= 4 else None,
            prev20_high=prev_high,
            prev20_low=prev_low,
            pivot_high=peak,
            pivot_low=trough,
            support=support,
            resistance=resistance,
            trend=trend,
            structure=structure,
            breakout=breakout,
            candle=candle,
            pattern=pattern,
        )
        rows.append(row)
    return rows


def latest(bars: list[dict]) -> dict:
    """Indicators at the last provided bar, or an empty mapping for no bars."""
    return series(bars)[-1] if bars else {}
