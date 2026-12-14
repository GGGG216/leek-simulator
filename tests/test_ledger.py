"""Restart, pagination, migration and abrupt-process-exit checks on private temporary SQLite files."""

import sqlite3
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from leek import model
from leek.ledger import Ledger
from leek.runtime import Storage


def event(ts, symbol="BTC", **extra):
    return dict(symbol=symbol, ts=ts, action="hold", text="还想再看看", **extra)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.open_store()

    def open_store(self):
        self.store = Storage(self.folder)
        self.addCleanup(self.store.db.close)

    def restart(self):
        self.store.db.close()
        self.open_store()
        return Ledger(self.store)

    def test_migrates_legacy_history_once_and_preserves_other_data(self):
        # Two symbols can produce the same action at one market close.
        history = [event(99, "AAPL"), event(99), event(87), event(87)]
        original = {
            "p01": dict(history=history, updated=99, next=120, cash=150),
            "p02": dict(history=[event(99)], updated=99),
        }
        self.store.put("accounts", original)
        self.store.put("sectors", {"gold": {"brief": "等待复核"}})
        self.store.claim(99, 12)
        ledger = Ledger(self.store)
        rows = ledger.recent("p01")
        self.assertEqual([r["event"] for r in rows], history[:3])
        self.assertTrue(all(r["pid"] == "p01" for r in rows))
        self.assertEqual(ledger.summary(), dict(decisions=4, seeds=0, lastSaved=99))
        for _ in range(2):
            ledger = self.restart()
            self.assertEqual(ledger.recent("p01"), rows)
            self.assertEqual(len(ledger.recent("p02")), 1)
            self.assertEqual(self.store.get("accounts", {}), original)
            self.assertEqual(self.store.get("sectors", {})["gold"]["brief"], "等待复核")
            self.assertEqual(self.store.used(99), 1)

    def test_seed_entries_are_separate_from_new_visits_and_no_trade_saves(self):
        ledger = Ledger(self.store)
        self.assertEqual(ledger.summary(), dict(decisions=0, seeds=0, lastSaved=None))
        account = dict(history=[event(2, seed=True), event(1, seed=True)], next=3)
        accounts = {"p01": account}
        ledger.save(accounts, at=3)
        account["next"] = 500
        ledger.save(accounts, at=4)
        self.assertEqual(ledger.summary(), dict(decisions=2, seeds=2, lastSaved=4))
        self.assertEqual(self.store.get("accounts", {})["p01"]["next"], 500)
        current = event(500)
        account["history"].insert(0, current)
        self.assertTrue(ledger.save(accounts, pid="p01", event=current, at=501))
        ledger = self.restart()
        self.assertEqual(ledger.summary(), dict(decisions=3, seeds=2, lastSaved=501))
        self.assertEqual(ledger.recent("p01")[0]["event"], current)

    def test_late_retry_does_not_restore_an_older_snapshot(self):
        ledger = Ledger(self.store)
        first = {"p01": dict(history=[event(1)], next=2)}
        second = {"p01": dict(history=[event(2), event(1)], next=3)}
        ledger.save(first, pid="p01", event=event(1), at=1)
        ledger.save(second, pid="p01", event=event(2), at=2)
        ledger = self.restart()
        self.assertFalse(ledger.save(first, pid="p01", event=event(1), at=3))
        self.assertEqual(self.store.get("accounts", {}), second)
        self.assertEqual(ledger.summary(), dict(decisions=2, seeds=0, lastSaved=2))

    def test_ledger_outlives_recent_list_and_quarterly_reset(self):
        trader = model.people()[0]
        pid = trader["id"]
        account = model.new_account(trader, 1)
        accounts = {pid: account}
        ledger = Ledger(self.store)
        ledger.save(accounts, at=1)
        order = dict(target=0.04, mood="小心", bias="试探", text="小额观察", plan="等待确认")
        expected = []
        for day in range(1, 97):
            ts = day * model.DAY + 1
            visit = model.execute(trader, account, {"BTC": 100 + day}, "BTC", order, ts)
            ledger.save(accounts, pid=pid, event=visit, at=ts)
            expected.insert(0, deepcopy(visit))
        self.assertEqual(len(account["history"]), 40)
        self.assertEqual(account["cycles"], 1)
        ledger = self.restart()
        self.assertEqual(self.store.get("accounts", {}), accounts)
        rows = ledger.recent(pid, 12)
        # A new decision while scrolling must not shift or repeat the second page.
        visit = model.execute(trader, account, {"BTC": 198}, "BTC", order, ts + 1)
        ledger.save(accounts, pid=pid, event=visit, at=ts + 1)
        while page := ledger.recent(pid, limit=12, before=rows[-1]["id"]):
            rows.extend(page)
        self.assertEqual([r["event"] for r in rows], expected)
        self.assertEqual(ledger.summary()["decisions"], 97)
        self.assertEqual(ledger.recent(pid, before=1), [])

    def test_seed_and_live_can_share_a_close_but_live_retry_cannot_change_side(self):
        ledger = Ledger(self.store)
        history = [event(99, seed=True)]
        account = {"p01": dict(history=history)}
        ledger.save(account, at=99)
        current = event(99)
        history.insert(0, current)
        self.assertTrue(ledger.save(account, at=99, pid="p01", event=current))
        self.assertFalse(ledger.save(account, at=99, pid="p01", event=dict(current, action="buy")))
        self.assertEqual(ledger.summary(), dict(decisions=2, seeds=1, lastSaved=99))
        self.assertEqual([r["event"] for r in ledger.recent("p01")], history)

    def test_old_signal_not_emitted_twice_on_upgrade(self):
        first = dict(
            direction="long", phase="极端恐惧", judge="rules", ts=123, level="弱", flow=dict(watch=False)
        )
        self.store.log("BTC", first)
        self.assertEqual(self.store.last_identity("BTC"), ("long", "极端恐惧", "rules", "弱", False))
        self.assertEqual(self.store.last_identity("MU"), ())

    def test_bad_pagination_and_unpaired_writes(self):
        ledger = Ledger(self.store)
        for kwargs in [
            dict(before=-1),
            dict(before=2**63),
            dict(limit=True),
            dict(limit=0),
            dict(limit=201),
        ]:
            with self.assertRaises(ValueError):
                ledger.recent("p01", **kwargs)
        for kwargs in [dict(pid="p01"), dict(event=event(1)), dict(pid="p02", event=event(1))]:
            with self.assertRaises(ValueError):
                ledger.save({"p01": {}}, at=1, **kwargs)
        self.assertEqual(self.store.get("accounts", None), None)

    def test_checkpoint_failure_rolls_back_event_and_account(self):
        ledger = Ledger(self.store)
        original = {"p01": dict(next=5, history=[])}
        ledger.save(original, at=2)
        self.store.db.execute(
            """CREATE TEMP TRIGGER deny_write BEFORE UPDATE ON kv
               WHEN NEW.key='ledger:lastSaved' BEGIN SELECT RAISE(ABORT, 'test rollback'); END"""
        )
        with self.assertRaises(sqlite3.IntegrityError):
            ledger.save({"p01": dict(next=10, history=[event(5)])}, pid="p01", event=event(5), at=6)
        self.assertEqual(self.store.get("accounts", {}), original)
        self.assertEqual(ledger.summary(), dict(decisions=0, seeds=0, lastSaved=2))
        self.assertFalse(self.store.db.in_transaction)

    def test_abrupt_exit_inside_and_after_commit(self):
        # Exercise WAL recovery without running Python cleanup, including a hard exit
        # after the account and event writes but before the checkpoint commits.
        original = {"p01": dict(next=6, history=[])}
        Ledger(self.store).save(original, at=3)
        child = '''
import os, sys
from leek.ledger import Ledger
from leek.runtime import Storage
store = Storage(sys.argv[1])
ledger = Ledger(store)
if sys.argv[2] == "before":
    store.db.create_function("exit_now", 0, lambda: os._exit(71))
    store.db.execute("""CREATE TEMP TRIGGER stop_write BEFORE UPDATE ON kv
        WHEN NEW.key='ledger:lastSaved' BEGIN SELECT exit_now(); END""")
entry = dict(ts=6, symbol="BTC", action="buy", cycle=0)
ledger.save({"p01": dict(next=9, history=[entry])}, pid="p01", event=entry, at=7)
os._exit(72)
'''
        for phase, code in [("before", 71), ("after", 72)]:
            self.store.db.close()
            proc = subprocess.run(
                [sys.executable, "-c", child, self.folder, phase],
                capture_output=True,
                timeout=25,
                cwd=Path(__file__).resolve().parents[1],
            )
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.open_store()
            ledger = Ledger(self.store)
            self.assertEqual(self.store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            snapshot = self.store.get("accounts", {})
            if phase == "before":
                self.assertEqual(snapshot, original)
                self.assertEqual(ledger.summary(), dict(decisions=0, seeds=0, lastSaved=3))
            else:
                self.assertEqual(snapshot["p01"]["next"], 9)
                self.assertEqual([ledger.recent("p01")[0]["event"]], snapshot["p01"]["history"])
                self.assertEqual(ledger.summary(), dict(decisions=1, seeds=0, lastSaved=7))
