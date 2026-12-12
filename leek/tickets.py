"""Exploratory, independent paper order test. No brokerage connection."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

from . import agents, harness, probe, replay
from .flow import action, sign
from .model import ROOT, execute, weight


def run(folder, online=False):
    ts = probe.trials(folder)
    if len(ts) != 38:
        raise ValueError("测试需要原版 38 组快照")
    if online and not harness.available():
        raise RuntimeError("找不到 DeepSeek Harness 或凭据")
    cases = {c.symbol: c for c in replay.CASES}

    def one(t):
        p, a, s, prices = t.person, deepcopy(t.account), t.symbol, t.prices
        raw = probe.record(folder, "order", t.order_prompt, online)
        result = dict(status=raw["status"])
        if raw["status"] == "ok":
            out = raw["answer"]
            try:
                decision = agents.order_decision(p, out, weight(a, prices, s))
                v = execute(p, a, prices, s, decision, t.ts, "deepseek")
                result.update(
                    v,
                    id=p["id"],
                    change=sign(v["delta"]),
                    fill=action(v),
                )
            except (KeyError, ValueError, TypeError, OverflowError):
                result["status"] = "error"
        return dict(t.identity(), ticket=result)

    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(one, ts))
    results = dict(
        total=probe.stats(rows, "ticket"),
        cases=[
            dict(symbol=s, **probe.stats([r for r in rows if r["symbol"] == s], "ticket")) for s in cases
        ],
        rows=rows,
    )
    replay.save(folder / "experiment" / "tickets.json", results)
    print(results["total"])
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="追加实验 C，默认离线")
    parser.add_argument("--online", action="store_true", help="至多 38 个 DeepSeek 任务")
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    try:
        run(args.data, args.online)
    except (OSError, ValueError, RuntimeError) as e:
        parser.error(str(e))
