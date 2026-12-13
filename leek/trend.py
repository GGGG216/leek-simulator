"""Read a price tape in close order. No targets, narrative labels or future bars."""

from __future__ import annotations

from datetime import date, timedelta
from math import fsum

from .technical import series as indicators

NAMES = {1: "up", 0: "flat", -1: "down"}
LABELS = {1: "上行确认", 0: "区间震荡", -1: "下行确认"}


def _sign(x):
    return (x > 0) - (x < 0)


class Weeks:
    """Monday-based. Finish a holiday-shortened week only after observing the next week."""

    def __init__(self, symbol):
        self.crypto = symbol in ("BTC", "PEPE")
        self.start = None
        self.current = []
        self.closed = []
        self.run = 0
        self.previous = None

    def _finish(self):
        bars = self.current
        self.current = []
        if not bars:
            return
        # Never interpret a partial first week, a missing crypto session or a
        # nearly empty exchange week as a fully observed weekly candle.
        if (self.crypto and len(bars) != 7) or (not self.crypto and len(bars) < 3):
            self.run = 0
            return
        if self.previous != self.start - timedelta(days=7):
            self.run = 0
        self.previous = self.start
        o, c = bars[0]["open"], bars[-1]["close"]
        direction = _sign(c - o)
        self.run = direction + (self.run if direction * self.run > 0 else 0)
        self.closed.append(
            dict(
                date=bars[-1]["date"],
                open=o,
                high=max(b["high"] for b in bars),
                low=min(b["low"] for b in bars),
                close=c,
            )
        )

    def add(self, b):
        d = date.fromisoformat(b["date"])
        start = d - timedelta(days=d.weekday())
        if self.start != start:
            self._finish()
            if self.previous != start - timedelta(days=7):
                self.run = 0
            self.start = start
        self.current.append(b)
        if d.weekday() == (6 if self.crypto else 4):
            self._finish()
        return self.run


def weekly(symbol, bars):
    weeks = Weeks(symbol)
    for b in bars:
        if b["complete"]:
            weeks.add(b)
    return weeks.closed


def _blocks(bars, i):
    new, old = bars[i - 4 : i + 1], bars[i - 9 : i - 4]
    high = _sign(max(b["high"] for b in new) - max(b["high"] for b in old))
    low = _sign(min(b["low"] for b in new) - min(b["low"] for b in old))
    return high if high == low else 0


def series(symbol, bars):
    """One record per *closed* session. Ignore precomputed input features."""
    closed = [b for b in bars if b["complete"]]
    if any(a["date"] >= b["date"] for a, b in zip(closed, closed[1:])):
        raise ValueError("日线日期乱序或重复")
    rows = indicators(closed)
    weeks = Weeks(symbol)
    out = []
    direction = prior = opposed = dormant = duration = 0
    recent_impulse = impulse_i = midpoint = 0
    alert = boundary = expires = 0
    closes = []
    for i, (b, x) in enumerate(zip(closed, rows)):
        c = b["close"]
        closes.append(c)
        run = weeks.add(b)
        atr = x["atr"] or 0
        state = dict(
            date=b["date"],
            label="预热中",
            direction="flat",
            weeksUp=max(0, run),
            weeksDown=max(0, -run),
            atr=atr,
            ready=i >= 24 and atr > 0,
            ret5=None if i < 5 else round(100 * x["ret5"], 2),
            ret20=None if i < 20 else round(100 * x["ret20"], 2),
            detail="需要 25 根已收盘日线及有效波动幅度。",
            duration=0,
            efficiency=None,
            watch="flat",
            baseline="flat",
            tactical="flat",
            consolidating=False,
            alert="flat",
            fast="flat",
            alertStart=False,
            alertDetail="",
        )
        out.append(state)
        if not state["ready"]:
            continue
        dev = (c - x["ma20"]) / atr
        tilt = _sign(x["ma20"] - rows[i - 5]["ma20"])
        move = (c - closes[-11]) / atr
        path = fsum(abs(closes[j] - closes[j - 1]) for j in range(i - 9, i + 1))
        efficiency = abs(c - closes[-11]) / path if path else 0
        blocks = _blocks(closed, i)
        breakout = int(c > x["prev20_high"]) - int(c < x["prev20_low"])
        supports = [
            (blocks, "高低点同步" + ("抬升" if blocks > 0 else "下移")),
            (_sign(move) if abs(move) >= 1.6 and efficiency >= 0.28 else 0, "十日单边位移"),
            (breakout, "突破前二十日高点" if breakout > 0 else "跌破前二十日低点"),
            (_sign(run) if abs(run) >= 2 else 0, f"周线连{'阳' if run > 0 else '阴'} {abs(run)} 根"),
        ]
        side = _sign(dev)
        reasons = [text for sign, text in supports if sign and sign == side]
        candidate = side if abs(dev) >= 0.35 and side == tilt and reasons else 0
        confirmed = candidate and (candidate == prior or candidate == breakout)
        old = direction
        opposed = opposed + 1 if direction * dev < -0.5 else 0
        dormant = dormant + 1 if direction and candidate != direction else 0
        if confirmed:
            direction = candidate
        elif opposed >= 2 or dormant >= 6:
            direction = 0
        if old != direction:
            duration = dormant = opposed = 0
        duration += 1
        prior = candidate
        short = (c - closes[-6]) / atr
        swing = (c - closes[-4]) / atr
        prior_five = closed[i - 5 : i]
        top = max(x["high"] for x in prior_five)
        bottom = min(x["low"] for x in prior_five)
        burst = 1 if c > top and swing >= 1 else -1 if c < bottom and swing <= -1 else 0
        if alert and (i > expires or (c - boundary) * alert <= 0):
            alert = 0
        if burst:
            state["alertStart"] = alert != burst
            alert, expires, boundary = burst, i + 2, top if burst > 0 else bottom
        if alert:
            action = "突破" if alert > 0 else "跌破"
            state["alertDetail"] = (
                f"短线{action}前五日{'高点' if alert > 0 else '低点'} {boundary:.6g}，收回边界或三根后解除。"
            )
        state.update(alert=NAMES[alert], fast=NAMES[alert or direction])
        if abs(short) >= 1.5:
            recent_impulse = _sign(short)
            impulse_i = i
            midpoint = (c + closes[-6]) / 2
        elif recent_impulse and i - impulse_i > 20:
            recent_impulse = 0
        label = LABELS[direction]
        if direction:
            if short * direction >= 2.5 and breakout == direction:
                label = "上行加速" if direction > 0 else "下行加速"
            elif swing * direction <= -1:
                label = "上行中回撤" if direction > 0 else "下行中反弹"
            elif not candidate or candidate != direction:
                label = "上行放缓" if direction > 0 else "下行放缓"
        elif candidate or breakout:
            label = "上行待确认" if (candidate or breakout) > 0 else "下行待确认"
        elif abs(swing) >= 1:
            label = "短线反弹" if swing > 0 else "短线回落"
        tight = (
            max(closes[-5:]) - min(closes[-5:]) <= 1.5 * atr
            and (efficiency <= 0.25 or abs(short) < 0.75)
            and not breakout
            and not burst
        )
        if tight and not (direction != old and direction):
            if recent_impulse and recent_impulse * (c - midpoint) >= 0 and i > impulse_i:
                label = "上涨后整理" if recent_impulse > 0 else "下跌后整理"
            else:
                label = "窄幅整理"
            state["consolidating"] = True
        ma = "上方" if dev > 0 else "下方" if dev < 0 else "附近"
        slope = {1: "上扬", -1: "下弯", 0: "走平"}[tilt]
        detail = f"收于 MA20 {ma} {abs(dev):.2f} ATR，均线{slope}。"
        if reasons:
            detail += "、".join(reasons) + "。"
        if state["consolidating"]:
            detail += f"近五根收盘价跨度为 {(max(closes[-5:]) - min(closes[-5:])) / atr:.2f} ATR。"
        elif direction and candidate != direction:
            detail += "短期证据减弱，尚未确认反转。"
        state.update(
            direction=NAMES[direction],
            label=label,
            watch=NAMES[candidate or breakout],
            baseline=NAMES[side],
            tactical="flat" if state["consolidating"] else NAMES[direction],
            efficiency=round(efficiency, 4),
            duration=duration,
            detail=detail,
        )
    return out


def latest(symbol, bars):
    rows = series(symbol, bars)
    return rows[-1] if rows and rows[-1]["ready"] else None


def contextualize(point, signal):
    """Attach price context without suppressing or promoting a crowd observation."""
    if not point:
        return None
    state = signal.get("crowd", {})
    grade = state.get("grade", {})
    side = {"short": "down", "long": "up"}.get(signal["direction"])
    text = []
    if side and point["direction"] != "flat":
        if side != point["direction"]:
            text.append("共振方向与中期趋势相反，尚未确认反转。")
        else:
            text.append("共振与中期方向一致，两者使用了同一段行情。")
    if signal.get("phase") == "无人问津" and grade.get("removed"):
        text.append(
            f"其中 {grade['removed']} 人仍在移除期，当前窗口 {state.get('lost', 0)} 人自述淡出。持续移除只算同一份证据。"
        )
    return dict(point, liveNote="".join(text))
