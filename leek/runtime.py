"""Local simulation, durable signal monitoring and background feed I/O."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from functools import partial
from itertools import groupby
from pathlib import Path

from . import agents, crowd, flow, harness, major, market, news, social, technical, trend, watch
from .alerts import Alerts
from .ledger import Ledger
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
from .notify import Notifier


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


def warmup(persons, series, now, depth=22, *, live=False, seed_log=None):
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
                entry = execute(p, a, prices, s, d, ts, schedule=False)
                if live:
                    entry["seed"] = True
                    if seed_log is not None:
                        seed_log.append((pid, entry))
    for p in persons:
        a = accounts[p["id"]]
        a["next"] = now + int(noise(p["id"], now) * min(720, p["minutes"] * 60))
        if p["id"] == "p01":
            a["next"] = now
    return accounts


class Storage:
    def __init__(self, directory, *, offline=False):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()
        path = self.directory / "local.sqlite"
        self.db = sqlite3.connect(":memory:" if offline else path, timeout=3, check_same_thread=False)
        if offline and path.is_file():
            # A read-only connection also sees committed pages in a WAL left by an interrupted writer.
            source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
            try:
                source.backup(self.db)
            finally:
                source.close()
        with self.db:
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.execute("PRAGMA synchronous = FULL")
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

    def log(self, s, signal, identity=None):
        with self.lock, self.db:
            self.write_signal(s, signal, identity)

    def write_signal(self, s, signal, identity):
        """The caller owns the transaction and lock."""
        self.db.execute(
            "INSERT OR REPLACE INTO signals VALUES (?,?,?)", (s, signal["ts"], agents.pack(signal))
        )
        if identity is not None:
            self.db.execute(
                "INSERT OR REPLACE INTO kv VALUES (?,?)", ("signal:last:" + s, agents.pack(identity))
            )

    def last_identity(self, s):
        identity = self.get("signal:last:" + s, None)
        if identity is not None:
            return tuple(identity)
        # v0.5 did not store the identity alongside the signal. Compare against
        # the most recent saved signal once instead of re-logging it at startup.
        with self.lock:
            row = self.db.execute(
                "SELECT value FROM signals WHERE symbol=? ORDER BY ts DESC LIMIT 1", (s,)
            ).fetchone()
        if not row:
            return ()
        signal = json.loads(row[0])
        return signal_identity(signal)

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


def signal_identity(signal):
    return (
        signal.get("direction"),
        signal.get("phase"),
        signal.get("judge"),
        signal.get("level"),
        signal.get("flow", {}).get("watch"),
    )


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
    def __init__(
        self, folder, limit=48, behavior="attention", focus=None, private_windows=False, *, offline=False
    ):
        self.offline = offline
        self.store = Storage(folder, offline=offline)
        self.ledger = Ledger(self.store)
        self.notifier = Notifier(self.store)
        self.alerts = Alerts(self.store, self.notifier)
        self.discussions = social.Hub(self.store)
        self.behavior = behavior
        self.focus = focus
        self.private_windows = private_windows
        self.limit = limit if not offline and limit and harness.available() else 0
        self.persons = people()
        self.accounts = self.store.get("accounts", {})
        self.sectors = self.store.get("sectors", {})
        self.reviews = self.store.get("reviews", {})
        self.tape = {s: observed(lst) for s in ASSETS if (lst := self.store.get("bars:" + s, []))}
        self.articles = self.store.articles()
        self.lock = threading.RLock()
        self._workers = []
        self._closed = False
        self._restored = bool(self.accounts)
        self._pending = set(self.tape)
        self._checked = 0
        self._last_sync = self.store.get("market:lastSync", None)
        self._retry_at = None
        self._consecutive = 0
        self._epoch = 0
        self._updated = threading.Event()
        self._redraw = threading.Event()
        self._online = threading.Event()
        self.stop = threading.Event()
        self._cancel_task = threading.Event()
        self._write_retry = 0
        self.failures = set()
        self.last_note = ""
        self.last_signal = {s: self.store.last_identity(s) for s in ASSETS}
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
        self.ai_backoff = self.store.get("model:backoff", 0)
        if self.limit and self.ai_backoff > time.time():
            self.last_note = "模型暂不可用，已恢复上次重试安排"
        self.call_status = "disabled"
        self.render()

    def call(self, fn, *args, **kwargs):
        now = int(time.time())
        with self.lock:
            cancel = self._cancel_task
            inactive = self._checked and not self._available(now)
        if self.stop.is_set() or self.offline or inactive:
            self.call_status = "cancelled"
            return None
        if self.limit and self.ai_backoff > now:
            self.call_status = "backoff"
            return None
        if not self.limit or not self.store.claim(now, self.limit):
            self.call_status = "quota" if self.limit else "disabled"
            return None
        try:
            result = fn(*args, ask=partial(harness.ask, stop=cancel), **kwargs)
            if cancel.is_set():
                raise harness.Cancelled()
            self.call_status = "ok"
            self.last_note = ""
            return result
        except harness.Cancelled:
            self.call_status = "cancelled"
            return None
        except harness.ExplicitRefusal:
            self.call_status = "refusal"
            self.last_note = "检测到模型拒答，当前任务改用规则并排除出反向观察"
            return None
        except (ValueError, RuntimeError, KeyError, TypeError, OSError):
            if cancel.is_set():
                self.call_status = "cancelled"
                return None
            self.call_status = "error"
            self.ai_backoff = int(time.time()) + 180
            self.store.put("model:backoff", self.ai_backoff)
            self.last_note = "模型请求失败，暂停待处理决策，3 分钟后自动重试"
            return None

    def _available(self, now):
        # Cached prices can be displayed after a restart, but only a successful
        # poll in this process can re-enable them. Also expire a stalled poll
        # (including after system sleep) independently of the trading calendar.
        if (
            self.offline
            or self.stop.is_set()
            or self._write_retry > now
            or (self._checked and not 0 <= now - self._checked <= 120)
        ):
            return set()
        return {
            s
            for s, rows in self.tape.items()
            if rows
            and s not in self.failures
            and s not in self._pending
            and 0 <= now - rows[-1]["ts"] <= 4 * DAY
        }

    def _current(self, epoch, symbols=(), *, now=None):
        # Some decisions can outlive an entire polling cycle.
        with self.lock:
            at = int(time.time()) if self._checked or now is None else now
            if self._checked and now is not None and not 0 <= at - now <= 120:
                return False
            available = self._available(at)
            return epoch == self._epoch and bool(available) and available.issuperset(symbols)

    def _health(self, now):
        available = self._available(now)
        if self.offline:
            state, message = "offline", "离线查看缓存，模拟和联网同步已关闭"
        elif self._write_retry > now:
            state, message = (
                "paused",
                "本地记录写入失败，已暂停模拟。请检查磁盘空间和数据库权限，稍后自动重试",
            )
        elif not self._checked and not available:
            state, message = "starting", "正在验证行情，确认前暂停模拟"
        elif not available:
            state, message = "paused", "暂无有效行情，已暂停模拟，恢复同步后自动继续"
        elif len(available) < len(ASSETS):
            state, message = (
                "partial",
                f"{len(available)}/{len(ASSETS)} 个标的可用，未同步标的及持有它们的账户暂停",
            )
        else:
            state, message = "online", "行情正常，按个人节奏模拟"
        return dict(
            state=state,
            message=message,
            available=len(available),
            restored=self._restored,
            lastSync=self._last_sync,
            retryAt=self._write_retry if self._write_retry > now else self._retry_at,
            failed=sorted(set(ASSETS) - available),
            **self.ledger.summary(),
        )

    def _read_market(self, s, full):
        if self.stop.is_set():
            return None
        prev = self.store.get("bars:" + s, [])
        if full or len(prev) < 65:
            bars = market.fetch(s)
        else:
            bar = market.quote(s)
            bars = market.fetch(s) if bar["date"] != prev[-1]["date"] else prev[:-1] + [bar]
        now = int(time.time())
        if (
            len(bars) < 25
            or not 0 <= now - bars[-1]["ts"] <= 4 * DAY
            or (prev and bars[-1]["ts"] < prev[-1]["ts"])
            or any(a["date"] >= b["date"] for a, b in zip(bars, bars[1:]))
        ):
            raise ValueError("行情倒退、过期或样本过短")
        rows = observed(bars)
        if not self.stop.is_set():
            self.store.put("bars:" + s, bars)
            return rows

    def poll_market(self, pool, cycle):
        """Publish successes and failures atomically. Never expose a half-recovered basket."""
        with self.lock:
            retry = self.failures.copy()
        futures = {s: pool.submit(self._read_market, s, cycle % 30 == 0 or s in retry) for s in ASSETS}
        ready = {}
        for s, future in futures.items():
            if self.stop.is_set():
                return 0
            try:
                if rows := future.result():
                    ready[s] = rows
            except sqlite3.Error:
                raise
            except Exception:
                continue
        if self.stop.is_set():
            return 0
        now = int(time.time())
        with self.lock:
            failed = set(ASSETS) - ready.keys()
            if (failed - self.failures) or (self._checked and not 0 <= now - self._checked <= 120):
                self._epoch += 1
                self._cancel_task.set()
                self._cancel_task = threading.Event()
            self.failures.difference_update(ASSETS)
            self.failures.update(failed)
            self.tape.update(ready)
            self._pending.clear()
            self._checked = now
            if ready:
                self._last_sync = now
                self._online.set()
                self._consecutive = 0
                delay = 60
            else:
                self._online.clear()
                self._consecutive = min(5, self._consecutive + 1)
                delay = min(60, 5 * 2 ** (self._consecutive - 1))
            self._retry_at = now + delay
        self._updated.set()
        self._redraw.set()
        if ready:
            self.store.put("market:lastSync", now)
        return delay

    def feeds(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            cycle = 0
            while not self.stop.is_set():
                try:
                    delay = self.poll_market(pool, cycle)
                except sqlite3.Error:
                    self._storage_pause()
                    delay = 30
                cycle += 1
                if self.stop.wait(delay):
                    break

    def _storage_pause(self):
        with self.lock:
            self._write_retry = int(time.time()) + 30
            self._epoch += 1
            self._cancel_task.set()
            self._cancel_task = threading.Event()
        self._redraw.set()

    def _wait_online(self):
        while not self.stop.is_set():
            if self._online.wait(0.5):
                with self.lock:
                    if self._available(int(time.time())):
                        return True
                    self._online.clear()
        return False

    def information(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            while not self.stop.is_set():
                if not self._wait_online():
                    return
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
                if self.stop.wait(60 if self.failures.intersection(SECTORS) else 900):
                    break

    def collect_discussion(self):
        while not self.stop.is_set():
            try:
                self.discussions.run(self.stop, wait_online=self._wait_online)
            except Exception as exc:
                print("讨论更新失败，稍后重试", type(exc).__name__, flush=True)
                self.stop.wait(60)

    def refresh_sectors(self, items, now, reports=None, *, epoch=None, available=None):
        for k in SECTORS:
            if self.stop.is_set():
                return
            if epoch is not None and not self._current(epoch, now=now):
                return
            if available is not None and not any(ASSETS[s][2] == k for s in available):
                continue
            related = valid_items(items, k, now)
            overview = " ".join(
                f"{code} {m}"
                for code, report in (reports or {}).items()
                if (available is None or code in available)
                and ASSETS[code][2] == k
                and (m := social.public_summary(report))
            )
            sector = agents.sector(k, related, now, public_mood=overview)
            old = self.sectors.get(k, {})
            if sector["digest"] == old.get("digest") and (
                old["engine"] == "deepseek" or not self.limit or now - old["updated"] < 3600
            ):
                continue
            if related or overview:
                sector = self.call(agents.sector, k, related, now, public_mood=overview) or sector
                if epoch is not None and not self._current(epoch, now=now):
                    return
                if self.call_status in ("error", "backoff", "cancelled") and old:
                    continue
            sectors = {**self.sectors, k: sector}
            self.store.put("sectors", sectors)
            self.sectors = sectors

    def assess(self, s, rows, now, stale=False, *, audit=None):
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
            audit=audit,
        )
        return votes, signal

    def _commit(self, accounts, epoch, required, now, *, pid=None, event=None, seeds=None):
        """Publish changes only after SQLite commits the ledger and the matching next visit."""
        with self.lock:
            if not self._current(epoch, required, now=now):
                return False
            if not self.ledger.save(accounts, pid=pid, event=event, at=now, seeds=seeds):
                self.accounts = self.store.get("accounts", {})
                return False
            # Keep account references stable for schedule observers; never
            # change the published account until its durable write succeeded.
            for owner, value in accounts.items():
                if owner in self.accounts and value is not self.accounts[owner]:
                    self.accounts[owner].clear()
                    self.accounts[owner].update(value)
                    accounts[owner] = self.accounts[owner]
            self.accounts = accounts
            return True

    def simulate(self, now):
        with self.lock:
            available = self._available(now)
            if not available:
                return
            epoch = self._epoch
            tape = {s: rows for s, rows in self.tape.items() if s in available}
            items = self.articles
        if not self.accounts:
            if not self._checked and len(available) < len(ASSETS):
                return
            seeds = []
            initial = warmup(self.persons, tape, now, live=True, seed_log=seeds)
            if not self._commit(initial, epoch, available, now, seeds=seeds):
                return
            self.render()
        if self.limit and self.ai_backoff > now:
            return
        if self.ai_backoff and self.ai_backoff <= now:
            self.ai_backoff = 0
            self.last_note = ""
        reports = self.discussions.snapshot()
        self.refresh_sectors(items, now, reports, epoch=epoch, available=available)
        if self.limit and self.ai_backoff > now:
            return
        prices = {s: rows[-1]["close"] for s, rows in tape.items()}
        due = sorted(self.persons, key=lambda p: self.accounts[p["id"]]["next"])
        for p in due:
            if not self._current(epoch, now=now):
                return
            pid = p["id"]
            original = self.accounts[pid]
            if original["next"] > now:
                break
            required = set(original["lots"])
            # Never value a missing holding at its entry price to decide a reset or a trade.
            if required - available or not available.intersection(p["symbols"]):
                continue
            a = deepcopy(original)
            active = watch.before(p, a, now, available=available)
            if not active:
                # Only the person's own pause may advance their schedule. A failed
                # source leaves the pending visit due for the first healthy quote.
                if a["next"] > now:
                    if not self._commit({**self.accounts, pid: a}, epoch, required, now):
                        return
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
            required.add(s)
            if not self._current(epoch, required, now=now):
                return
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
            if self.call_status in {"cancelled", "error", "backoff"} or not self._current(
                epoch, required, now=now
            ):
                return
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
            if not self._commit({**self.accounts, pid: a}, epoch, required, now, pid=pid, event=event):
                return
            self.render()
        for s, rows in tape.items():
            if not self._current(epoch, [s], now=now):
                return
            votes, signal = self.assess(s, rows, now)
            mood = social.public_summary(reports.get(s))
            key = reviewed_key(signal, votes, mood)
            prev = self.reviews.get(s, {})
            if (
                (not votes and not signal["crowd"]["grade"]["removed"])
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
                with self.lock:
                    if not self._current(epoch, [s], now=now):
                        continue
                    reviews = {**self.reviews, s: {"key": key, "signal": review}}
                    # Commit a matching verdict and its alert before starting the next
                    # model request. A crash cannot leave only a cached approval.
                    at = int(time.time()) if self._checked else now
                    self._observe_asset(
                        s,
                        at,
                        self.tape[s],
                        False,
                        self.discussions.snapshot()[s],
                        {code: tape[-1]["close"] for code, tape in self.tape.items()},
                        reviews=reviews,
                    )
                    self.reviews = reviews
                    self._redraw.set()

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
        with self.lock:
            self._render_locked()

    def _evidence(self, s, now, rows, signal, votes, report, point, prices, audit=None):
        # Materialize the inputs only on a transition. Keep the visible tape and
        # indicators as they were, including any still-open session.
        traders = []
        for p in self.persons:
            if p["id"] in self.accounts and s in p["symbols"]:
                item = present(p, self.accounts[p["id"]], prices)
                item.pop("history", None)
                traders.append(item)
        snapshot = dict(
            bars=[r for r in rows[-260:] if r["ts"] <= now],
            signal=signal,
            components=audit or [],
            votes=votes,
            removed=withdrawals(
                self.persons, self.accounts, s, now, "deepseek" if self.limit else "rules"
            )
            if self.behavior == "attention"
            else [],
            traders=traders,
            major=point,
            observedAt=now,
            news=valid_items(self.articles, ASSETS[s][2], now, s),
            comments=self.discussions.journal.asof(s, now),
        )
        if report.get("cutoff", now) <= now:
            snapshot["social"] = report
        if self.limit and signal["judge"] != "deepseek" and signal["direction"] != "wait":
            snapshot["signal"] = dict(signal, direction="wait", level="无", reason="尚无有效模型复核。")
        return snapshot

    def _observe_asset(self, s, now, rows, stale, report, prices, *, reviews=None):
        last = rows[-1] if rows else {}
        audit = []
        votes, signal = self.assess(s, rows, now, stale, audit=audit)
        review = (reviews or self.reviews).get(s, {})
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
        ident = signal_identity(signal)
        log = (
            not stale
            and (votes or signal["crowd"]["grade"]["removed"])
            and ident != self.last_signal.get(s)
        )
        price = None if stale else self.price_context(s, rows, signal)
        major_point = (price or {}).get("major")
        if not self.offline and (self._checked or not stale):
            self.alerts.observe(
                s,
                now,
                rows,
                signal,
                available=not stale,
                model_mode=bool(self.limit),
                evidence=partial(
                    self._evidence, s, now, rows, signal, votes, report, major_point, prices, audit
                ),
                log=ident if log else None,
                reviews=reviews,
            )
            if log:
                self.last_signal[s] = ident
        return signal, price, major_point

    def _render_locked(self):
        now = int(time.time())
        health = self._health(now)
        available = self._available(now)
        tape = self.tape
        items = self.articles
        failed = self.failures
        prices = {s: rows[-1]["close"] for s, rows in tape.items()}
        assets = []
        reports = self.discussions.snapshot()
        for s, (name, unit, k) in ASSETS.items():
            rows = tape.get(s, [])
            last = rows[-1] if rows else {}
            stale = s not in available
            report = reports[s]
            signal, price, major_point = self._observe_asset(s, now, rows, stale, report, prices)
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
        if failed.intersection(SECTORS):
            status.append(
                "资讯待重试 " + "、".join(SECTORS[k] for k in sorted(failed.intersection(SECTORS)))
            )
        if self.last_note:
            status.append(self.last_note)
        if used >= self.limit > 0:
            status.append("已达今日模型调用上限，转规则模拟")
        state = dict(
            updated=now,
            health=health,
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
        if self._workers or self.offline or self.stop.is_set():
            return

        def loop():
            while not self.stop.is_set():
                self._updated.clear()
                try:
                    self.simulate(int(time.time()))
                except sqlite3.Error:
                    self._storage_pause()
                except Exception as exc:
                    print("模拟周期失败，保留上次提交，稍后重试", type(exc).__name__, flush=True)
                self._redraw.set()
                self._updated.wait(5)

        def refresh():
            # A slow model request must not leave a healthy-looking stale page.
            while not self.stop.is_set():
                self._redraw.clear()
                try:
                    self.render()
                except sqlite3.Error:
                    self._storage_pause()
                    self.stop.wait(1)
                except Exception as exc:
                    print("页面刷新失败，稍后重试", type(exc).__name__, flush=True)
                self._redraw.wait(5)

        def notifications():
            self.notifier.run(self.stop)

        for fn in (self.feeds, self.information, self.collect_discussion, loop, refresh, notifications):
            worker = threading.Thread(target=fn, daemon=True, name=fn.__name__)
            self._workers.append(worker)
            worker.start()

    def close(self, timeout=3):
        """Stop issuing work now. Never close a shared connection under an active writer."""
        if self._closed:
            return True
        self.stop.set()
        self._cancel_task.set()
        self._online.set()
        self._redraw.set()
        self._updated.set()
        deadline = time.monotonic() + timeout
        for worker in self._workers:
            worker.join(max(0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in self._workers):
            return False
        with self.store.lock:
            self.store.db.close()
            self._closed = True
        return True
