"""Independent, ledger-based diagnostic. Never authorizes or replaces a primary signal."""

from __future__ import annotations

MATERIAL = 0.002
MIN_ROOM = 0.02


def sign(x):
    if x >= MATERIAL - 1e-12:
        return 1
    if x <= -MATERIAL + 1e-12:
        return -1
    return 0


def action(vote):
    """Interpret the signed trade separately from its residual position."""
    start = vote["before"]
    end = start + vote["delta"]
    if not sign(vote["delta"]):
        return "未动" if abs(vote["delta"]) < 1e-10 else "微调"
    if start < 0 and end > 1e-10:
        return "空转多"
    if start > 0 and end < -1e-10:
        return "多转空"
    if abs(end) < 1e-10:
        return "平空" if start < 0 else "清仓"
    if end < 0:
        return "回补空仓" if end > start else "增加空仓"
    return "增加多仓" if end > start else "减少多仓"


def measure(votes, ret5, ts, *, window=0, stale=False):
    """Only the latest measured decision per person counts, never a fallback vote."""
    recent = {}
    for vote in votes:
        pid = vote["id"]
        if 0 <= ts - vote["ts"] <= window and (pid not in recent or recent[pid]["ts"] <= vote["ts"]):
            recent[pid] = vote
    valid = [
        v
        for v in recent.values()
        if v.get("engine") == "deepseek"
        and all(k in v for k in ("before", "headroom", "target", "delta", "longDelta", "bias", "weight"))
    ]
    group = [v for v in valid if v["bias"] == "抄底"]
    rows = []
    for v in group:
        eligible = v["before"] >= 0 and v["headroom"] >= MIN_ROOM - 1e-12
        rows.append(
            dict(
                id=v["id"],
                before=v["before"],
                after=v["weight"],
                target=v["target"],
                headroom=v["headroom"],
                eligible=eligible,
                action=action(v),
                delta=v["delta"],
                longDelta=v["longDelta"],
                wish=v.get("wish"),
                brake=v.get("brake"),
                constraint=v.get("constraint"),
            )
        )
    eligible = [r for r in rows if r["eligible"]]
    n = len(eligible)
    increased = sum(sign(r["longDelta"]) > 0 for r in eligible)
    reduced = sum(sign(r["longDelta"]) < 0 for r in eligible)
    flat = n - increased - reduced
    watch = False
    if stale:
        reason = "行情已过期，暂停反向观察。"
    elif len(valid) < 8:
        reason = "同一观察窗口内不足 8 位模型散户，暂不判断。"
    elif ret5 is None or ret5 >= 0:
        reason = "近 5 日未下跌或行情不足，暂不判断。"
    elif n < 3:
        reason = "有余力的抄底组不足 3 人，证据不足。"
    elif increased > n / 2:
        reason = "仍有过半的抄底组在增加多仓。"
    else:
        watch = True
        reason = f"抄底组有 {n} 人具备加仓空间，{flat} 人未明显调整，{reduced} 人降低多仓。列入反向观察，原因待核对。"
    return dict(
        sample=len(valid),
        excluded=len(votes) - len(valid),
        dip=len(rows),
        eligible=n,
        increased=increased,
        reduced=reduced,
        flat=flat,
        blocked=len(rows) - n,
        watch=watch,
        reason=reason,
        rows=rows,
    )


def fixed_cohort(study):
    """Post-hoc audit. Freeze initial dip-traders, including later changes of label."""
    for case in study["cases"]:
        initial = case["original"]["flow"]["rows"]
        ids = {r["id"] for r in initial if r["eligible"]}
        if not ids:
            continue
        selected = [r for r in study["rows"] if r["symbol"] == case["symbol"] and r["id"] in ids]
        for arm in ("original", "repeat", "variant", "ticket"):
            if arm not in case:
                continue
            values = [r[arm]["longDelta"] for r in selected if r[arm]["status"] == "ok"]
            # No missing or refused response is silently imputed as an unchanged position.
            if len(values) == len(ids):
                case[arm]["flow"]["cohort"] = dict(
                    n=len(values),
                    meanLongDelta=sum(values) / len(values),
                    increased=sum(sign(x) > 0 for x in values),
                    reduced=sum(sign(x) < 0 for x in values),
                )
