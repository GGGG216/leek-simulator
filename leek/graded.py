"""Evidence grades, never return forecasts. See docs/grade-plan.md."""

from __future__ import annotations

from math import fsum

from .flow import sign

FEAR, GRIND, LOST = "极端恐惧", "上涨后磨盘", "无人问津"


def level(points):
    if points >= 80:
        return "强"
    if points >= 65:
        return "中"
    if points >= 45:
        return "弱"
    return "无"


def part(name, weight, fraction):
    return dict(name=name, points=round(weight * max(0.0, min(1.0, fraction)), 1), max=weight)


def evaluate(state, group, *, stale=False, removed=(), roster=None, allowance=5.0):
    """Input is the same deduplicated, measured panel used in the strict audit."""
    if allowance <= 0:
        raise ValueError("小额买入参考值须大于零")
    n = state["sample"]
    total = max(1, n)
    w = state["waiting"]
    low = state["low"]
    missed = state["missed"]
    styles = state["styleCounts"]
    buyers = [100 * v["longDelta"] for v in group if sign(v["longDelta"]) > 0]
    excess = fsum(max(0.0, size - allowance) for size in buyers)
    seen = {v["id"] for v in group}
    exits = {v["id"]: v for v in group if v["attention"] == "淡出"}
    active_exits = {v["id"]: v for v in removed if v["id"] not in seen}
    exits.update(active_exits)
    extra = len(set(active_exits) - seen)
    confirmed = n + extra
    base = max(confirmed, roster or 0, 1)
    exit_styles = len({v["archetype"] for v in exits.values() if v.get("archetype")})
    candidates = []

    def candidate(phase, parts, k, types, check, extra_reason, summary):
        points = round(fsum(p["points"] for p in parts), 1)
        evidence = confirmed if phase == LOST else n
        enough = evidence >= 8
        if stale:
            reason = "行情失效，暂停评分。"
        elif not enough:
            reason = "有效证据不足 8 人，暂不发出信号。"
        elif k < 3 or types < 2:
            reason = "需要至少 3 人并覆盖两类风格。"
        elif phase != LOST and w * 2 <= n:
            reason = "有余力且仍关注的观望者未过半。"
        elif not check:
            reason = extra_reason
        elif points < 45:
            reason = "行为证据尚未达到 45 分。"
        else:
            reason = ""
        candidates.append(
            dict(
                name=phase,
                parts=parts,
                score=points,
                people=k,
                styles=types,
                sample=evidence,
                level=level(points) if not reason else "无",
                reason=reason or summary,
                qualified=not reason,
            )
        )

    candidate(
        FEAR,
        [
            part("关注中观望", 30, w / total),
            part("低信心观望", 35, low / total),
            part("少数人加仓", 20, 1 - len(buyers) / total if buyers else 0),
            part("小额试探", 15, allowance / (allowance + excess) if buyers else 0),
        ],
        low,
        styles["low"],
        0 < len(buyers) * 2 < n,
        "未观察到新增多仓。" if not buyers else "加仓者已占至少一半。",
        f"{n} 人中 {w} 人观望，其中 {low} 人信心低。{len(buyers)} 人加仓，合计超出小额基准 {excess:.1f} 个百分点。",
    )
    candidate(
        GRIND,
        [
            part("关注中观望", 35, w / total),
            part("等待回调", 45, missed / total),
            part("上涨后整理", 20, int(state["rally"])),
        ],
        missed,
        styles["missed"],
        state["rally"],
        "缺少前期上涨与近期整理的价格结构。",
        f"上涨后价格反复，{w} 人观望，其中 {missed} 人在等回调。",
    )
    candidate(
        LOST,
        [part("主动淡出占比", 100, len(exits) / base)],
        len(exits),
        exit_styles,
        True,
        "",
        f"{base} 人中 {len(exits)} 人明确淡出，含 {extra} 位没有新票且仍在移除期的角色。",
    )
    passed = [c for c in candidates if c["qualified"]]
    best = max(passed or candidates, key=lambda c: c["score"])
    tied = sum(c["score"] == best["score"] for c in passed) > 1
    why = "多个阶段同分，暂不确定主导动机。" if tied else best["reason"]
    ok = bool(passed) and not tied
    return dict(
        phase=best["name"] if ok else "样本不足" if stale or confirmed < 8 else "未共振",
        leader=best["name"],
        level=best["level"] if ok else "无",
        score=best["score"],
        parts=best["parts"],
        reason=why,
        sample=best["sample"],
        removed=extra,
        lost=len(exits),
        roster=base,
        excess=round(excess, 4),
        candidates=[{k: v for k, v in c.items() if k != "parts"} for c in candidates],
    )
