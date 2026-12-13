"""Personal attention schedules. These functions never fetch prices or execute trades."""

from __future__ import annotations

from copy import deepcopy

from .model import DAY, noise

# How many uneventful visits on separate days before taking a break from a
# symbol? A second such run after a pause can take it out of the watchlist.
PATIENCE = {"chase": 2, "herd": 2, "technical": 3, "panic": 4, "hesitant": 4, "value": 7}
INTENT = ("常看", "搁置", "移除", "休息")


def _initial(start):
    return dict(state="active", since=start, until=0, reason="初始自选", source="rules")


def _book(p, a):
    if "watch" not in a:
        a["watch"] = dict(
            states={s: _initial(a["started"]) for s in p["symbols"]},
            idle={},
            history=[],
            restUntil=0,
            restReason="",
            skipped=0,
        )
    return a["watch"]


def _change(book, ts, symbol, state, until, reason, source="rules"):
    record = dict(state=state, until=until, reason=reason, source=source)
    if symbol:
        book["states"][symbol] = dict(record, since=ts)
    else:
        book.update(restUntil=until, restReason=reason if until else "")
    book["history"] = [dict(record, ts=ts, symbol=symbol)] + book["history"][:39]


def _held(a, s):
    return bool(a["lots"].get(s, {}).get("qty"))


def _risk_interval(p):
    # Never force a slow trader to open the app more often than usual.
    cadence = 60 * p["minutes"]
    return max(cadence, min(DAY, max(4 * 3600, 2 * cadence)))


def _rest(p, a, book, now, reason, source):
    duration = max(2 * p["minutes"] * 60, (2 + int(3 * noise(p["id"], now, "rest"))) * DAY)
    until = now + duration
    if any(_held(a, s) for s in a["lots"]):
        alerts = [e["until"] for e in book["states"].values() if e["state"] == "risk"]
        until = min(now + _risk_interval(p), *alerts) if alerts else now + _risk_interval(p)
        reason += "，保留持仓复核提醒"
    if until > now:
        for s in p["symbols"]:
            if _held(a, s) and book["states"][s]["state"] != "risk":
                _change(book, now, s, "risk", until, "休息结束后先检查持仓")
        _change(book, now, "", "rest", until, reason, source)


def _next(book, scheduled):
    states = list(book["states"].values())
    wake = max(scheduled, book["restUntil"])
    if states and not any(x["state"] == "active" for x in states):
        wake = max(wake, min(x["until"] for x in states))
    return wake


def _defer(book, a):
    wake = _next(book, a["next"])
    if wake > a["next"]:
        a["next"] = wake
        book["skipped"] += 1


def before(p, a, now, *, available=None):
    """Call at a scheduled visit, *before* showing the current tape or any posts.

    Returning [] extends the schedule. No position, vote or trading history is
    written. Optional available contains healthy symbol names only. An outage
    can filter the return value but never changes the user's watchlist.
    """
    book = _book(p, a)
    if now < book.get("lastTick", now):
        raise ValueError("自选时钟不可倒退")
    book["lastTick"] = now
    if book["restUntil"] > now:
        _defer(book, a)
        return []
    if book["restUntil"]:
        _change(book, now, "", "resume", 0, "休息结束，按原有节奏看盘")

    active, alerts = [], []
    for s in p["symbols"]:
        entry = book["states"][s]
        kind = entry["state"]
        if _held(a, s) and kind in ("snoozed", "removed"):
            # For example, a position was added by another simulation mode.
            _change(book, now, s, "risk", now, "账户仍有仓位，优先复核")
            alerts.append(s)
        elif kind == "risk" and _held(a, s):
            if entry["until"] <= now:
                alerts.append(s)
        elif kind == "active":
            active.append(s)
        elif kind == "risk" or entry["until"] <= now:
            reason = {
                "removed": "定期整理自选，重新加入",
                "snoozed": "搁置期结束，恢复关注",
                "risk": "仓位已结束，恢复常规自选",
            }[kind]
            _change(book, now, s, "active", 0, reason)
            active.append(s)
    if not active and not alerts:
        _defer(book, a)
    if available is not None:
        alerts = [s for s in alerts if s in available]
        active = [s for s in active if s in available]
    return alerts or active


def _habit(p, a, book, event):
    """Fallback for roles that did not specify a next visit. No news-volume proxy."""
    now, s = event["ts"], event["symbol"]
    idle = book["idle"]
    if (
        event.get("action") != "hold"
        or event.get("constraint")
        or _held(a, s)
        or event.get("confidence") == "低"
        or event.get("barrier") in ("等确认", "等回调", "担心再跌", "资金不足")
        or event.get("bias") not in ("中性", "冷淡")
        or event.get("wish") in ("增多", "减多", "增空", "减空")
    ):
        idle.pop(s, None)
        return "常看"
    # Draw at most once per UTC day and only after a valid prior visit. A
    # five-minute scanner does not get hundreds of chances to disappear.
    if not a["lots"] and book.get("restDraw") != now // DAY:
        book["restDraw"] = now // DAY
        if noise("offline", p["id"], now // DAY) < (0.04 if p["minutes"] < 60 else 0.08):
            return "休息"
    if event["engine"] == "deepseek" and event.get("attention") == "关注":
        idle.pop(s, None)
        return "常看"
    run = idle.setdefault(s, dict(count=0, last=now - DAY, paused=False))
    if now - run["last"] >= DAY:
        run.update(last=now, count=run["count"] + 1)
    if run["count"] >= PATIENCE[p["archetype"]]:
        if run["paused"]:
            del idle[s]
            return "移除"
        run.update(count=0, paused=True)
        return "搁置"
    return "常看"


def after(p, a, event):
    """Plan the next opening from a just-completed decision. No orders are issued."""
    now, s = event["ts"], event["symbol"]
    if s not in p["symbols"]:
        raise ValueError("标的不属于该角色的原始自选")
    book = _book(p, a)
    if now < book.get("lastTick", now):
        raise ValueError("自选时钟不可倒退")
    book["lastTick"] = now
    if event.get("modelStatus") not in (None, "disabled", "ok") or event.get("engine") not in (
        "rules",
        "deepseek",
    ):
        # Keep an overdue reminder without monopolising every subsequent visit.
        entry = book["states"][s]
        if entry["state"] == "risk" and entry["until"] <= now and _held(a, s):
            entry["until"] = now + _risk_interval(p)
            _defer(book, a)
        return
    if book.get("handled", {}).get(s) == now:
        return
    book.setdefault("handled", {})[s] = now
    source = event["engine"]
    choice = event.get("nextWatch")
    explicit = choice in INTENT
    if not explicit and source == "deepseek" and event.get("attention") == "淡出":
        choice = "移除"
        explicit = True
    if explicit:
        book["idle"].pop(s, None)
    else:
        choice = _habit(p, a, book, event)
        source = "rules"
    previous = book["states"][s]["state"]
    if choice in ("移除", "搁置") and _held(a, s):
        _change(
            book, now, s, "risk", now + _risk_interval(p), "希望" + choice + "，保留持仓复核提醒", source
        )
    elif choice in ("移除", "搁置"):
        remove = choice == "移除"
        days = (
            7 + int(15 * noise(p["id"], s, now, "return"))
            if remove
            else 2 + int(3 * noise(p["id"], s, now, "pause"))
        )
        until = now + max(days * DAY, 2 * p["minutes"] * 60)
        reason = (
            ("主动移出自选" if remove else "暂时搁置，稍后再看")
            if explicit
            else ("再度连续空仓观望，移出自选" if remove else "连续空仓观望，暂缓查看")
        )
        _change(book, now, s, "removed" if remove else "snoozed", until, reason, source)
    else:
        if previous != "active":
            _change(book, now, s, "active", 0, "重新列入常规自选", source)
        if choice == "休息":
            _rest(p, a, book, now, "主动暂停看盘" if explicit else "个人作息，暂不开软件", source)
    _defer(book, a)


def present(p, a, now):
    """Return a detached dashboard view; reading it cannot wake the role."""
    book = a.get("watch", {})
    states = book.get("states", {s: _initial(a["started"]) for s in p["symbols"]})
    groups = {
        name: [s for s in p["symbols"] if states[s]["state"] == name]
        for name in ("active", "snoozed", "removed", "risk")
    }
    rest = book.get("restUntil", 0) > now
    return dict(
        **groups,
        restUntil=book["restUntil"] if rest else 0,
        restReason=book["restReason"] if rest else "",
        nextOpen=max(now, _next(book, a["next"])) if book else max(now, a["next"]),
        states=deepcopy(states),
        history=deepcopy(book.get("history", [])),
        skipped=book.get("skipped", 0),
    )
