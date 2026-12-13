"""Behavior-only fear and withdrawal, distinct from an unwillingness to chase."""

from __future__ import annotations

from . import graded
from .flow import MIN_ROOM, action, sign
from .model import DAY

FEAR, GRIND, LOST = "极端恐惧", "上涨后磨盘", "无人问津"


def post_rally(rows):
    """Only closed or already observed bars. Exclude the most recent three from the impulse."""
    if not rows:
        return False
    now = rows[-1]
    if now.get("ret5") is None or abs(now["ret5"]) > 1.5 * max(0.004, now.get("atr_pct") or 0.02):
        return False
    tail = rows[-60:]
    for i in range(5, len(tail) - 3):
        x = tail[i]
        if x.get("atr_pct") and x.get("ret5", 0) >= 1.5 * max(0.004, x["atr_pct"]):
            if now["close"] >= (x["close"] + tail[i - 5]["close"]) / 2:
                return True
    return False


def proxy(p, d):
    """Conservative reason mapping for the local policy. No inference from missing articles."""
    bias = d["bias"]
    out = bias == "冷淡" and p["archetype"] == "herd" and "换个自选" in d["text"]
    fearful = bias == "恐慌" and d["mood"] != "兴奋"
    pullback = bias == "踏空" and p["archetype"] == "hesitant"
    return dict(
        d,
        attention="淡出" if out else "关注",
        confidence="低" if fearful else "高" if bias in ("抄底", "追涨") else "中",
        barrier="兴趣消退" if out else "担心再跌" if fearful else "等回调" if pullback else "其他",
    )


def explore(v, x):
    """Exploratory rule labels only, after execution. Never alter account or model prompts."""
    if sign(v["delta"]) or v.get("constraint") or v["attention"] == "淡出":
        return v
    style = v["archetype"]
    if v["barrier"] != "其他" or v["bias"] in ("抄底", "追涨"):
        return v
    atr = max(0.004, x.get("atr_pct") or 0.02)
    quiet = (
        x.get("vol_ratio") is not None
        and x["vol_ratio"] < 0.75
        and x.get("ret5") is not None
        and abs(x["ret5"]) < atr
    )
    # A short-horizon scanner rotates away from a flat, low-volume market.
    if quiet and abs(v["before"]) < 0.002 and style in ("technical", "chase", "panic", "hesitant"):
        return dict(v, attention="淡出", barrier="兴趣消退")
    # Risk-averse flat accounts near the range high and technicians waiting for
    # another test of support are plausible non-chasers, even without a 踏空 tag.
    high = (x.get("pos20") or 0) > 0.78
    if (
        style == "panic"
        and v["bias"] == "踏空"
        or style == "technical"
        and high
        and v["bias"] == "中性"
        and abs(v["before"]) < 0.002
    ):
        return dict(v, barrier="等回调")
    return v


def style_count(votes):
    return len({v["archetype"] for v in votes if v.get("archetype")})


def measure(votes, ts, *, rally=False, window=DAY, details=False, stale=False, removed=(), roster=None):
    latest = {}
    for v in votes:
        if 0 <= ts - v["ts"] <= window and (v["id"] not in latest or latest[v["id"]]["ts"] <= v["ts"]):
            latest[v["id"]] = v
    group = [
        v
        for v in latest.values()
        if v.get("attention") in ("关注", "淡出")
        and v.get("confidence") in ("低", "中", "高")
        and v.get("barrier")
        and all(k in v for k in ("before", "delta", "longDelta", "headroom"))
        and v.get("modelStatus") not in ("error", "refusal", "backoff", "quota")
    ]
    n = len(group)
    lost = [v for v in group if v["attention"] == "淡出"]
    waiting = [
        v
        for v in group
        if v["attention"] == "关注"
        and not sign(v["delta"])
        and v["headroom"] >= MIN_ROOM - 1e-12
        and not v.get("constraint")
        and v["barrier"] not in ("资金不足", "兴趣消退")
        and v.get("brake") != "额度不足"
    ]
    buyers = [v for v in group if sign(v["longDelta"]) > 0]
    small = [v for v in buyers if v["longDelta"] <= 0.05 + 1e-12]
    missed = [v for v in waiting if v["barrier"] == "等回调"]
    low = [
        v
        for v in waiting
        if v["barrier"] != "等回调" and (v["confidence"] == "低" or v["barrier"] == "担心再跌")
    ]
    waiting_n, low_n, missed_n, buyers_n = len(waiting), len(low), len(missed), len(buyers)
    low_ok = low_n >= 3 and 2 * low_n >= waiting_n and style_count(low) >= 2
    size_ok = 0 < buyers_n == len(small) and 3 * buyers_n <= n
    fear = low_ok and size_ok
    grind = missed_n >= 3 and 3 * missed_n >= waiting_n and style_count(missed) >= 2 and rally
    phase = "未共振"
    if stale:
        phase, why = "样本不足", "行情失效，暂停阶段识别。"
    elif n < 8:
        phase, why = "样本不足", "有效关注状态与成交记录不足 8 人。"
    elif 2 * len(lost) > n and style_count(lost) >= 2:
        phase, why = LOST, "超过半数主动淡出，涉及至少两种风格。"
    elif 2 * waiting_n <= n:
        why = "仍关注、有余力且主动观望者未过半。"
    elif fear and grind and low_n == missed_n:
        why = "担心再跌与等回调的人数相同，动机不明。"
    elif fear and (not grind or low_n > missed_n):
        phase, why = FEAR, "多数仍在看，观望者中至少一半缺乏信心，少数人小额加仓。"
    elif grind:
        phase, why = GRIND, "先有上涨，近期价格反复，多种风格的观望者在等回调。"
    elif low_ok and not size_ok:
        why = (
            "信心偏低，但没有新增多仓。" if not buyers_n else "买入人数或新增多仓规模超出少量试探标准。"
        )
    elif missed_n >= 3 and not rally:
        why = "有人等回调，缺少前期上涨并在高位整理的证据。"
    else:
        why = "观望动机分散，低信心、等回调或跨风格人数未达标。"
    engines = {v.get("engine", "rules") for v in group}
    result = dict(
        phase=phase,
        sample=n,
        waiting=waiting_n,
        buyers=buyers_n,
        small=len(small),
        low=low_n,
        missed=missed_n,
        lost=len(lost),
        rally=rally,
        reason=why,
        excluded=len(votes) - n,
        engine=next(iter(engines)) if len(engines) == 1 else "mixed" if engines else "rules",
        styleCounts=dict(low=style_count(low), missed=style_count(missed), lost=style_count(lost)),
        styles=style_count({FEAR: low, GRIND: missed, LOST: lost}.get(phase, [])),
    )
    result["grade"] = graded.evaluate(result, group, stale=stale, removed=removed, roster=roster)
    if details:
        result["rows"] = [
            dict(
                {
                    k: v.get(k)
                    for k in (
                        "id",
                        "attention",
                        "confidence",
                        "barrier",
                        "longDelta",
                        "text",
                        "constraint",
                        "before",
                        "delta",
                        "bias",
                        "archetype",
                    )
                },
                fill=action(v),
                waiting=v in waiting,
            )
            for v in group
        ]
    return result
