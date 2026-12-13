"""Offline simulation of pre-market decisions and stored re-entry plans."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from leek import model, watch

DAY = model.DAY
T = 1_800_000_000


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.p = dict(model.people()[0], symbols=["BTC", "MU"])
        self.a = model.new_account(self.p, T)

    def decide(self, ts=T, s="BTC", intent=None, **extra):
        event = dict(ts=ts, symbol=s, nextWatch=intent, engine="deepseek", action="hold", bias="中性")
        event.update(extra)
        watch.after(self.p, self.a, event)

    def snapshot(self, ts=T):
        return watch.present(self.p, self.a, ts)

    def test_old_accounts_initially_have_every_original_symbol(self):
        a = deepcopy(self.a)
        p = deepcopy(self.p)
        self.assertEqual(self.snapshot()["active"], p["symbols"])
        self.assertEqual(self.a, a)
        self.assertEqual(watch.before(self.p, self.a, T), p["symbols"])
        self.decide(intent="移除")
        self.assertEqual(self.p, p)
        self.assertEqual(self.snapshot()["active"], ["MU"])
        self.assertEqual(self.snapshot()["removed"], ["BTC"])
        self.assertEqual(self.snapshot()["states"]["BTC"]["source"], "deepseek")
        view = self.snapshot()
        view["states"]["BTC"]["state"] = "active"
        view["history"][0]["reason"] = "伪造"
        self.assertNotEqual(view, self.snapshot())

    def test_timed_reentry_without_price_or_future_observation(self):
        for choice, state in [("移除", "removed"), ("搁置", "snoozed")]:
            with self.subTest(choice=choice):
                self.a = model.new_account(self.p, T)
                self.decide(intent=choice)
                until = self.snapshot()["states"]["BTC"]["until"]
                self.assertGreaterEqual(until - T, DAY * (7 if state == "removed" else 2))
                self.assertEqual(self.snapshot()[state], ["BTC"])
                self.assertEqual(watch.before(self.p, self.a, until - 1), ["MU"])
                # Daily mood, a future article or a subsequent price cannot advance the return.
                self.a["last"]["BTC"] = dict(ts=until + 1, price=123456)
                self.assertEqual(watch.before(self.p, self.a, until), self.p["symbols"])
                seen = self.snapshot(until)
                self.assertEqual(seen["history"][0]["state"], "active")
                self.assertEqual(len(seen["history"]), 2)
                self.assertEqual(self.a["history"], [])
                self.assertEqual(self.a["visits"], 0)

    def test_whole_list_paused_and_recovered_after_restart(self):
        self.decide(intent="移除")
        self.decide(s="MU", intent="搁置")
        wake = self.snapshot()["nextOpen"]
        self.assertEqual(wake, self.snapshot()["states"]["MU"]["until"])
        self.assertEqual(self.a["next"], wake)
        duplicate = json.loads(json.dumps(self.a))
        for now in [T + 1, T + 100, wake - 1, wake]:
            got = watch.before(self.p, self.a, now)
            self.assertEqual(got, watch.before(self.p, duplicate, now))
            self.assertEqual(got, [] if now < wake else ["MU"])
        self.assertEqual(self.a, duplicate)
        self.assertEqual(self.snapshot(wake)["skipped"], 1)

    def test_rest_can_last_days_and_is_not_lost_interest(self):
        self.decide(intent="休息")
        view = self.snapshot()
        until = view["restUntil"]
        self.assertGreaterEqual(until - T, 2 * DAY)
        self.assertEqual(view["active"], ["BTC", "MU"])
        self.assertFalse(view["removed"])
        self.assertEqual(view["nextOpen"], until)
        self.assertEqual(watch.before(self.p, self.a, T + DAY), [])
        self.assertEqual(watch.before(self.p, self.a, until), self.p["symbols"])
        self.assertEqual(self.snapshot(until)["restUntil"], 0)
        self.assertEqual(self.snapshot(until)["history"][0]["state"], "resume")

    def test_position_cannot_be_removed_and_risk_takes_priority(self):
        for qty in [1, -1]:
            with self.subTest(qty=qty):
                self.a = model.new_account(self.p, T)
                self.a["lots"]["BTC"] = dict(qty=qty, entry=250, opened=T)
                original = deepcopy(self.a)
                self.decide(intent="移除")
                e = self.snapshot()["states"]["BTC"]
                self.assertEqual(e["state"], "risk")
                self.assertEqual(watch.before(self.p, self.a, T + 1), ["MU"])
                self.assertEqual(watch.before(self.p, self.a, e["until"]), ["BTC"])
                self.assertEqual(watch.before(self.p, self.a, e["until"], available={"MU"}), ["MU"])
                for k in ("lots", "cash", "history", "last", "visits"):
                    self.assertEqual(self.a[k], original[k])
                self.decide(ts=e["until"], intent="常看")
                self.assertEqual(self.snapshot(e["until"])["risk"], [])

    def test_rest_is_bounded_for_a_held_symbol(self):
        self.a["lots"]["MU"] = dict(qty=1, entry=33, opened=T)
        self.decide(intent="休息")
        wake = self.snapshot()["nextOpen"]
        self.assertLessEqual(wake, T + DAY)
        self.assertEqual(watch.before(self.p, self.a, wake), ["MU"])
        self.decide(ts=wake, s="MU", modelStatus="quota", engine="rules")
        self.assertEqual(self.snapshot(wake)["risk"], ["MU"])
        self.assertEqual(watch.before(self.p, self.a, wake + 1), ["BTC"])

    def test_no_data_or_invalid_model_is_not_a_personal_choice(self):
        for i, status in enumerate(["error", "backoff", "refusal", "quota"]):
            self.assertEqual(watch.before(self.p, self.a, T + i, available=set()), [])
            self.decide(T + i, intent="移除", modelStatus=status, attention="淡出")
        self.assertEqual(self.snapshot()["history"], [])
        self.assertEqual(self.snapshot()["active"], self.p["symbols"])
        self.assertEqual(self.snapshot()["skipped"], 0)

    def test_explicit_choice_beats_tag_and_duplicate_is_idempotent(self):
        self.decide(intent="常看", attention="淡出")
        self.assertEqual(self.snapshot()["active"], self.p["symbols"])
        self.decide(ts=T + 1, attention="淡出")
        stored = deepcopy(self.a)
        self.decide(ts=T + 1, attention="淡出")
        self.assertEqual(self.a, stored)
        self.assertEqual(self.snapshot(T + 1)["removed"], ["BTC"])

    @patch("leek.watch.noise", return_value=0.5)
    def test_rule_patience_counts_daily_not_every_poll(self, _draw):
        for i in range(60):
            self.decide(T + i * 60, engine="rules")
        self.assertEqual(self.snapshot()["history"], [])
        self.decide(T + DAY, engine="rules")
        first = self.snapshot(T + DAY)["states"]["BTC"]
        self.assertEqual(first["state"], "snoozed")
        wake = first["until"]
        watch.before(self.p, self.a, wake)
        self.decide(wake, engine="rules")
        self.decide(wake + DAY, engine="rules")
        self.assertEqual(self.snapshot(wake + DAY)["removed"], ["BTC"])
        self.assertEqual(self.snapshot(wake + DAY)["states"]["BTC"]["source"], "rules")

    @patch("leek.watch.noise", return_value=0.5)
    def test_low_confidence_or_waiting_are_not_abandonment(self, _draw):
        for i in range(20):
            self.decide(T + i * DAY, engine="rules", confidence="低", barrier="等回调")
        self.assertEqual(self.snapshot()["history"], [])

    def test_guard_lookahead_and_pool_membership(self):
        self.decide(intent="搁置")
        with self.assertRaises(ValueError):
            watch.before(self.p, self.a, T - 1)
        with self.assertRaises(ValueError):
            self.decide(s="KO")

    def test_log_bound_and_reset_do_not_rewind_watch_choice(self):
        for i in range(26):
            ts = T + i * 30 * DAY
            self.decide(ts, intent="移除")
            model.reset_if_due(self.p, self.a, {}, ts + DAY)
            self.assertEqual(self.snapshot(ts + DAY)["removed"], ["BTC"])
            watch.before(self.p, self.a, ts + 29 * DAY)
        self.assertEqual(len(self.snapshot()["history"]), 40)
