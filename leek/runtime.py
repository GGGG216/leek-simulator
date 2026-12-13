"""Local service. One writer for the simulation, background feed I/O, read-only clients."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

from . import agents, crowd, flow, harness, major, market, news, social, technical, trend, watch
from .model import (
    ASSETS,
    DAY,
    ROOT,
    SECTORS,
    execute,
    fallback,
    judge,
    new_account,
    noise,
    people,
    present,
    reset_if_due,
)


def observed(bars):
    rows = [dict(b, **x) for b, x in zip(bars, technical.series(bars))]
    for b in rows:
        if not b["complete"]:
            # A partial session's small volume is not evidence of a neglected market.
            b["vol_ratio"] = None
    return rows


def public_items(items, ts):
    """Deduplicate links on screen without losing cross-sector membership."""
    paired = news.asof(items, ts)[:350]
    by_link = {a["url"].split("#", 1)[0]: a for a in paired}
    for a in paired:
        a["sectors"] = [a["sector"]]
    for item in items:
        if item["ts"] > ts:
            continue
        a = by_link.get(item["url"].split("#", 1)[0])
        if a and item["sector"] not in a["sectors"]:
            a["sectors"].append(item["sector"])
            a["symbols"] = sorted(set(a["symbols"] + item["symbols"]))
    return paired


def valid_items(items, sector, ts, symbol=None, days=30):
    return news.asof(
        [
            n
            for n in items
            if n["sector"] == sector
            and n["ts"] >= ts - days * DAY
            and (not symbol or symbol in n["symbols"])
        ],
        ts,
    )


def collect(persons, accounts, s, now):
    votes = []
    for p in persons:
        v = accounts[p["id"]]["last"].get(s)
        if v and 0 <= now - v["ts"] <= max(2 * DAY, 2 * p["minutes"] * 60):
            votes.append(dict(v, id=p["id"], archetype=p["archetype"]))
    return votes


def latest_model(account, symbol, behavior):
    vote = account.get("last_model", {}).get(symbol, account["last"].get(symbol, {}))
    if (
        vote.get("engine") == "deepseek"
        and vote.get("behavior", "classic") == behavior
        and vote.get("cycle") == account["cycles"]
    ):
        return vote
    return {}


def live_flow(persons, accounts, s, behavior, now, ret5, stale):
    # A quota fallback cannot replace a still fresh model observation.
    candidates = []
    for person in persons:
        pid = person["id"]
        if pid not in accounts:
            continue
        a = accounts[pid]
        v = latest_model(a, s, behavior)
        if v:
            candidates.append(dict(v, id=pid))
        elif s in a["last"]:
            candidates.append(dict(a["last"][s], id=pid, engine="excluded"))
    return flow.measure(candidates, ret5, now, window=DAY, stale=stale)


def live_panel(persons, accounts, s, now, behavior, model_mode):
    if not accounts:
        return []
    result = []
    for p in persons:
        a = accounts[p["id"]]
        if model_mode:
            v = latest_model(a, s, behavior)
        else:
            v = a["last"].get(s, {})
            if (
                v.get("engine") != "rules"
                or v.get("modelStatus") != "disabled"
                or v.get("behavior", "classic") != behavior
            ):
                continue
        if v and 0 <= now - v["ts"] <= DAY:
            result.append(dict(v, id=p["id"], archetype=p["archetype"]))
    return result


def withdrawals(persons, accounts, s, now, engine):
    """Current removals only. Rest, snoozing and quota fallback cast no votes."""
    result = []
    for p in persons:
        if p["id"] not in accounts or s not in p["symbols"]:
            continue
        a = accounts[p["id"]]
        entry = a.get("watch", {}).get("states", {}).get(s, {})
        if (
            entry.get("state") == "removed"
            and entry.get("source") == engine
            and entry.get("since", now + 1) <= now < entry.get("until", 0)
            and s not in a["lots"]
        ):
            result.append(dict(id=p["id"], archetype=p["archetype"]))
    return result


def reviewed_key(signal, votes, public_mood=""):
    return agents.fingerprint(
        [
            "graded-v5",
            public_mood,
            signal.get("crowd"),
            signal["direction"],
            signal["phase"],
            sorted((v["id"], v["action"], v["bias"], v["ts"]) for v in votes),
        ]
    )


def warmup(persons, series, now, depth=22, *, live=False):
    """Generate seed positions from past closed bars only, in global close order."""
    accounts = {p["id"]: new_account(p, now) for p in persons}
    tape = sorted(
        (b["ts"], s, b)
        for s, rows in series.items()
        for b in [r for r in rows if r["complete"] and r["ts"] <= now and r["ret20"] is not None][
            -depth:
        ]
    )
    prices = {}
    seen = {}
    for ts, batch in groupby(tape, key=lambda r: r[0]):
        batch = list(batch)
        prices.update({s: b["close"] for _, s, b in batch})
        for _, s, row in batch:
            for p in persons:
                if s not in p["symbols"]:
                    continue
                pid = p["id"]
                a = accounts[pid]
                if ts - seen.get((pid, s), 0) < p["minutes"] * 60:
                    continue
                seen[pid, s] = ts
                d = fallback(p, a, prices, s, row, ts, [], discussion={} if live else None)
                execute(p, a, prices, s, d, ts, schedule=False)
    for p in persons:
        a = accounts[p["id"]]
        a["next"] = now + int(noise(p["id"], now) * min(720, p["minutes"] * 60))
        if p["id"] == "p01":
            a["next"] = now
    return accounts


class Storage:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.directory / "local.sqlite", timeout=15, check_same_thread=False)
        with self.db:
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS articles (sector TEXT,id TEXT,ts INTEGER,value TEXT NOT NULL,PRIMARY KEY(sector,id))"
            )
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS signals (symbol TEXT,ts INTEGER,value TEXT NOT NULL,PRIMARY KEY(symbol,ts))"
            )

    def get(self, key, default):
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def put(self, key, val):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, agents.pack(val)))

    def incoming(self, items):
        with self.lock, self.db:
            for item in items:
                key = (item["sector"], item["id"])
                old = self.db.execute(
                    "SELECT value FROM articles WHERE sector=? AND id=?", key
                ).fetchone()
                if old:
                    merged = json.loads(old[0])["comments"] + item["comments"]
                    item = dict(item, comments=list({c["url"]: c for c in merged}.values()))
                self.db.execute(
                    "INSERT OR REPLACE INTO articles VALUES (?,?,?,?)",
                    (*key, item["ts"], agents.pack(item)),
                )

    def articles(self):
        with self.lock:
            return [
                json.loads(v)
                for (v,) in self.db.execute("SELECT value FROM articles ORDER BY ts DESC LIMIT 2500")
            ]

    def log(self, s, signal):
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO signals VALUES (?,?,?)", (s, signal["ts"], agents.pack(signal))
            )

    def claim(self, now, limit):
        day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        key = "requests:" + day
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            n = self.get(key, 0)
            if n >= limit:
                return False
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, str(n + 1)))
            return True

    def used(self, now):
        return self.get("requests:" + datetime.fromtimestamp(now, timezone.utc).date().isoformat(), 0)


def experiment_at(folder):
    for path in (Path(folder) / "experiment" / "report.json", ROOT / "docs/experiment.json"):
        if path.is_file():
            study = json.loads(path.read_text(encoding="utf8"))
            ticket = path.parent / "tickets.json"
            if ticket.is_file():
                extra = json.loads(ticket.read_text(encoding="utf8"))

                def key(r):
                    return r["symbol"], r["id"], r["ts"], r["ret5"], r.get("inputHash")

                answers = {key(r): r["ticket"] for r in extra["rows"]}
                cases = {r["symbol"]: r for r in extra["cases"]}
                # Only pair the exploratory run with matching decision snapshots.
                if (
                    len(answers) == len(study["rows"]) == len(extra["rows"])
                    and all(r.get("inputHash") and key(r) in answers for r in study["rows"])
                    and all(c["symbol"] in cases for c in study["cases"])
                ):
                    study["total"]["ticket"] = extra["total"]
                    for case in study["cases"]:
                        case["ticket"] = cases[case["symbol"]]
                    for row in study["rows"]:
                        row["ticket"] = answers[key(row)]
            flow.fixed_cohort(study)
            return study
    return None


def windows_at(folder, private=False):
    choices = (
        [Path(folder) / "private-windows" / "report.json"]
        if private
        else [Path(folder) / "windows" / "report.json", ROOT / "docs/windows.json"]
    )
    for path in choices:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf8"))
    return None


def report_at(folder):
    for path in (Path(folder) / "report.json", ROOT / "docs/replay.json"):
        if path.is_file():
            return json.loads(path.read_text(encoding="utf8"))
    return dict(summary="尚未运行历史回放", cases=[])


class Runtime:
    def __init__(self, folder, limit=48, behavior="attention", focus=None, private_windows=False):
        self.store = Storage(folder)
        self.discussions = social.Hub(self.store)
        self.behavior = behavior
        self.focus = focus
        self.private_windows = private_windows
        self.limit = limit if harness.available() else 0
        self.persons = people()
        self.accounts = self.store.get("accounts", {})
        self.sectors = self.store.get("sectors", {})
        self.reviews = self.store.get("reviews", {})
        self.tape = {s: observed(lst) for s in ASSETS if (lst := self.store.get("bars:" + s, []))}
        self.articles = self.store.articles()
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.failures = set()
        self.last_note = ""
        self.last_signal = {}
        self._price_cache = {}
        report = ROOT / "docs/trends.json"
        self.trend_report = json.loads(report.read_text(encoding="utf8")) if report.is_file() else None
        major_path = ROOT / "docs/major-results.json"
        self.major_report = (
            json.loads(major_path.read_text(encoding="utf8")) if major_path.is_file() else None
        )
        audit = ROOT / "docs/social-replay.json"
        self.discussion_audit = json.loads(audit.read_text(encoding="utf8")) if audit.is_file() else None
        semantic = ROOT / "docs/semantic.json"
        self.semantic_report = (
            json.loads(semantic.read_text(encoding="utf8")) if semantic.is_file() else None
        )
        self.ai_backoff = 0
        self.call_status = "disabled"
        self.render()

    def call(self, fn, *args, **kwargs):
        now = int(time.time())
        if self.ai_backoff > now:
            self.call_status = "backoff"
            return None
        if not self.limit or not self.store.claim(now, self.limit):
            self.call_status = "quota" if self.limit else "disabled"
            return None
        try:
            result = fn(*args, ask=harness.ask, **kwargs)
            self.call_status = "ok"
            self.last_note = ""
            return result
        except harness.ExplicitRefusal:
            self.call_status = "refusal"
            self.last_note = "检测到模型拒答，当前任务改用规则并排除出反向观察"
            return None
        except (ValueError, RuntimeError, KeyError, TypeError, OSError):
            self.call_status = "error"
            self.ai_backoff = now + 180
            self.last_note = "模型暂未返回有效结果，使用规则模拟"
            return None

    def feeds(self):
        cycle = 0

        def read(s):
            prev = self.store.get("bars:" + s, [])
            if cycle % 30 == 0 or len(prev) < 65:
                bars = market.fetch(s)
            else:
                bar = market.quote(s)
                if bar["date"] != prev[-1]["date"]:
                    bars = market.fetch(s)
                else:
                    bars = prev[:-1] + [bar]
            if len(bars) < 25 or (prev and bars[-1]["ts"] < prev[-1]["ts"]):
                raise ValueError("行情倒退或样本过短")
            self.store.put("bars:" + s, bars)
            return observed(bars)

        with ThreadPoolExecutor(max_workers=6) as pool:
            while not self.stop.is_set():
                futures = {s: pool.submit(read, s) for s in ASSETS}
                for s, f in futures.items():
                    try:
                        result = f.result()
                        with self.lock:
                            self.tape[s] = result
                            self.failures.discard(s)
                    except Exception:
                        with self.lock:
                            self.failures.add(s)
                cycle += 1
                if self.stop.wait(60):
                    break

    def information(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            while not self.stop.is_set():
                futures = {k: pool.submit(news.fetch, k) for k in SECTORS}
                for k, future in futures.items():
                    try:
                        paired = news.asof(future.result(), int(time.time()))
                        self.store.incoming(paired)
                        with self.lock:
                            self.articles = self.store.articles()
                            if paired:
                                self.failures.discard(k)
                            else:
                                self.failures.add(k)
                    except Exception:
                        with self.lock:
                            self.failures.add(k)
                if self.stop.wait(900):
                    break

    def collect_discussion(self):
        while not self.stop.is_set():
            try:
                self.discussions.run(self.stop)
            except Exception as exc:
                print("讨论更新失败，稍后重试", type(exc).__name__, flush=True)
                self.stop.wait(60)

    def refresh_sectors(self, items, now, reports=None):
        for k in SECTORS:
            if self.stop.is_set():
                return
            related = valid_items(items, k, now)
            overview = " ".join(
                f"{code} {m}"
                for code, report in (reports or {}).items()
                if ASSETS[code][2] == k and (m := social.public_summary(report))
            )
            sector = agents.sector(k, related, now, public_mood=overview)
            old = self.sectors.get(k, {})
            if sector["digest"] == old.get("digest") and (
                old["engine"] == "deepseek" or not self.limit or now - old["updated"] < 3600
            ):
                continue
            if related or overview:
                sector = self.call(agents.sector, k, related, now, public_mood=overview) or sector
            self.sectors[k] = sector
            self.store.put("sectors", self.sectors)

    def assess(self, s, rows, now, stale=False):
        votes = live_panel(self.persons, self.accounts, s, now, self.behavior, self.limit)
        removed = (
            withdrawals(self.persons, self.accounts, s, now, "deepseek" if self.limit else "rules")
            if self.behavior == "attention"
            else []
        )
        size = sum(s in p["symbols"] for p in self.persons)
        signal = judge(
            votes,
            rows[-1] if rows else {},
            now,
            rally=crowd.post_rally(rows),
            stale=stale,
            removed=removed,
            roster=size,
        )
        return votes, signal

    def simulate(self, now):
        with self.lock:
            tape = self.tape.copy()
            items = self.articles
            failed = self.failures.copy()
        if not tape:
            return
        if not self.accounts:
            if len(tape) + len(failed.intersection(ASSETS)) < len(ASSETS):
                return
            self.accounts = warmup(self.persons, tape, now, live=True)
            self.store.put("accounts", self.accounts)
            self.render()
        reports = self.discussions.snapshot()
        self.refresh_sectors(items, now, reports)
        prices = {s: rows[-1]["close"] for s, rows in tape.items()}
        available = {s for s in tape if s not in failed and now - tape[s][-1]["ts"] <= 4 * DAY}
        due = sorted(self.persons, key=lambda p: self.accounts[p["id"]]["next"])
        for p in due:
            if self.stop.is_set():
                return
            a = self.accounts[p["id"]]
            if a["next"] > now:
                break
            active = watch.before(p, a, now, available=available)
            if not active:
                if a["next"] <= now:
                    a["next"] = now + 60
                self.store.put("accounts", self.accounts)
                continue
            reset_if_due(p, a, prices, now)

            # Cycle through less recently visited assets, plus a bonus for outsized moves.
            def priority(s):
                age = (now - a["last"].get(s, {}).get("ts", 0)) / (p["minutes"] * 60)
                return age + min(2, abs(tape[s][-1]["ret1"] or 0) * 25) + noise(s, p["id"], a["visits"])

            s = max(active, key=priority)
            # First pass on a research symbol each day, without changing anyone's own cadence.
            if (
                self.focus in active
                and self.limit
                and self.ai_backoff <= now
                and self.store.used(now) < self.limit
            ):
                previous = latest_model(a, self.focus, self.behavior)
                if not previous or now - previous["ts"] >= DAY:
                    s = self.focus
            k = ASSETS[s][2]
            links = valid_items(items, k, now, s)
            decision = self.call(
                agents.trader,
                p,
                a,
                s,
                prices,
                tape[s],
                links,
                self.sectors[k]["brief"],
                live=True,
                public_mood=social.public_summary(reports.get(s)),
                variant={"classic": False, "intent": True, "order": "order", "attention": "attention"}[
                    self.behavior
                ],
            )
            if decision is None:
                decision = fallback(
                    p, a, prices, s, tape[s][-1], now, links, discussion=reports.get(s, {})
                )
                if self.behavior == "attention" and not self.limit:
                    decision = crowd.proxy(p, decision)
                engine = "rules"
            else:
                engine = "deepseek"
            decision.update(behavior=self.behavior, modelStatus=self.call_status)
            event = execute(p, a, prices, s, decision, now, engine)
            if "attention" in event and engine == "rules":
                event.update(crowd.explore(dict(event, archetype=p["archetype"]), tape[s][-1]))
            watch.after(p, a, event)
            self.store.put("accounts", self.accounts)
            self.render()
        for s, rows in tape.items():
            if self.stop.is_set():
                return
            votes, signal = self.assess(s, rows, now)
            mood = social.public_summary(reports.get(s))
            key = reviewed_key(signal, votes, mood)
            prev = self.reviews.get(s, {})
            if (
                (not votes and not signal["crowd"]["grade"]["removed"])
                or s in failed
                or now - rows[-1]["ts"] > 4 * DAY
                or signal["phase"] == "观察中"
            ):
                continue
            if prev.get("key") == key and now - prev["signal"]["ts"] < 1800:
                continue
            if now - prev.get("signal", {}).get("ts", 0) < 900 and signal["direction"] == "wait":
                continue
            # Review qualified candidates immediately, quiet markets after a model vote.
            if signal["direction"] == "wait" and not any(v["engine"] == "deepseek" for v in votes):
                continue
            review = self.call(
                agents.review,
                signal,
                votes,
                rows[-1],
                self.sectors[ASSETS[s][2]]["brief"],
                live=True,
                public_mood=mood,
            )
            if review:
                self.reviews[s] = {"key": key, "signal": review}
                self.store.put("reviews", self.reviews)

    def price_context(self, s, rows, signal):
        # Feed snapshots are replaced as a whole. Re-use closed-bar calculations
        # across model decisions and renders until the feed replaces this list.
        previous, point = self._price_cache.get(s, (None, None))
        if rows is not previous:
            readings = trend.series(s, rows)
            point = (
                dict(readings[-1], major=major.latest(s, rows, readings=readings))
                if readings and readings[-1]["ready"]
                else None
            )
            self._price_cache[s] = (rows, point)
        return trend.contextualize(point, signal)

    def render(self):
        now = int(time.time())
        with self.lock:
            tape = self.tape.copy()
            items = self.articles
            failed = self.failures.copy()
        prices = {s: rows[-1]["close"] for s, rows in tape.items()}
        assets = []
        reports = self.discussions.snapshot()
        for s, (name, unit, k) in ASSETS.items():
            rows = tape.get(s, [])
            last = rows[-1] if rows else {}
            stale = not rows or s in failed or now - last["ts"] > 4 * DAY
            votes, signal = self.assess(s, rows, now, stale)
            report = reports[s]
            review = self.reviews.get(s, {})
            if (
                self.limit
                and review.get("key") == reviewed_key(signal, votes, social.public_summary(report))
                and 0 <= now - review["signal"]["ts"] < 1800
            ):
                approved = review["signal"]
                signal.update(
                    {
                        field: approved[field]
                        for field in (
                            "direction",
                            "level",
                            "judge",
                            "reason",
                            "invalidation",
                            "ts",
                            "modelNote",
                        )
                        if field in approved
                    }
                )
            signal["flow"] = live_flow(
                self.persons, self.accounts, s, self.behavior, now, last.get("ret5"), stale
            )
            if stale:
                signal.update(direction="wait", reason="行情未同步或缓存失效，暂停方向判断。")
            ident = (
                signal["direction"],
                signal["phase"],
                signal["judge"],
                signal.get("level"),
                signal["flow"]["watch"],
            )
            if (votes or signal["crowd"]["grade"]["removed"]) and ident != self.last_signal.get(s):
                self.store.log(s, signal)
                self.last_signal[s] = ident
            price = None if stale else self.price_context(s, rows, signal)
            major_point = (price or {}).get("major")
            assets.append(
                dict(
                    symbol=s,
                    name=name,
                    unit=unit,
                    price=prices.get(s),
                    change=last.get("ret1"),
                    asof=last.get("ts"),
                    source=last.get("source", "等待同步"),
                    stale=stale,
                    bars=rows[-260:],
                    trend=price,
                    major=major_point,
                    social=dict(report, contrast=social.context(report, signal, major_point)),
                    signal=signal,
                )
            )
        used = self.store.used(now)
        status = []
        if len(tape) < len(ASSETS):
            status.append(f"已同步 {len(tape)}/9")
        if failed:
            status.append("数据待重试 " + "、".join(sorted(failed)))
        if self.last_note:
            status.append(self.last_note)
        if used >= self.limit > 0:
            status.append("已达今日模型调用上限，转规则模拟")
        state = dict(
            updated=now,
            mode="deepseek" if self.limit and used < self.limit and not self.last_note else "rules",
            status=" · ".join(status) or "本地同步中",
            budget=dict(used=used, limit=self.limit),
            assets=assets,
            traders=[
                dict(
                    present(p, self.accounts[p["id"]], prices),
                    watch=watch.present(p, self.accounts[p["id"]], now),
                )
                for p in self.persons
                if p["id"] in self.accounts
            ],
            news=public_items(items, now),
            sectors=[self.sectors.get(k, agents.sector(k, [], now)) for k in SECTORS],
            trends=self.trend_report,
            majorReport=self.major_report,
            discussionAudit=self.discussion_audit,
            semanticReport=self.semantic_report,
            report=report_at(self.store.directory),
            experiment=experiment_at(self.store.directory),
            windows=windows_at(self.store.directory, self.private_windows),
            behavior=self.behavior,
            focus=self.focus,
        )
        self.snapshot = state

    def start(self):
        def loop():
            while not self.stop.is_set():
                try:
                    self.simulate(int(time.time()))
                    self.render()
                except Exception as exc:
                    print("模拟周期失败，稍后重试", type(exc).__name__, flush=True)
                self.stop.wait(5)

        for fn in (self.feeds, self.information, self.collect_discussion, loop):
            threading.Thread(target=fn, daemon=True, name=fn.__name__).start()
