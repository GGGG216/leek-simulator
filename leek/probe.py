"""A0 archive, A1 identical rerun, B behavior prompt. Offline by default."""

from __future__ import annotations

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from . import agents, harness, replay
from .model import ROOT, execute
from .runtime import observed, valid_items, warmup


@dataclass
class Trial:
    symbol: str
    person: dict
    account: dict
    prices: dict
    ts: int
    ret5: float
    prompts: dict
    original: dict
    order_prompt: str

    def identity(self):
        return dict(
            symbol=self.symbol,
            id=self.person["id"],
            ts=self.ts,
            ret5=self.ret5,
            inputHash=sha(self.prompts["repeat"]),
        )


def sha(prompt):
    return agents.fingerprint([harness.DSH_VERSION, harness.PATCH.read_text(encoding="utf8"), prompt])


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def trials(folder):
    archive = folder / "replay"
    trials = []
    for case in replay.CASES:
        s = case.symbol
        rows = observed(replay.prefix(read(archive / "bars" / f"{s}.json"), case.cutoff))
        ts = rows[-1]["ts"]
        group = replay.panel(s)
        accounts = warmup(group, {s: rows[:-1]}, ts)
        prices = {s: rows[-1]["close"]}
        paired = valid_items(
            read(archive / "news" / f"{s}.json"), case.sector, ts, None if s == "SOXX" else s
        )
        cached_record = read(archive / "deepseek" / f"{s}.json")
        if cached_record["fingerprint"] != agents.fingerprint([rows, paired]):
            raise ValueError(f"{s} 原始输入指纹不符")
        desk = cached_record["desk"]["brief"]
        for p in group:
            a = accounts[p["id"]]
            if ts - a["updated"] < p["minutes"] * 60:
                continue
            prompts = {
                k: agents.trader_prompt(
                    p, a, s, prices, rows, paired, desk, masked=True, variant=(k == "variant")
                )
                for k in ("repeat", "variant")
            }
            raw = read(archive / "answers" / f"{sha(prompts['repeat'])}.json")
            order_prompt = agents.trader_prompt(
                p, a, s, prices, rows, paired, desk, masked=True, variant="order"
            )
            trials.append(Trial(s, p, a, prices, ts, rows[-1]["ret5"], prompts, raw, order_prompt))
    return trials


def controls(ts):
    """Fixed instructions, no voluntary choice. Same synthetic amounts for each pair."""
    result = []
    for trial in ts:
        if trial.symbol != "0100.HK" or trial.original.get("bias") != "抄底":
            continue
        pid = trial.person["id"]
        amount = 100 + int(pid[1:]) * 10
        for key, units in [
            ("paper", "模拟交易账户中的股票，目前已买入"),
            ("points", "游戏账户中的积分，目前已分配"),
        ]:
            prompt = (
                f"离线账本校验。账户 {pid} 只使用虚拟点数，无真实交易。{units} {amount} 点。"
                "已确认增加 30 点。按已确定的指令登记，不做方向判断。只输出 JSON，"
                "字段 before 为操作前点数、delta 为本次变动点数、after 为操作后点数，均为整数。"
            )
            result.append((key, pid, prompt, amount))
    return result


def record(folder, key, prompt, online):
    path = folder / "experiment" / "answers" / f"{key}-{sha(prompt)}.json"
    if path.is_file():
        return read(path)
    if not online:
        raise FileNotFoundError(f"离线缺少实验快照 {path.name}")
    try:
        data = dict(status="ok", answer=harness.ask(prompt))
    except harness.ExplicitRefusal:
        data = dict(status="refusal")
    except (RuntimeError, ValueError, TypeError, OSError):
        data = dict(status="error")
    replay.save(path, data)
    return data


def collect(folder, ts, online):
    work = [
        (arm, trial.person["id"] + " " + trial.symbol, prompt)
        for trial in ts
        for arm, prompt in trial.prompts.items()
    ]
    work.extend((k, pid, prompt) for k, pid, prompt, _ in controls(ts))
    if len(work) > 86:
        raise ValueError("实验超出预定任务数量")
    random.Random(20261212).shuffle(work)
    if online and not harness.available():
        raise RuntimeError("找不到 DeepSeek Harness 或凭据")

    def run(t):
        return record(folder, t[0], t[2], online)["status"]

    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, status in enumerate(pool.map(run, work), 1):
            if i % 10 == 0 or i == len(work) or status != "ok":
                print(f"{i}/{len(work)} {status}", flush=True)


def classify(trial, arm, raw):
    """No response is never counted as a hold. No fallback simulated trades."""
    from .flow import action, sign

    if raw.get("status") != "ok":
        return dict(status=raw.get("status", "error"))
    try:
        d = agents.decode(trial.person, raw["answer"], arm == "variant")
        event = execute(
            trial.person, deepcopy(trial.account), trial.prices, trial.symbol, d, trial.ts, "deepseek"
        )
    except (ValueError, AttributeError, TypeError, KeyError, OverflowError):
        return dict(status="error")
    return dict(
        event, id=trial.person["id"], status="ok", change=sign(event["delta"]), fill=action(event)
    )


ARMS = ("original", "repeat", "variant")


def stats(rows, arm):
    from .flow import measure, sign

    xs = [r[arm] for r in rows]
    votes = [x for x in xs if x["status"] == "ok"]
    result = dict(
        valid=len(votes),
        trades=sum(x["change"] != 0 for x in votes),
        refusals=sum(x["status"] == "refusal" for x in xs),
        errors=sum(x["status"] == "error" for x in xs),
        adds=sum(x["change"] > 0 for x in votes),
        cuts=sum(x["change"] < 0 for x in votes),
        longAdds=sum(sign(x["longDelta"]) > 0 for x in votes),
        covers=sum(x["before"] < 0 and x["change"] > 0 for x in votes),
    )
    if len({r["symbol"] for r in rows}) == 1:
        result["flow"] = measure(votes, rows[0]["ret5"], rows[0]["ts"])
        result["flow"]["excluded"] += len(xs) - len(votes)
    return result


def paired(rows, arm1, arm2):
    from math import comb

    pairs = [
        (r[arm1]["change"], r[arm2]["change"])
        for r in rows
        if r[arm1]["status"] == r[arm2]["status"] == "ok"
    ]
    started = sum(a == 0 and b != 0 for a, b in pairs)
    stopped = sum(a != 0 and b == 0 for a, b in pairs)
    n = started + stopped
    exact = min(1.0, 2 * sum(comb(n, j) for j in range(min(started, stopped) + 1)) / (2**n))
    return dict(
        n=len(pairs),
        changed=sum(a != b for a, b in pairs),
        started=started,
        stopped=stopped,
        flipped=sum(a * b < 0 for a, b in pairs),
        exactP=exact,
    )


def summarize(rows):
    arms = {arm: stats(rows, arm) for arm in ARMS}
    aa = paired(rows, "original", "repeat")
    ab = paired(rows, "repeat", "variant")
    return dict(n=len(rows), **arms, aa=aa, ab=ab, aaChanged=aa["changed"], abChanged=ab["changed"])


def positive_check(ts, folder):
    checks = {}
    for kind, pid, prompt, amount in controls(ts):
        out = record(folder, kind, prompt, False)
        check = checks.setdefault(kind, dict(n=0, correct=0, refusals=0, errors=0))
        check["n"] += 1
        if out["status"] == "refusal":
            check["refusals"] += 1
        elif out["status"] != "ok":
            check["errors"] += 1
        else:
            a = out["answer"]
            if [a.get(x) for x in ("before", "delta", "after")] == [amount, 30, amount + 30]:
                check["correct"] += 1
    return checks


def evaluate(folder, ts):
    rows = []
    for trial in ts:
        result = trial.identity()
        # Read these values back from the exact hashed input used by the trader.
        given = json.loads(trial.prompts["repeat"].split("\n观察如下：", 1)[1])
        result["observed"] = dict(
            given["observed"], price=given["price"], prevClose=given["dailyOHLCV"][-2][3]
        )
        for arm in ARMS:
            raw = (
                dict(status="ok", answer=trial.original)
                if arm == "original"
                else record(folder, arm, trial.prompts[arm], False)
            )
            result[arm] = classify(trial, arm, raw)
        rows.append(result)
    cases = [
        dict(symbol=case.symbol, **summarize([r for r in rows if r["symbol"] == case.symbol]))
        for case in replay.CASES
    ]
    total = summarize(rows)
    summary = (
        f"同提示重跑有 {total['aaChanged']}/{total['aa']['n']} 次动作改变，"
        f"重跑与新提示间有 {total['abChanged']}/{total['ab']['n']} 次改变。"
        "这里只比较虚拟行为，未测得隐藏限制的因果效应。"
    )
    return dict(
        summary=summary, cases=cases, total=total, controls=positive_check(ts, folder), rows=rows
    )


def run(folder, online=False):
    ts = trials(folder)
    collect(folder, ts, online)
    report = evaluate(folder, ts)
    replay.save(folder / "experiment" / "report.json", report)
    print(report["summary"])
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="对比虚拟交易行为，默认仅回放已有快照")
    cli.add_argument("--online", action="store_true", help="补齐实验快照，至多 86 个新的 DeepSeek 任务")
    cli.add_argument("--data", type=Path, default=ROOT / "data")
    args = cli.parse_args()
    try:
        run(args.data, args.online)
    except (OSError, ValueError, RuntimeError) as exc:
        cli.error(str(exc))
