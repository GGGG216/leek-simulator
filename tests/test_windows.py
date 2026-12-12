"""Offline behavior, sampling, point-in-time and local activity tests for v0.3."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import activity, agents, crowd, harness, model, runtime, windows
from tests.test_flow_control import bars
from tests.test_model import START, _market
from tests.test_replay import example


def voters(n=10):
    return [
        dict(
            id=f"p{i + 1:02d}",
            archetype=("herd", "technical")[i % 2],
            action="hold",
            weight=0.0,
            delta=0.0,
            before=0.0,
            longDelta=0.0,
            headroom=0.3,
            ts=START,
            attention="关注",
            confidence="低" if i < 6 else "中",
            barrier="等确认",
            bias="中性",
            engine="deepseek",
            text="等等",
        )
        for i in range(n)
    ]


def add(v, amount):
    v.update(delta=amount, longDelta=amount, weight=amount, action="buy")


class SeparatingInterestAndConfidence(TestCase):
    def test_fear_with_positive_day_and_week(self):
        x = runtime.observed([dict(b, complete=True) for b in _market([101, 102, 103, 104, 106], 150)])[
            -1
        ]
        self.assertTrue(x["ret1"] > 0 and x["ret5"] > 0)
        group = voters()
        add(group[-1], 0.05)
        right = model.judge(group, x, START)
        self.assertEqual((right["phase"], right["direction"]), ("极端恐惧", "long"))
        self.assertEqual(right["crowd"]["waiting"], 9)
        self.assertEqual(model.judge(group, x, START, legacy=True)["direction"], "wait")
        self.assertEqual(model.judge(group, x, START, stale=True)["direction"], "wait")
        prompts = []

        def ask(prompt):
            prompts.append(prompt)
            return dict(direction="wait", reason="持仓未证实", invalidation="样本过少")

        review = agents.review(right, group, x, "", ask=ask, live=True)
        self.assertIn("live-crowd-review", prompts[0])
        self.assertIn('"confidence":"低"', prompts[0])
        self.assertEqual(review["direction"], "wait")
        self.assertIn("复核否决", review["reason"])

    def test_fear_requires_real_small_additions(self):
        group = voters()
        for size, expect in [(0, False), (0.001, False), (0.002, True), (0.05, True), (0.051, False)]:
            with self.subTest(size=size):
                add(group[-1], size)
                self.assertEqual(crowd.measure(group, START)["phase"] == crowd.FEAR, expect)
        for v in group[-4:]:
            add(v, 0.02)
        self.assertEqual(crowd.measure(group, START)["phase"], "未共振")
        for v in group[-4:]:
            v.update(before=-0.1, longDelta=0)
        self.assertEqual(crowd.measure(group, START)["buyers"], 0)

    def test_voluntary_waiting_and_exits_differ(self):
        group = voters()
        for v in group[:5]:
            v.update(attention="淡出", barrier="兴趣消退")
        self.assertNotEqual(crowd.measure(group, START)["phase"], crowd.LOST)
        group[5].update(attention="淡出", barrier="兴趣消退")
        result = crowd.measure(group, START)
        self.assertEqual((result["phase"], result["waiting"], result["lost"]), (crowd.LOST, 4, 6))
        for v in group:
            v["archetype"] = "herd"
        self.assertNotEqual(crowd.measure(group, START)["phase"], crowd.LOST)
        self.assertEqual(crowd.measure([], START)["phase"], "样本不足")

    def test_exclude_mechanical_holds_and_errors(self):
        group = voters()
        group[0]["constraint"] = "最小调仓幅度"
        group[1]["headroom"] = 0.019
        group[2]["brake"] = "额度不足"
        group[3]["modelStatus"] = "refusal"
        group[4]["modelStatus"] = "quota"
        c = crowd.measure(group, START)
        self.assertEqual((c["sample"], c["waiting"], c["excluded"]), (8, 5, 2))
        group[5]["modelStatus"] = "error"
        self.assertEqual(crowd.measure(group, START)["phase"], "样本不足")

    def test_waiting_for_pullback_does_not_count_as_fear(self):
        group = voters()
        for v in group[:4]:
            v.update(barrier="等回调")
        add(group[-1], 0.02)
        self.assertEqual(crowd.measure(group, START)["phase"], "未共振")
        c = crowd.measure(group, START, rally=True)
        self.assertEqual((c["phase"], c["low"], c["missed"]), (crowd.GRIND, 2, 4))
        self.assertFalse(crowd.post_rally([]))
        rows = runtime.observed(
            [dict(x, complete=True) for x in _market([101, 103, 105, 107, 109] + [109] * 6, 130)]
        )
        self.assertTrue(crowd.post_rally(rows))
        self.assertFalse(crowd.post_rally(rows[:-6]))

    def test_exclude_stale_future_repeat_and_same_style(self):
        group = voters()
        add(group[-1], 0.02)
        other = [
            dict(group[0], ts=START - 20, attention="淡出"),
            dict(group[0], ts=START + 1, attention="淡出"),
            dict(group[-1], id="old", ts=START - model.DAY - 1),
        ]
        self.assertEqual(crowd.measure(other + group, START)["phase"], crowd.FEAR)
        for v in group:
            v["archetype"] = "herd"
        self.assertEqual(crowd.measure(group, START)["phase"], "未共振")

    def test_quota_fallback_cannot_replace_real_decision(self):
        person = model.people()[0]
        a = model.new_account(person, START)
        v = dict(voters()[0], behavior="attention", cycle=0, symbol="BTC")
        a["last_model"]["BTC"] = v
        a["last"]["BTC"] = dict(v, engine="rules", modelStatus="quota", ts=START + 10)
        g = runtime.live_panel([person], {person["id"]: a}, "BTC", START + 10, "attention", True)
        self.assertEqual([r["engine"] for r in g], ["deepseek"])
        self.assertFalse(
            runtime.live_panel(
                [person], {person["id"]: a}, "BTC", START + model.DAY + 2, "attention", True
            )
        )


class WindowTests(TestCase):
    def test_sampling_does_not_use_labels_or_future_data(self):
        tape = bars("2026-03-01", length=135)
        today = tape[124]
        item = example(today["ts"])
        next_post = dict(example(today["ts"] + model.DAY), title="FUTURE_POST")
        jobs, other = [], []
        subset = {today["date"]}
        a = windows.walk("BTC", tape, [item, next_post], samples=subset, pending=jobs)
        b = windows.walk("BTC", tape[:125], [item], samples=subset, pending=other, enhanced=True)
        self.assertTrue(jobs)
        self.assertEqual([job[-1] for job in jobs], [job[-1] for job in other])
        self.assertEqual([r["originalRule"] for r in b], [r["rule"] for r in a[: len(b)]])
        self.assertEqual((b[-1]["freshComments"], b[-1]["freshPosts"]), (1, 1))
        for job in jobs:
            # All five generic vignettes appear in every persona. Verify only the
            # trial-specific message, then separately test label invariance.
            prompt = job[-1].split(model.skill(job[3]["id"]), 1)[1]
            for word in [
                "FUTURE_POST",
                "FUTURE_REPLY",
                "无人问津",
                "上涨后磨盘",
                "极端恐惧",
                today["date"],
            ]:
                self.assertNotIn(word, prompt)
            self.assertIn("观察到的评论", prompt)
        self.assertEqual(a[-1]["freshComments"], 0)

    def test_relabeling_does_not_change_answers_or_sampling(self):
        folder = model.ROOT / "data"
        if not (folder / "windows/news/BTC.json").is_file():
            self.skipTest("optional replay snapshots")
        _, jobs = windows.prepare(folder)
        corrected = tuple(
            (s, start, end, "旧标签" if label != "反弹跟踪" else label)
            for s, start, end, label in windows.PERIODS
        )
        with patch.object(windows, "PERIODS", corrected):
            _, control = windows.prepare(folder)
        self.assertEqual(len(jobs), 120)
        self.assertEqual([job[-1] for job in jobs], [job[-1] for job in control])

    def test_archived_labels_and_separate_sensitivity(self):
        with TemporaryDirectory() as tmp:
            report = runtime.windows_at(tmp)
            self.assertIsNone(runtime.windows_at(tmp, True))
        ps = report["periods"]
        self.assertEqual(
            [p["label"] for p in ps], ["无人问津", "上涨后磨盘", "上涨后磨盘", "极端恐惧", "反弹跟踪"]
        )
        self.assertEqual([len(p["days"]) for p in ps], [5, 42, 25, 7, 8])
        self.assertEqual([d["freshComments"] for d in ps[0]["days"]], [0, 0, 1, 0, 2])
        self.assertEqual(ps[3]["days"][0]["date"], "2026-11-23")
        d = ps[0]["days"][-1]
        self.assertEqual(d["model"]["phase"], "未共振")
        self.assertEqual(d["relaxedModel"]["phase"], crowd.FEAR)
        self.assertEqual(sum(report["stats"].values()), 120)
        self.assertEqual(sum(bool(d["model"]) for p in ps for d in p["days"]), 9)

    def test_empty_cache_never_calls_model(self):
        job = ("BTC", "2026-06-30", START, model.people()[0], {}, {}, "cached test")
        with TemporaryDirectory() as tmp, patch.object(harness, "ask") as ask:
            with self.assertRaises(FileNotFoundError):
                windows.answer(job, Path(tmp) / "windows/answers", False)
            ask.assert_not_called()

    def test_activity_requires_complete_comparable_counts(self):
        tape = bars("2026-06-01", length=25)
        stream = deepcopy(tape)
        counts = {("BTC", "平台", r["date"]): 2 for r in tape[:20]}
        counts["BTC", "平台", tape[20]["date"]] = 0
        counts["BTC", "平台", tape[21]["date"]] = None
        counts["BTC", "平台", tape[22]["date"]] = 1
        counts["BTC", "未来", tape[-1]["date"]] = 100
        activity.attach(stream, "BTC", tape, counts)
        self.assertEqual(len(stream[20]["activity"]), 1)
        today = stream[20]["activity"][0]
        self.assertEqual((today["status"], today["ratio"]), ("当日零回复", 0))
        self.assertEqual(stream[21]["activity"][0]["status"], "未完整覆盖")
        self.assertIsNone(stream[22]["activity"][0]["ratio"])
        self.assertIsNone(stream[23]["activity"][0]["replies"])

    def test_activity_csv_is_explicit_about_gaps(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "private-comments/activity.csv"
            path.parent.mkdir()
            header = ",".join(activity.FIELDS) + "\n"
            path.write_text(
                header + "BTC,2026-06-26,平台,complete,0\nBTC,2026-06-27,平台,gap,\n", encoding="utf8"
            )
            self.assertEqual(list(activity.load(tmp).values()), [0, None])
            for bad in ("complete,-1", "gap,0", "complete,", "gap,2"):
                path.write_text(header + f"BTC,2026-06-26,平台,{bad}\n", encoding="utf8")
                with self.assertRaises(ValueError):
                    activity.load(tmp)
