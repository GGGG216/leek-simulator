"""Durable observations of the existing decisions. No trading rules live here."""

from __future__ import annotations

import json
import zlib

from . import graded, major
from .agents import pack
from .model import ASSETS, PHASES

HORIZONS = (1, 5, 10, 20, 40)
TREND = "40日趋势"
# A direction must be absent continuously on healthy data to end an episode.
END_AFTER = 15 * 60
HEARTBEAT = 60
MAX_GAP = 120
_SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_events(
    id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, kind TEXT NOT NULL, phase TEXT NOT NULL,
    direction TEXT NOT NULL, source TEXT NOT NULL, ts INTEGER NOT NULL, day TEXT,
    price REAL, score REAL, level TEXT NOT NULL, reason TEXT NOT NULL, major INTEGER NOT NULL,
    action TEXT NOT NULL, peak REAL, currentScore REAL, status TEXT NOT NULL,
    updated INTEGER NOT NULL, fading INTEGER);
CREATE INDEX IF NOT EXISTS alert_live ON alert_events(symbol,kind,status);
CREATE UNIQUE INDEX IF NOT EXISTS alert_regime ON alert_events(symbol,day) WHERE kind='trend';
CREATE TABLE IF NOT EXISTS alert_timeline(
    id INTEGER PRIMARY KEY, event INTEGER NOT NULL, ts INTEGER NOT NULL, action TEXT NOT NULL,
    status TEXT NOT NULL, score REAL, price REAL, reason TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS alert_steps ON alert_timeline(event,id);
CREATE TABLE IF NOT EXISTS alert_evidence(event INTEGER PRIMARY KEY, snapshot BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS alert_flags(event INTEGER PRIMARY KEY, read INTEGER DEFAULT 0,
    archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS alert_monitor(symbol TEXT PRIMARY KEY, heartbeat INTEGER, closed TEXT);
CREATE TABLE IF NOT EXISTS alert_gaps(symbol TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER,
    PRIMARY KEY(symbol,start));
CREATE TABLE IF NOT EXISTS alert_daily(symbol TEXT, day TEXT, ts INTEGER, close REAL, high REAL,
    low REAL, PRIMARY KEY(symbol,day));
"""


def _rows(cursor):
    keys = [col[0] for col in cursor.description]
    return [dict(zip(keys, row)) for row in cursor]


def _valid(signal):
    phase = signal.get("phase")
    side = signal.get("direction")
    if phase not in PHASES or side != ("short" if phase in PHASES[:2] else "long"):
        return False
    if signal.get("level") not in ("强", "中", "弱") or signal.get("score", 0) < 45:
        return False
    return all(o.get("direction") == side for o in signal.get("observations", ()))


def performance(db, event):
    """Use full subsequent bars. The entry session may have pre-trigger extremes."""
    s, day, price = event["symbol"], event["day"], event["price"]
    bars = []
    if (
        day
        and price
        and db.execute("SELECT 1 FROM alert_daily WHERE symbol=? AND day=?", (s, day)).fetchone()
    ):
        bars = db.execute(
            "SELECT day,close,high,low FROM alert_daily WHERE symbol=? AND day>? AND ts>? "
            "ORDER BY day LIMIT 40",
            (s, day, event["ts"]),
        ).fetchall()
    out = []
    for n in HORIZONS:
        row = dict(days=n, date=None, change=None, favorable=None, adverse=None)
        if len(bars) >= n:
            high = max(0, max(b[2] for b in bars[:n]) / price - 1)
            low = min(0, min(b[3] for b in bars[:n]) / price - 1)
            best, worst = (high, low) if event["direction"] == "long" else (-low, -high)
            row.update(
                date=bars[n - 1][0], change=bars[n - 1][1] / price - 1, favorable=best, adverse=worst
            )
        out.append(row)
    return out


class Alerts:
    def __init__(self, store, notifier):
        self.store = store
        self.db = store.db
        self.notifier = notifier
        with store.lock, self.db as db:
            db.executescript(_SCHEMA)
            if not store.get("alerts:migrated", False):
                db.execute("BEGIN IMMEDIATE")
                baseline = store.get("market:lastSync", None)
                if baseline:
                    db.executemany(
                        "INSERT OR IGNORE INTO alert_monitor(symbol,heartbeat) VALUES(?,?)",
                        [(s, baseline) for s in ASSETS if store.get("bars:" + s, [])],
                    )
                # Old rules rows may have been provisional while a model review was pending.
                for s, ts, raw in db.execute("SELECT symbol,ts,value FROM signals ORDER BY ts"):
                    signal = json.loads(raw)
                    if s not in ASSETS or not isinstance(signal, dict):
                        continue
                    verified = signal.get("judge") == "deepseek" and _valid(signal)
                    self._new(
                        s,
                        "resonance",
                        signal.get("phase", "观察中"),
                        signal.get("direction", "wait"),
                        "legacy",
                        ts,
                        None,
                        None,
                        signal.get("score"),
                        signal.get("level", "无"),
                        signal.get("reason", "旧版未记录原因"),
                        "import",
                        {"signal": signal},
                        important=verified and signal["level"] == "强" and signal["score"] >= 80,
                        status="legacy",
                    )
                db.execute("INSERT INTO kv VALUES ('alerts:migrated','true')")

    def _new(
        self,
        s,
        kind,
        phase,
        side,
        source,
        at,
        day,
        price,
        score,
        level,
        reason,
        action,
        snapshot,
        *,
        important,
        status="active",
    ):
        event = dict(
            symbol=s,
            kind=kind,
            phase=phase,
            direction=side,
            source=source,
            ts=at,
            day=day,
            price=price,
            score=score,
            level=level,
            reason=reason,
            major=important,
            action=action,
            peak=score,
            currentScore=score,
            status=status,
            updated=at,
            fading=None,
        )
        key = self.db.execute(
            "INSERT INTO alert_events ("
            + ",".join(event)
            + ") VALUES ("
            + ",".join("?" for _ in event)
            + ")",
            tuple(event.values()),
        ).lastrowid
        event["id"] = key
        data = zlib.compress(pack(snapshot).encode(), 3)
        self.db.execute("INSERT INTO alert_evidence VALUES (?,?)", (key, data))
        self.db.execute("INSERT INTO alert_flags(event) VALUES (?)", (key,))
        label = {
            "import": "旧版记录",
            "upgrade": "升级为强",
            "reversal": "方向反转",
            "start": "首次触发",
            "backfill": "历史回补",
        }[action]
        self._step(event, label, at, price, reason)
        if important and action not in ("backfill", "import"):
            self.notifier.enqueue(event, action, snapshot)
        return event

    def _step(self, e, action, at, price, reason):
        self.db.execute(
            "INSERT INTO alert_timeline(event,ts,action,status,score,price,reason) VALUES(?,?,?,?,?,?,?)",
            (e["id"], at, action, e["status"], e["currentScore"], price, reason),
        )

    def _change(self, e, at, price, status, reason, *, score=None, fading=None, action=None):
        previous = e["status"]
        peak = e["peak"]
        if score is not None and fading is None:
            peak = score if peak is None else max(peak, score)
        if (status, score, fading, peak) == (
            previous,
            e["currentScore"],
            e["fading"],
            e["peak"],
        ) and not action:
            return
        e.update(status=status, currentScore=score, fading=fading, peak=peak, updated=at)
        self.db.execute(
            "UPDATE alert_events SET status=:status,currentScore=:currentScore,peak=:peak,"
            "updated=:updated,fading=:fading WHERE id=:id",
            e,
        )
        if previous != status or action:
            if previous != status and e["major"]:
                self.notifier.status(e["id"], status)
            label = {
                "paused": "暂停判断",
                "weakened": "强度减弱",
                "invalid": "已失效",
                "reversed": "方向反转",
                "upgraded": "升级为强",
                "active": "恢复有效",
            }[status]
            self._step(e, action or label, at, price, reason)

    def _live(self, s, kind):
        return _rows(
            self.db.execute(
                "SELECT * FROM alert_events WHERE symbol=? AND kind=? AND status IN ('active','weakened','paused')",
                (s, kind),
            )
        )

    def _monitor(self, s, now, available):
        row = self.db.execute(
            "SELECT heartbeat,closed FROM alert_monitor WHERE symbol=?", (s,)
        ).fetchone()
        last, closed = row or (None, None)
        if last is not None and now < last:
            return closed, True
        gap = last is not None and now - last > MAX_GAP
        if not available and last is None:
            self.db.execute(
                "INSERT OR IGNORE INTO alert_monitor(symbol,heartbeat) VALUES(?,?)", (s, now)
            )
            last = now
        if last is not None and (gap or not available):
            self.db.execute("INSERT OR IGNORE INTO alert_gaps(symbol,start) VALUES (?,?)", (s, last))
        if available:
            pending = self.db.execute(
                "SELECT 1 FROM alert_gaps WHERE symbol=? AND end IS NULL", (s,)
            ).fetchone()
            if pending:
                self.db.execute("UPDATE alert_gaps SET end=? WHERE symbol=? AND end IS NULL", (now, s))
                gap = True
            if not row or gap or now - last >= HEARTBEAT:
                self.db.execute("INSERT OR REPLACE INTO alert_monitor VALUES(?,?,?)", (s, now, closed))
        return closed, gap

    def observe(self, s, now, bars, signal, *, available, model_mode, evidence, log=None, reviews=None):
        """One atomic transaction per symbol, including the original signal log and outbox."""
        with self.store.lock, self.db as db:
            if reviews is not None:
                db.execute("INSERT OR REPLACE INTO kv VALUES('reviews', ?)", (pack(reviews),))
            closed, gap = self._monitor(s, now, available)
            if not available:
                for kind in ("trend", "resonance"):
                    for e in self._live(s, kind):
                        self._change(e, now, None, "paused", "行情未同步，暂停判断。")
                return
            if log:
                self.store.write_signal(s, signal, log)
            cache = None

            def snapshot():
                nonlocal cache
                if cache is None:
                    cache = evidence()
                return cache

            finished = [b for b in bars if b["complete"] and b["ts"] <= now]
            if finished and (not closed or finished[-1]["date"] > closed):
                self._daily(s, now, finished, closed, gap, snapshot)
                db.execute("UPDATE alert_monitor SET closed=? WHERE symbol=?", (finished[-1]["date"], s))
            elif finished and finished[-1]["date"] == closed:
                # A pause does not change the last completed trend reading.
                for e in self._live(s, "trend"):
                    if e["status"] == "paused":
                        last = self.db.execute(
                            "SELECT status FROM alert_timeline WHERE event=? AND status!='paused' "
                            "ORDER BY id DESC LIMIT 1",
                            (e["id"],),
                        ).fetchone()
                        self._change(
                            e,
                            now,
                            bars[-1]["close"],
                            last[0] if last else "active",
                            "行情恢复，沿用上次收盘方向。",
                            action="行情恢复",
                        )
            self._crowd(s, now, bars[-1], signal, model_mode, snapshot, gap)

    def _daily(self, s, now, bars, closed, gap, snapshot):
        db = self.db
        db.executemany(
            "INSERT OR IGNORE INTO alert_daily VALUES(?,?,?,?,?,?)",
            [
                (s, b["date"], b["ts"], b["close"], b["high"], b["low"])
                for b in bars
                if not closed or b["date"] >= closed
            ],
        )
        # The initial sync establishes a baseline, not years of unread signals.
        points = major.series(s, bars)
        initial = not closed
        active_day = points[-1].get("eventDate")
        for i, (bar, point) in enumerate(zip(bars, points)):
            date = bar["date"]
            if (
                not point["ready"]
                or (closed and date <= closed)
                or (initial and (not active_day or date < active_day))
            ):
                continue
            live = self._live(s, "trend")
            side = {"up": "long", "down": "short"}.get(point["direction"])
            at, price, why = bar["ts"], bar["close"], point["detail"]
            # A delayed exchange close can be confirmed up to 30 minutes late.
            backfill = gap or now - at > 3600 or i != len(bars) - 1
            if not backfill:
                at = now
            reversal = False
            for e in live:
                if e["direction"] != side or point["started"]:
                    reverse = bool(side and side != e["direction"])
                    reversal |= reverse
                    self._change(e, at, price, "reversed" if reverse else "invalid", why)
                    self.notifier.expire(e["id"])
                    if not backfill and not side and e["source"] == "trend":
                        self.notifier.enqueue(e, "invalid", snapshot())
                else:
                    status = "weakened" if "暂歇" in point["label"] else "active"
                    self._change(e, at, price, status, why)
            if point["started"]:
                action = "backfill" if backfill else "reversal" if reversal else "start"
                if db.execute(
                    "SELECT 1 FROM alert_events WHERE symbol=? AND kind='trend' AND day=?", (s, date)
                ).fetchone():
                    continue
                data = {"bars": bars[max(0, i - 259) : i + 1], "major": point}
                if not backfill:
                    # Distinguish observation time from the session's close timestamp.
                    data = dict(snapshot(), major=point, observedAt=now, bars=data["bars"])
                self._new(
                    s,
                    "trend",
                    TREND,
                    side,
                    "backfill" if backfill else "trend",
                    at,
                    date,
                    price,
                    None,
                    "趋势",
                    why,
                    action,
                    data,
                    important=True,
                )
            elif point["resumed"]:
                prior = _rows(
                    db.execute(
                        "SELECT * FROM alert_events WHERE kind='trend' AND symbol=? AND day=?",
                        (s, point["eventDate"]),
                    )
                )
                if prior:
                    self._change(prior[0], at, price, "active", why, action="趋势恢复")

    def _crowd(self, s, now, bar, signal, model_mode, snapshot, gap):
        live = self._live(s, "resonance")
        approved = _valid(signal)
        phase, side = signal["phase"], signal["direction"]
        score = signal["score"]
        price = bar["close"]
        source = signal["judge"]
        count = sum(signal["counts"].values()) + signal.get("crowd", {}).get("grade", {}).get(
            "removed", 0
        )
        pending = model_mode and source != "deepseek" and side != "wait"
        if pending or count < 8 or bar.get("ret20") is None:
            reason = "等待有效的模型复核。" if pending else "有效证据不足，暂停判断。"
            for e in live:
                self._change(e, now, price, "paused", reason)
            return
        strong = approved and score >= 80 and signal["level"] == "强"
        action = "start"
        existing = None
        for e in live:
            if approved and e["direction"] == side and e["phase"] == phase:
                existing = e
                continue
            if strong and e["direction"] != side:
                self._change(e, now, price, "reversed", signal["reason"])
                if e["major"]:
                    self.notifier.expire(e["id"])
                    action = "reversal"
                continue
            since = now if gap or e["fading"] is None else e["fading"]
            lost = now - since >= END_AFTER
            observed = next(
                (p["score"] for p in signal.get("phases", []) if p["name"] == e["phase"]), None
            )
            reason = "原方向不再成立。" + signal["reason"]
            self._change(
                e, now, price, "invalid" if lost else "weakened", reason, score=observed, fading=since
            )
            if lost and e["major"]:
                self.notifier.enqueue(e, "invalid", snapshot())
        if not approved:
            return
        if existing:
            e = existing
            if strong and not e["major"]:
                self._change(e, now, price, "upgraded", signal["reason"], score=score)
                if action != "reversal":
                    action = "upgrade"
            else:
                before = e["currentScore"]
                # Keep an existing strong episode across the 80-point boundary.
                weak = e["major"] and (score < 75 or (score < 80 and e["status"] == "weakened"))
                label = None
                if not e["major"] and before is not None and graded.level(before) != graded.level(score):
                    label = "强度升级" if score > before else "强度减弱"
                self._change(
                    e,
                    now,
                    price,
                    "weakened" if weak else "active",
                    signal["reason"],
                    score=score,
                    action=label,
                )
                if strong and e["major"] and (before is None or score > before):
                    self.notifier.enqueue(dict(e, source=source), e["action"], snapshot())
                return
        self._new(
            s,
            "resonance",
            phase,
            side,
            source,
            now,
            bar["date"],
            price,
            score,
            signal["level"],
            signal["reason"],
            action,
            snapshot(),
            important=strong,
        )

    def mark(self, action, ids):
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 500
            or not all(type(v) is int and 0 < v < 2**63 for v in ids)
            or action not in ("read", "archive", "restore")
        ):
            raise ValueError("请选择 1 至 500 条记录和有效操作。")
        clause = {"read": "read=1", "archive": "archived=1", "restore": "archived=0"}[action]
        with self.store.lock, self.db as db:
            cur = db.executemany(
                "UPDATE alert_flags SET " + clause + " WHERE event=?", [(v,) for v in ids]
            )
            if cur.rowcount != len(ids):
                raise ValueError("信号不存在。")

    def query(self, assets, key=None):
        prices = {a["symbol"]: a for a in assets}
        sql = (
            "SELECT e.*, f.read, f.archived FROM alert_events e JOIN alert_flags f ON e.id=f.event "
            + ("WHERE e.id=?" if key else "ORDER BY f.read,e.ts DESC,e.id DESC")
        )
        with self.store.lock:
            events = _rows(self.db.execute(sql, (key,) if key else ()))
            for e in events:
                s = e["symbol"]
                a = prices.get(s, {})
                price = a.get("price")
                e.update(
                    name=ASSETS[s][0],
                    unit=ASSETS[s][1],
                    currentPrice=price,
                    asof=a.get("asof"),
                    change=price / e["price"] - 1 if price and e["price"] else None,
                    stale=a.get("stale", True),
                    read=bool(e["read"]),
                    archived=bool(e["archived"]),
                    major=bool(e["major"]),
                )
                if e["stale"] and e["status"] in ("active", "weakened"):
                    e["status"] = "paused"
                if e["status"] == "paused":
                    e["currentScore"] = None
            if key:
                if not events:
                    return None
                blob = self.db.execute(
                    "SELECT snapshot FROM alert_evidence WHERE event=?", (key,)
                ).fetchone()
                history = _rows(
                    self.db.execute("SELECT * FROM alert_timeline WHERE event=? ORDER BY id", (key,))
                )
                return dict(
                    event=events[0],
                    snapshot=json.loads(zlib.decompress(blob[0])),
                    timeline=history,
                    performance=performance(self.db, events[0]),
                )
            gaps = _rows(self.db.execute("SELECT * FROM alert_gaps ORDER BY start DESC"))
            unread = sum(1 for e in events if e["major"] and not e["read"] and not e["archived"])
            return dict(events=events, unread=unread, gaps=gaps)
