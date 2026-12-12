import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from leek import agents, harness, replay
from leek.model import DAY
from leek.runtime import Storage, observed

BASE = 1767225600


def series(n=75):
    from datetime import date, timedelta

    return [
        dict(
            ts=BASE + i * DAY,
            date=str(date(2026, 1, 1) + timedelta(days=i)),
            open=100 + i,
            high=103 + i,
            low=98 + i,
            close=101 + i,
            volume=10000,
            complete=True,
            source="fixture",
        )
        for i in range(n)
    ]


def example(ts):
    return dict(
        id="news1",
        sector="crypto",
        source="fixture",
        title="原文标题",
        symbols=["BTC"],
        url="https://example.com/article",
        ts=ts - 100,
        comments=[
            dict(url="https://example.com/1", ts=ts - 20, author="A", text="观察到的评论"),
            dict(url="https://example.com/2", ts=ts + 1, author="B", text="FUTURE_REPLY"),
        ],
    )


class ReplayTests(TestCase):
    def test_invisible_future(self):
        bars = series()
        d = bars[65]["date"]
        ts = bars[65]["ts"]
        early = example(ts)
        late = dict(example(ts + 1000), title="FUTURE_NEWS", id="n2", url="https://example.com/b")
        bars[-1]["close"] = 99999999999
        calls = []

        def spy(prompt):
            calls.append(prompt)
            if "name: desk-crypto" in prompt:
                return dict(brief="观察摘要")
            if "name: crowd-review" in prompt:
                return dict(direction="wait", reason="暂缓", invalidation="反证")
            return dict(target=0, mood="平静", bias="中性", plan="等量", text="暂不动")

        truncated = observed(replay.prefix(bars, d))
        with patch("leek.agents.skill", return_value="test"):
            first = replay.observe("BTC", truncated, [early, late], "crypto", spy)
            clean = deepcopy(early)
            clean["comments"].pop()
            second = replay.observe("BTC", truncated, [clean], "crypto", spy)
        self.assertEqual(first, second)
        self.assertEqual(first["comments"], 1)
        self.assertIn("观察到的评论", str(calls))
        self.assertNotIn("FUTURE_", str(calls))
        self.assertNotIn("99999999999", str(calls))
        self.assertNotIn("expected", str(calls))
        self.assertTrue(all(v["ts"] <= ts for v in first["votes"]))
        self.assertEqual(len({v["id"] for v in first["votes"]}), len(first["votes"]))

    def test_partial_and_short_history(self):
        rows = series()
        rows[-1]["complete"] = False
        with self.assertRaises(ValueError):
            replay.prefix(rows, rows[-1]["date"])
        with self.assertRaises(ValueError):
            replay.prefix(rows, rows[5]["date"])
        with self.assertRaises(ValueError):
            replay.mark(rows, rows[-6]["date"])

    def test_trade_at_next_open(self):
        bars = series()
        result = replay.mark(bars, bars[-6]["date"])
        self.assertEqual(result["entry"], bars[-5]["open"])
        self.assertEqual(result["exit"], bars[-1]["close"])

    def test_gate_no_substitution(self):
        c = replay.CASES[0]
        base = dict(
            final=dict(direction="long", judge="deepseek"),
            votes=[{"engine": "deepseek"}] * 10,
            news=3,
            comments=3,
            evidence=[],
            provisional={"direction": "long"},
            desk={"engine": "deepseek"},
            fingerprint="x",
        )
        self.assertTrue(replay.score(c, base, {"ret": 0.02})["passed"])
        self.assertFalse(replay.score(c, base, {"ret": 0.001})["passed"])
        for change in [
            dict(news=0),
            dict(comments=0),
            dict(votes=[]),
            dict(desk={"engine": "rules"}),
            dict(final=dict(direction="long", judge="rules")),
            dict(final=dict(direction="wait", judge="deepseek")),
        ]:
            self.assertFalse(replay.score(c, {**base, **change}, {"ret": 0.1})["passed"])

    def test_no_model_override(self):
        fake = dict(direction="wait", phases=[], reason="样本少")
        under = agents.review(fake, [{}], {}, "", ask=lambda _: {"direction": "long"})
        self.assertEqual(under["direction"], "wait")

    def test_cache_cannot_prompt_when_offline(self):
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "x.json"
            with self.assertRaises(FileNotFoundError):
                replay.cached(file, lambda: self.fail("network"), True)
            replay.save(file, {"status": "ok"})
            self.assertEqual(replay.cached(file, lambda: self.fail("network"), True), {"status": "ok"})

    def test_budget_persists_and_rolls(self):
        with TemporaryDirectory() as tmp:
            store = Storage(tmp)
            self.assertTrue(store.claim(BASE, 1))
            store.db.close()
            store = Storage(tmp)
            self.assertFalse(store.claim(BASE + 10, 1))
            self.assertTrue(store.claim(BASE + DAY, 1))
            store.db.close()

    def test_credential_and_output_safety(self):
        self.assertEqual(harness.parse('```json\n{"a": 1}\n```'), {"a": 1})
        for x in ("[]", "not JSON", json.dumps({"k": "sk-" + "0" * 20})):
            with self.assertRaises(RuntimeError):
                harness.parse(x)
