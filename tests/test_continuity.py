"""Whole simulation with a controlled market clock, no live API or Harness calls."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import harness, market, model, runtime
from tests.test_replay import series

NOW = 1_800_000_000


class ContinuityTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name
        self.pool = ThreadPoolExecutor(4)
        self.addCleanup(self.pool.shutdown)
        self.clock = patch.object(runtime.time, "time", return_value=NOW)
        self.time = self.clock.start()
        self.addCleanup(self.clock.stop)
        self.down = set()
        self.bars = series()
        for i, b in enumerate(reversed(self.bars)):
            b["ts"] = NOW - i * model.DAY
        source = patch.object(market, "fetch", side_effect=self.feed)
        self.fetch = source.start()
        self.addCleanup(source.stop)
        self.app = self.open()

    def open(self, *, offline=False):
        app = runtime.Runtime(self.folder, limit=0, offline=offline)
        self.addCleanup(app.close)
        return app

    def feed(self, s):
        if s in self.down:
            raise market.MarketError("test disconnect")
        return self.bars

    def poll(self, app=None):
        app = app or self.app
        delay = app.poll_market(self.pool, 0)
        app.render()
        return delay

    def single(self):
        self.poll()
        person = dict(self.app.persons[0], symbols=["BTC"])
        self.app.persons = [person]
        self.app.accounts = {"p01": model.new_account(person, NOW)}
        self.app.ledger.save(self.app.accounts, at=NOW)

    def test_restart_blocks_cached_tape_and_restores_once(self):
        self.poll()
        app = self.app
        app.simulate(NOW)
        app.render()
        p = app.accounts["p01"]
        self.assertEqual(p["visits"], 1)
        self.assertGreater(len(app.ledger.recent("p01", 150)), 40)
        ledger = app.ledger.summary()
        self.assertGreater(ledger["seeds"], 0)
        self.assertGreater(ledger["decisions"], ledger["seeds"])
        signals = list(app.store.db.execute("SELECT symbol,ts FROM signals ORDER BY symbol"))
        self.assertTrue(signals)
        self.assertTrue(app.store.claim(NOW, 5))
        original = deepcopy(app.accounts)
        self.assertTrue(app.close())
        self.assertTrue(app.close())
        app = self.open()
        self.assertEqual(app.snapshot["health"]["state"], "starting")
        self.assertTrue(app.snapshot["health"]["restored"])
        self.assertEqual(app.snapshot["health"]["lastSync"], NOW)
        self.assertTrue(all(r["stale"] and r["bars"] for r in app.snapshot["assets"]))
        self.assertEqual(app.store.used(NOW), 1)
        app.simulate(NOW)
        self.assertEqual(app.accounts, original)
        self.time.return_value = NOW + 1
        self.poll(app)
        app.simulate(NOW + 1)
        self.assertEqual(app.accounts["p01"], original["p01"])
        self.assertEqual(app.ledger.summary(), ledger)
        self.assertEqual(
            list(app.store.db.execute("SELECT symbol,ts FROM signals ORDER BY symbol")), signals
        )

    def test_initial_outage_has_no_accounts_or_calls_then_auto_resume(self):
        app = self.app
        self.down = set(model.ASSETS)
        app.limit = 8
        with patch.object(harness, "ask", side_effect=AssertionError("no network")):
            for delay in (5, 10, 20, 40, 60, 60):
                self.assertEqual(self.poll(), delay)
                app.simulate(NOW)
                self.assertEqual(app.snapshot["health"]["state"], "paused")
                self.assertEqual(app.snapshot["health"]["retryAt"], NOW + delay)
                self.assertEqual(app.store.used(NOW), 0)
                self.assertFalse(app.accounts or app._online.is_set())
        app.limit = 0
        self.down.clear()
        self.assertEqual(self.poll(), 60)
        app.simulate(NOW)
        self.assertEqual(app.snapshot["health"]["state"], "online")
        self.assertEqual(len(app.accounts), 24)

    def test_overdue_visits_do_not_replay_the_outage(self):
        self.single()
        app = self.app
        self.down = set(model.ASSETS)
        before = deepcopy(app.accounts)
        self.poll()
        for minute in (1, 2, 10, 3000):
            self.time.return_value = NOW + minute * 60
            app.simulate(self.time.return_value)
            app.render()
            self.assertEqual(app.accounts, before)
            self.assertEqual(app.ledger.summary()["decisions"], 0)
            self.assertFalse(any(x["signal"]["direction"] != "wait" for x in app.snapshot["assets"]))
        self.down.clear()
        self.bars[-1]["ts"] = self.time.return_value
        self.poll()
        for _ in range(2):
            app.simulate(self.time.return_value)
        self.assertEqual(app.accounts["p01"]["visits"], 1)
        self.assertEqual(app.ledger.summary()["decisions"], 1)
        self.assertEqual(app.ledger.recent("p01")[0]["event"]["ts"], self.time.return_value)

    def test_partial_failure_suspends_only_affected_portfolios(self):
        app = self.app
        self.down = {"BTC"}
        self.poll()
        self.assertEqual(app.snapshot["health"]["state"], "partial")
        self.assertEqual(app.snapshot["health"]["available"], 8)
        app.persons = [dict(p, symbols=["BTC", "MU"]) for p in app.persons[:2]]
        app.accounts = {p["id"]: model.new_account(p, NOW) for p in app.persons}
        held = app.accounts["p01"]
        held["lots"]["BTC"] = dict(entry=20, qty=1, opened=NOW)
        held["started"] = NOW - 100 * model.DAY
        original = deepcopy(held)
        app.simulate(NOW)
        self.assertEqual(held, original)
        self.assertEqual(app.accounts["p02"]["history"][0]["symbol"], "MU")
        self.assertEqual(app.ledger.summary()["decisions"], 1)

    def test_task_crossing_outage_cannot_write_or_fall_back(self):
        self.single()
        app = self.app
        app.limit = 8
        before = deepcopy(app.accounts)

        def drop(prompt, *, stop):
            self.down = set(model.ASSETS)
            self.poll()
            self.assertTrue(stop.is_set())
            self.down.clear()
            self.poll()
            raise harness.Cancelled()

        with patch.object(harness, "ask", side_effect=drop):
            app.simulate(NOW)
        self.assertEqual(app.call_status, "cancelled")
        self.assertEqual(app.accounts, before)
        self.assertEqual(app.store.used(NOW), 1)
        self.assertEqual(app.ledger.summary()["decisions"], 0)
        self.assertEqual(app.ai_backoff, 0)

    def test_model_backoff_survives_restart_does_not_create_paper_order(self):
        self.single()
        app = self.app
        app.limit = 5
        with patch.object(harness, "ask", side_effect=RuntimeError("timeout")) as ask:
            app.simulate(NOW)
            app.simulate(NOW)
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(app.accounts["p01"]["visits"], 0)
            self.assertEqual(app.ledger.summary()["decisions"], 0)
            self.assertEqual(app.store.used(NOW), 1)
            # Keep a full roster for the dashboard after reopening.
            for p in model.people()[1:]:
                app.accounts[p["id"]] = model.new_account(p, NOW)
            app.ledger.save(app.accounts, at=NOW)
            app.close()
            restored = self.open()
            restored.limit = 5
            self.poll(restored)
            restored.simulate(NOW)
            self.assertEqual(restored.ai_backoff, NOW + 180)
            self.assertEqual(ask.call_count, 1)
            self.assertEqual(restored.store.used(NOW), 1)

    def test_live_save_rollback_preserves_memory_and_schedule(self):
        self.single()
        app = self.app
        before = deepcopy(app.accounts)
        with patch.object(app.ledger, "save", side_effect=runtime.sqlite3.OperationalError("full")):
            with self.assertRaises(runtime.sqlite3.OperationalError):
                app.simulate(NOW)
        self.assertEqual(app.accounts, before)
        self.assertEqual(app.store.get("accounts", {}), before)
        self.assertEqual(app.ledger.summary()["decisions"], 0)
        app.simulate(NOW)
        self.assertEqual(app.ledger.summary()["decisions"], 1)

    def test_expired_poll_and_future_quote_remain_inactive(self):
        self.single()
        self.time.return_value = NOW + 121
        self.app.simulate(NOW + 121)
        self.app.render()
        self.assertEqual(self.app.snapshot["health"]["state"], "paused")
        self.bars[-1]["ts"] = NOW + 122
        self.poll()
        self.assertEqual(self.app.snapshot["health"]["available"], 0)
        self.assertFalse(self.app.accounts["p01"]["visits"])

    def test_offline_viewer_makes_no_changes_to_cache_or_accounts(self):
        self.poll()
        app = self.app
        app.simulate(NOW)
        accounts = deepcopy(app.accounts)
        saved = app.ledger.summary()
        app.close()
        viewer = self.open(offline=True)
        self.assertEqual(viewer.snapshot["health"]["state"], "offline")
        self.assertEqual(viewer.ledger.summary(), saved)
        viewer.start()
        viewer.simulate(NOW + 90000)
        self.assertFalse(viewer._workers)
        self.assertEqual(viewer.accounts, accounts)
        self.assertEqual(viewer.ledger.summary(), saved)
        self.assertTrue(all(a["signal"]["direction"] == "wait" for a in viewer.snapshot["assets"]))
        self.assertEqual(self.fetch.call_count, 9)
