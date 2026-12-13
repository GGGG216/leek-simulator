"""Single-pass DSH samples at fixed BTC cutoffs. No post-cutoff prices enter the trader."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import agents, crowd, harness, model, probe, replay, runtime, trend_crowd, windows
from .model import ROOT

DATES = ("2026-10-15", "2026-10-25", "2026-12-04")


def prepare(folder):
    jobs = []
    bars = probe.read(folder / "replay/bars/BTC.json")
    history = windows.walk(
        "BTC",
        [b for b in bars if b["date"] <= DATES[-1]],
        items=(),
        enhanced=True,
        dynamic=True,
        with_verdict=True,
        pending=jobs,
        samples=set(DATES),
    )
    prefix = (ROOT / "skills/watch/SKILL.md").read_text(encoding="utf8") + "\n"
    tasks = [(*j[:-1], prefix + j[-1]) for j in jobs]
    if Counter(j[1] for j in tasks) != dict(zip(DATES, [13, 13, 9])):
        raise ValueError("账户到期样本已变化，暂停模型抽查")
    return tasks, {r["date"]: r["verdict"]["phase"] for r in history if r["date"] in DATES}


def _review(signal, votes, x, folder, online):
    if signal["direction"] == "wait":
        return None

    def ask(prompt):
        path = folder / "reviews" / (probe.sha(prompt) + ".json")

        def submit():
            try:
                return dict(response=harness.ask(prompt))
            except (RuntimeError, ValueError, OSError):
                return dict(response=None)

        result = replay.cached(path, submit, offline=not online)
        if result["response"] is None:
            raise RuntimeError("复核未完成")
        return result["response"]

    try:
        out = agents.review(signal, votes, x, "", ask=ask, live=True)
        return {k: out.get(k) for k in ("direction", "level", "reason", "modelNote", "invalidation")}
    except (RuntimeError, ValueError, TypeError, KeyError):
        return {"direction": None, "reason": "复核失败"}


def run(folder, online=False):
    tasks, controls = prepare(folder)
    if online and not harness.available():
        raise RuntimeError("请先配置 DeepSeek Harness")
    cache = folder / "trend"
    groups = {d: [] for d in DATES}
    statuses = Counter()
    parsed = Counter()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i, (job, answer) in enumerate(
            zip(tasks, pool.map(lambda j: windows.answer(j, cache / "answers", online), tasks)), 1
        ):
            status, vote = answer
            statuses[status] += 1
            if status == "ok":
                raw = probe.read(cache / "answers" / (probe.sha(job[-1]) + ".json"))["answer"]
                parsed[agents.watch_choice(raw.get("nextWatch")) or "无法识别"] += 1
                # Do not change the exact input that the first reviewer saw.
                if raw.get("nextWatch") in ("常看", "搁置", "休息", "移除"):
                    vote["nextWatch"] = raw["nextWatch"]
                groups[job[1]].append(vote)
            if online and i % 5 == 0:
                print(i, statuses, flush=True)
    historic, _ = trend_crowd.historical_votes(folder)
    groups["2026-11-26"] = historic["0100.HK", "2026-11-26"]
    results = []
    for d, votes in groups.items():
        s = "BTC" if d in DATES else "0100.HK"
        bars = probe.read(folder / "replay/bars" / (s + ".json"))
        rows = runtime.observed(replay.prefix(bars, d))
        x = rows[-1]
        signal = model.judge(votes, x, x["ts"], rally=crowd.post_rally(rows))
        dip = next(p for p in signal["phases"] if p["name"] == "阴跌")
        result = dict(
            symbol=s,
            date=d,
            valid=len(votes),
            counts=signal["counts"],
            low=signal["crowd"]["low"],
            waiting=signal["crowd"]["waiting"],
            lost=signal["crowd"]["lost"],
            buyers=signal["crowd"]["buyers"],
            watch=dict(Counter(v.get("nextWatch", "非标准或缺失") for v in votes)),
            observations=signal.get("observations", []),
            phase=signal["phase"],
            direction=signal["direction"],
            level=signal["level"],
            score=signal["score"] if signal["direction"] != "wait" else None,
            dipBuyers=dip.get("people", 0),
            dipAdds=dip.get("riskOn", 0),
            control=controls.get(d),
            review=_review(signal, votes, x, cache, online),
        )
        results.append(result)
    return dict(status=dict(statuses), normalizedWatch=dict(parsed), days=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="重现三次行情抽查及候选复核")
    parser.add_argument(
        "--online", action="store_true", help="仅补齐本组缺失任务，最多 35 人次、4 次复核"
    )
    report = run(ROOT / "data", parser.parse_args().online)
    replay.save(ROOT / "docs/trend-probe.json", report)
    for r in report["days"]:
        print(r["date"], r["valid"], r["phase"], r["score"], (r["review"] or {}).get("direction"))
