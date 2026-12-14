"""Durable paper decisions and their matching account checkpoint."""

from __future__ import annotations

import json

from .agents import pack

_CHECKPOINT = "ledger:lastSaved"
_PUT = "INSERT INTO kv(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"


class Ledger:
    """Use Storage's connection and lock. Never commit part of a simulated visit."""

    def __init__(self, store):
        self.store = store
        with store.lock, store.db as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS paper_decisions (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   pid TEXT NOT NULL, symbol TEXT NOT NULL, ts INTEGER NOT NULL,
                   action TEXT NOT NULL, seed INTEGER NOT NULL, event TEXT NOT NULL,
                   UNIQUE(pid, symbol, ts, seed))"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS decision_history ON paper_decisions(pid,id)")
            db.execute("CREATE INDEX IF NOT EXISTS decision_seeds ON paper_decisions(seed) WHERE seed=1")
            if self._last_saved() is None:
                accounts = store.get("accounts", {})
                if accounts:
                    # Legacy snapshots have no save timestamp. Use the latest known account activity.
                    at = self._backfill(accounts)
                    if at:
                        db.execute(_PUT, (_CHECKPOINT, str(at)))

    def _last_saved(self):
        row = self.store.db.execute("SELECT value FROM kv WHERE key=?", (_CHECKPOINT,)).fetchone()
        return int(row[0]) if row else None

    def _append(self, pid, event):
        # A real visit and a seed can share the same close second. A retried
        # live visit must remain unique even if a new model answer changes side.
        return self.store.db.execute(
            """INSERT INTO paper_decisions (pid,symbol,ts,action,seed,event) VALUES (?,?,?,?,?,?)
               ON CONFLICT DO NOTHING""",
            (
                pid,
                event["symbol"],
                event["ts"],
                event["action"],
                int(event.get("seed") is True),
                pack(event),
            ),
        ).rowcount

    def _backfill(self, accounts):
        # Each history is newest first. Stable sorting preserves same-second decision order.
        rows = [
            (pid, event)
            for pid, account in accounts.items()
            for event in reversed(account.get("history", []))
        ]
        latest = max((a.get("updated", 0) for a in accounts.values()), default=0)
        for pid, event in sorted(rows, key=lambda row: row[1]["ts"]):
            self._append(pid, event)
            latest = max(latest, event["ts"])
        return latest

    def save(self, accounts, *, pid=None, event=None, at, seeds=None):
        """Persist the full snapshot, next visits and optional new decision in one transaction."""
        if type(at) is not int or at < 0:
            raise ValueError("保存时间必须是非负 UTC 秒")
        if (pid is None) != (event is None) or (pid is not None and pid not in accounts):
            raise ValueError("决策缺少对应的人物账户")
        snapshot = pack(accounts)
        with self.store.lock, self.store.db as db:
            if self._last_saved() is None:
                if seeds is None:
                    self._backfill(accounts)
                else:
                    for owner, entry in seeds:
                        self._append(owner, entry)
                if event is not None:
                    self._append(pid, event)
            elif event is not None and not self._append(pid, event):
                # A retry of a committed visit must not restore an older account snapshot.
                return False
            db.execute(_PUT, ("accounts", snapshot))
            db.execute(_PUT, (_CHECKPOINT, str(at)))
        return True

    def summary(self):
        with self.store.lock:
            n, seeds = self.store.db.execute(
                """SELECT (SELECT count(*) FROM paper_decisions),
                          (SELECT count(*) FROM paper_decisions WHERE seed=1)"""
            ).fetchone()
            return dict(decisions=n, seeds=seeds, lastSaved=self._last_saved())

    def recent(self, pid, limit=100, before=None):
        """Read one person's records newest first. Pass the last id as the next exclusive cursor."""
        if not isinstance(pid, str) or not pid or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("请指定人物和 1 至 200 之间的条数")
        if before is not None and (type(before) is not int or not 0 < before < 2**63):
            raise ValueError("无效的历史记录游标")
        sql = "SELECT id,event FROM paper_decisions WHERE pid=?"
        params = [pid]
        if before is not None:
            sql += " AND id<?"
            params.append(before)
        with self.store.lock:
            rows = self.store.db.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, limit)).fetchall()
        return [dict(id=key, pid=pid, event=json.loads(event)) for key, event in rows]
