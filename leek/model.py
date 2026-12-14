"""Paper accounts and decision inputs. All ts values are UTC epoch seconds."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PEOPLE = ROOT / "skills/people"
ASSETS = {
    "GOLD": ("黄金期货", "USD", "gold"),
    "BTC": ("比特币", "USDT", "crypto"),
    "3690.HK": ("美团", "HKD", "hk"),
    "0100.HK": ("MiniMax", "HKD", "hk"),
    "PEPE": ("佩佩币", "USDT", "crypto"),
    "MU": ("美光科技", "USD", "chips"),
    "QQQ": ("纳指 100 ETF", "USD", "us"),
    "AAPL": ("苹果", "USD", "us"),
    "KO": ("可口可乐", "USD", "us"),
}
SECTORS = {
    "crypto": "加密资产",
    "gold": "贵金属",
    "hk": "港股科技",
    "chips": "半导体",
    "us": "美股与消费",
}
PHASES = ("极端高潮", "阴跌", "极端恐惧", "上涨后磨盘", "无人问津")
MOODS = ("追涨", "抄底", "恐慌", "踏空", "冷淡", "中性")
DAY = 86400
FEE = 0.001


def people():
    return json.loads((PEOPLE / "index.json").read_text(encoding="utf8"))


def skill(pid):
    return (PEOPLE / pid / "SKILL.md").read_text(encoding="utf8")


def noise(*parts):
    raw = hashlib.sha256(str(parts).encode()).digest()
    return int.from_bytes(raw[:4], "big") / 2**32


def new_account(p, now, cycles=0):
    return dict(
        cash=p["capital"],
        lots={},
        history=[],
        last={},
        last_model={},
        started=now,
        cycles=cycles,
        next=now,
        updated=0,
        mood="平静",
        visits=0,
    )


def nav(a, prices):
    return a["cash"] + sum(lot["qty"] * prices.get(s, lot["entry"]) for s, lot in a["lots"].items())


def reset_if_due(p, a, prices, ts):
    equity = nav(a, prices)
    if ts - a["started"] >= 90 * DAY or equity <= 0.1 * p["capital"]:
        old = a["history"]
        statement = dict(
            ts=ts,
            before=round(equity, 2),
            reason="季度刷新" if ts - a["started"] >= 90 * DAY else "风险重置",
        )
        a.update(new_account(p, ts, a["cycles"] + 1), last_reset=statement)
        a["history"] = old


def weight(a, prices, s):
    return a["lots"].get(s, {}).get("qty", 0) * prices[s] / max(0.01, nav(a, prices))


def present(p, a, prices):
    equity = nav(a, prices)
    pos = []
    for s, lot in a["lots"].items():
        price = prices.get(s, lot["entry"])
        pos.append(
            dict(
                symbol=s,
                weight=lot["qty"] * price / max(0.01, equity),
                entry=lot["entry"],
                pnl=(price / lot["entry"] - 1) * (1 if lot["qty"] > 0 else -1),
            )
        )
    return dict(
        p,
        nav=round(equity, 2),
        pnl=equity / p["capital"] - 1,
        cash=round(a["cash"], 2),
        positions=pos,
        **{k: a.get(k) for k in ("updated", "next", "mood", "history", "cycles", "last_reset")},
    )


def execute(p, a, prices, s, decision, ts, engine="rules", schedule=True):
    """Signed target exposure, fully collateralized. Sells below zero represent shorts."""
    reset_if_due(p, a, prices, ts)
    equity, price = nav(a, prices), prices[s]
    target = decision["target"]
    if not all(map(math.isfinite, (target, equity, price))) or equity <= 0 or price <= 0:
        raise ValueError("非有限仓位或价格")
    old = a["lots"].get(s, {"qty": 0.0, "entry": price})
    qty = old["qty"]
    other = sum(abs(x["qty"] * prices.get(k, x["entry"])) for k, x in a["lots"].items() if k != s)
    remaining = max(0.0, p["risk"] * equity - other)
    before = qty * price / equity
    room = max(0.0, remaining / equity - abs(before))
    desired = min(remaining, max(-remaining, target * equity))
    # Reserve fees against the post-trade exposure cap.
    headroom = max(0.0, remaining - p["risk"] * FEE * abs(desired - qty * price) / (1 - p["risk"] * FEE))
    new = min(headroom, max(-headroom, desired)) / price
    if abs(new - qty) * price < 0.002 * equity and abs(qty) * price <= remaining and target != 0:
        new = qty
    if new * qty <= 0:
        basis = price
    elif abs(new) > abs(qty):
        basis = (abs(qty) * old["entry"] + abs(new - qty) * price) / abs(new)
    else:
        basis = old["entry"]
    trade = (new - qty) * price
    a["cash"] -= trade + abs(trade) * FEE
    if abs(new * price) < 1e-8:
        a["lots"].pop(s, None)
    else:
        a["lots"][s] = dict(qty=new, entry=basis, opened=ts if new * qty <= 0 else old["opened"])
    side = "buy" if trade > 1e-6 else "sell" if trade < -1e-6 else "hold"
    event = dict(
        symbol=s,
        ts=ts,
        action=side,
        price=price,
        weight=weight(a, prices, s),
        turnover=abs(trade),
        before=before,
        target=target,
        headroom=room,
        delta=trade / equity,
        longDelta=(max(0.0, new) - max(0.0, qty)) * price / equity,
        constraint=(
            "仓位上限"
            if abs(target - new * price / equity) > 1e-9 and abs(target * equity) > headroom + 1e-8
            else "最小调仓幅度"
            if abs(trade) < 1e-6 and abs(target - before) > 1e-9
            else None
        ),
        **{
            k: decision[k]
            for k in (
                "wish",
                "brake",
                "order",
                "size",
                "behavior",
                "modelStatus",
                "attention",
                "confidence",
                "barrier",
                "nextWatch",
            )
            if k in decision
        },
        mood=decision["mood"],
        bias=decision["bias"],
        text=decision["text"],
        plan=decision["plan"],
        engine=engine,
        cycle=a["cycles"],
    )
    a["history"] = [event] + a["history"][:39]
    a["last"][s] = event
    if engine == "deepseek":
        a.setdefault("last_model", {})[s] = event
    a["updated"] = ts
    a["mood"] = decision["mood"]
    if schedule:
        a["visits"] += 1
        a["next"] = ts + round(p["minutes"] * 60 * (0.82 + 0.36 * noise(p["id"], a["visits"], ts)))
    return event


def clip(x):
    return min(1.0, max(0.0, x))


def fallback(p, a, prices, s, x, ts, articles, *, discussion=None):
    """A deterministic, labelled proxy for warmup, offline sessions and quota limits."""
    w = weight(a, prices, s)
    ident = int(p["id"][1:])
    risk = p["risk"] * (0.2 + 0.19 * noise(p["id"], s))
    cat = p["archetype"]
    scale = max(x.get("atr_pct") or 0.02, 0.004)
    move = (x["ret3"] or 0) / scale
    week = (x["ret5"] or 0) / scale
    pos = x["pos20"] if x["pos20"] is not None else 0.5
    daily = (x["ret1"] or 0) / scale
    heat = math.log1p(sum(len(n["comments"]) for n in articles))
    attn = heat + (x["vol_ratio"] or 0)
    # Archived controls omit discussion. Missing live feeds never simulate loss of interest.
    social_ready = (
        discussion and discussion.get("authors", 0) >= 8 and discussion.get("classified", 0) >= 3
    )
    voice = {r["key"]: r.get("pct") or 0 for r in discussion["metrics"]} if social_ready else {}
    if social_ready:
        attn = max(attn, 1.9)
    eps = noise(p["id"], s, ts // DAY)
    bias, mood, target, phrase = "中性", "平静", w, "价格还没走到我想要的地方。"
    if cat == "chase":
        if ident == 19:
            if move < -0.65:
                target, bias, mood, phrase = -risk, "恐慌", "兴奋", "又见新低，这次我想跟着空一段。"
            else:
                target, phrase = 0, "反弹又把空头挤走了。"
        elif move > 0.7 + eps * 0.45 and daily > -0.25:
            target, bias, mood, phrase = risk, "追涨", "上头", "再等就只能看别人赚钱了。"
        elif move < -0.5:
            target, bias, mood, phrase = 0, "恐慌", "懊恼", "刚有点起色又砸了，我先走。"
    elif cat == "technical":
        weak = (x["rsi"] is not None and x["rsi"] < 40) or pos < 0.32
        if ident == 20:
            target = risk * 0.75 if (x["ma5"] or 0) > (x["ma20"] or 0) else -risk * 0.5
            bias, mood, phrase = (
                ("追涨", "笃定", "短线压过了月线，我跟上。")
                if target > 0
                else ("中性", "冷静", "短均线还压着，继续偏空。")
            )
        elif weak or (week < -0.35 and daily < 0.2):
            target, bias, mood, phrase = risk, "抄底", "自信", "离支撑不远，这里接一笔做反弹。"
        elif pos > 0.8:
            target, mood, phrase = 0, "谨慎", "快靠近上沿了，先把本拿出来。"
    elif cat == "panic":
        if daily < -0.48 or week < -0.9 or w < -0.02:
            target, bias, mood, phrase = 0, "恐慌", "害怕", "明天再跳一次我受不了，先空着。"
        elif pos > 0.78:
            target, bias, mood, phrase = 0, "踏空", "纠结", "利润得留得住，我不想再坐过山车。"
        else:
            target, phrase = risk * 0.35, "波动小一点我才睡得着。"
    elif cat == "hesitant":
        if pos > 0.63 or (x["ret20"] or 0) > scale * 1.5:
            target, bias, mood, phrase = w * 0.8, "踏空", "后悔", "早两天买多好，回到原价我再接。"
        elif move < -1.45:
            bias, mood, phrase = "恐慌", "畏缩", "快到提醒价了，又怕只是半山腰。"
        elif 0.32 < pos < 0.58 and daily > 0:
            target, mood, phrase = risk * 0.5, "试探", "回踩稳住了，先拿一点。"
    elif cat == "herd":
        if discussion is not None and voice.get("abandon", 0) >= 35 and week < 0.5:
            bias, mood, target, phrase = "冷淡", "无聊", 0, "好几个人都说不看了，我也换个自选。"
        elif discussion is not None and voice.get("fear", 0) >= 30 and week < 0:
            target, bias, mood, phrase = 0, "恐慌", "焦虑", "讨论里担心再跌的人不少，我还是先缓缓。"
        elif discussion is None and attn < 1.1 + eps * 0.65:
            bias, mood, target, phrase = "冷淡", "无聊", 0, "都没人聊了，我换个自选看。"
        elif week > 0.55 and (discussion is None or social_ready or heat >= 1):
            target, bias, mood, phrase = risk, "追涨", "兴奋", "人气有了，先跟点再说。"
        elif week < -0.8:
            target, bias, mood, phrase = 0, "恐慌", "焦虑", "这走势没人敢接，我也撤。"
    else:
        target = risk * (0.88 if pos < 0.4 else 0.38)
        if pos < 0.25:
            bias, mood, phrase = "抄底", "耐心", "价格又比上次便宜了，给下一档留点现金。"
        else:
            bias, mood, phrase = "冷淡", "平静", "这一点涨跌不影响我攒份额。"
    if s in a["lots"] and ts - a["lots"][s]["opened"] >= p["horizon"] * DAY and abs(target - w) < 0.02:
        target, phrase = 0, "到自己定的持有期限了，先收回资金。"
    plan = f"{p['style']}，按 {p['horizon']} 天复核，目标仓位 {target:+.1%}。" if p["plan"] else ""
    return dict(target=target, bias=bias, mood=mood, text=phrase, plan=plan)


def judge(votes, x, ts, *, legacy=False, rally=False, stale=False, removed=(), roster=None, audit=None):
    """Price regime AND distinct crowd responses. No symbol, calendar or future returns."""
    latest = {}
    for v in votes:
        pid = v["id"]
        if v["ts"] <= ts and (pid not in latest or v["ts"] >= latest[pid]["ts"]):
            latest[pid] = v
    votes = [
        v
        for v in latest.values()
        if legacy
        or (ts - v["ts"] <= DAY and v.get("modelStatus") not in {"quota", "refusal", "backoff", "error"})
    ]
    counts = {k: sum(v["action"] == k for v in votes) for k in ("buy", "sell", "hold")}
    n = len(votes)
    neutral = dict(
        direction="wait",
        phase="观察中",
        score=0,
        counts=counts,
        ts=ts,
        judge="rules",
        phases=[dict(name=name, score=0) for name in PHASES],
        reason="等待更多独立观察或足够长的行情。",
        invalidation="样本不足时不发出方向信号。",
    )
    if not legacy:
        from . import crowd, graded

        state = crowd.measure(votes, ts, rally=rally, stale=stale, removed=removed, roster=roster)
        grade = state["grade"]
        neutral.update(crowd=state, level="无")
    if not x or x.get("ret20") is None or (not n and (legacy or not removed)) or stale:
        return neutral
    atr = max(0.004, x.get("atr_pct") or 0.02)
    day = x["ret1"] / atr
    week = x["ret5"] / atr
    month = x["ret20"] / atr
    pos = x.get("pos20") or 0
    vol = x.get("vol_ratio") if x.get("vol_ratio") is not None else 1.0
    heat = clip((vol - 0.7) / 1.2)
    tight = clip(1 - abs(week) / 1.6)
    # Scores only measure matching conditions. They are not probabilities.
    market = [
        0.35 * clip(week / 2.3) + 0.3 * pos + 0.2 * heat + 0.15 * clip(day),
        0.35 * clip(-week / 1.5)
        + 0.3 * (1 - pos)
        + 0.2 * clip((5 - x["up5"]) / 4)
        + 0.15 * clip(1 - abs(day) / 2),
        0.3 * clip(-day / 1.45) + 0.25 * clip(-week / 2.5) + 0.25 * (1 - pos) + 0.2 * heat,
        0.4 * clip(month / 3) + 0.25 * tight + 0.2 * pos + 0.15 * clip(1 - heat),
        0.35 * clip((1.2 - vol) / 0.65)
        + 0.35 * tight
        + 0.15 * clip(1 - abs(month) / 4)
        + 0.15 * (1 - pos),
    ]
    conditions = [
        week > 0.6 and pos > 0.72,
        week < -0.4 and pos < 0.52 and day > -1.6,
        day < -0.6 or week < -1.45,
        month > 1 and abs(week) < 1.5,
        vol < 0.9 and abs(week) < 1.25,
    ]
    matches = []
    for i, bias in enumerate(MOODS[:5]):
        if not legacy and i >= 2:
            candidate = grade["candidates"][i - 2]
            matches.append(
                dict(
                    name=PHASES[i],
                    score=candidate["score"],
                    qualified=grade["phase"] == PHASES[i],
                    people=candidate["people"],
                    styles=candidate["styles"],
                )
            )
            continue
        supporters = [v for v in votes if v["bias"] == bias]
        k = len(supporters)
        styles = len({v["archetype"] for v in supporters})
        # For a chase or dip-buy crowd require evidence from risk taking, too.
        # Replays retain the recorded v0.1 convention. Live signals require a
        # measured increase in long exposure, not short covering or a residual lot.
        if legacy:
            risk_on = sum(v["action"] == "buy" or v["weight"] > 0.02 for v in supporters)
        else:
            risk_on = sum(v.get("longDelta", 0) >= 0.002 - 1e-12 for v in supporters)
        confirmed = (
            n >= 8 and k >= max(3, math.ceil(n * 0.30)) and styles >= 2 and (i >= 2 or risk_on >= 2)
        )
        score = round(100 * (market[i] * 0.55 + clip(k / max(1, n) / 0.55) * 0.45))
        ok = confirmed and conditions[i] and score >= (65 if legacy else 45)
        if audit is not None and i < 2:
            # Export the actual components separately. The score, reviewer
            # input and replay fingerprints remain unchanged.
            audit.append(
                dict(
                    phase=PHASES[i],
                    market=55 * market[i],
                    behavior=45 * clip(k / max(1, n) / 0.55),
                    priceGate=conditions[i],
                    crowdGate=confirmed,
                )
            )
        matches.append(
            dict(
                name=PHASES[i],
                score=score,
                qualified=ok,
                people=k,
                styles=styles,
                **({} if legacy else {"riskOn": risk_on}),
            )
        )
    best = max(matches, key=lambda a: (a["qualified"], a["score"]))
    i = PHASES.index(best["name"])
    direction = ("short" if i < 2 else "long") if best["qualified"] else "wait"
    message = f"{n} 位中有 {best['people']} 位表现出{MOODS[i]}，涉及 {best['styles']} 类风格。"
    message += f"近 5 日变动 {x['ret5']:+.1%}，{x['pattern']}。"
    invalidation = "当价格形态消失、同类行为低于 30% 或参与者少于 8 人时失效。"
    if not legacy and i >= 2:
        message = grade["reason"]
        invalidation = "当关注、信心、成交量级或阶段条件消失，或有效样本不足 8 人时失效。"
    if (
        not legacy
        and any(m["qualified"] for m in matches[:2])
        and any(m["qualified"] for m in matches[2:])
    ):
        direction = "wait"
        message = "同时观察到相反的行为信号，暂停方向判断。"
    if direction == "wait" and (legacy or (i < 2 and not best["qualified"])):
        message += "行为与价格条件未同时达到共振门槛。"
    return dict(
        **(
            {}
            if legacy
            else {
                "crowd": state,
                "level": graded.level(best["score"]) if direction != "wait" else "无",
                "observations": [
                    dict(
                        phase=m["name"],
                        score=m["score"],
                        level=graded.level(m["score"]),
                        direction="short" if m["name"] in PHASES[:2] else "long",
                    )
                    for m in matches
                    if m["qualified"]
                ],
            }
        ),
        direction=direction,
        phase=best["name"] if legacy or direction != "wait" else "观察中",
        score=best["score"],
        counts=counts,
        ts=ts,
        judge="rules",
        phases=matches,
        reason=message,
        invalidation=invalidation,
    )
