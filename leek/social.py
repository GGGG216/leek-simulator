"""Live public discussion journal. This module stores no X credentials or private messages."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import discussions, sentiment, square, x_feed
from .comments import SECRET
from .model import ASSETS, DAY

REFRESH = 900
X_COOLDOWN = 6 * 3600
LOCAL = "X 本地"


def _valid_link(url):
    if not isinstance(url, str) or len(url) > 1800 or SECRET.search(unquote(url)):
        return False
    try:
        u = urlsplit(url)
        return (
            u.scheme == "https"
            and bool(u.hostname)
            and u.username is None
            and not any(ord(c) < 33 or c in '<>"\\' for c in url)
        )
    except ValueError:
        return False


def sanitize(symbol, row, observed):
    if (
        not isinstance(row, dict)
        or row.get("symbol") != symbol
        or row.get("kind") not in ("reply", "post")
    ):
        return None
    url = row.get("url")
    parent = row.get("parentUrl", "")
    if (
        not _valid_link(url)
        or (parent and not _valid_link(parent))
        or (row["kind"] == "reply" and not parent)
    ):
        return None
    text = row.get("text")
    if not isinstance(text, str) or not text.strip() or SECRET.search(text):
        return None
    source = row.get("source")
    if source not in ("Stocktwits", "老虎社区", "新浪股市汇", "X", "Binance Square"):
        return None
    t = row.get("ts")
    if type(t) is not int or not 0 < t <= observed:
        return None
    basis = row.get("timeBasis", "published")
    if basis not in ("observed", "published"):
        return None
    if any(
        v is not None and (type(v) is not int or v > observed)
        for v in (row.get("observedAt"), row.get("parentObservedAt"))
    ):
        return None
    parent_ts = row.get("parentTs")
    if parent_ts is not None and (type(parent_ts) is not int or parent_ts > t):
        return None
    cid = str(row.get("commentId") or "")
    if not cid.isascii() or not cid.isdecimal() or len(cid) > 20:
        cid = ""
    # Never upgrade an undated reply to a dated reply after a refresh.
    title = str(row.get("parentTitle") or "")
    author = str(row.get("author") or "").strip().casefold().lstrip("@")
    if sentiment.ANONYMOUS.fullmatch(author):
        author = ""
    return dict(
        symbol=symbol,
        source=source,
        url=url,
        parentUrl=parent,
        commentId=cid,
        declared=row.get("declared")
        if source == "Stocktwits" and row.get("declared") in ("bullish", "bearish")
        else None,
        parentTitle="" if SECRET.search(title) else title[:180],
        author=sha256(f"{source}:{author}".encode()).hexdigest()[:16]
        if author and author not in ("匿名", "unknown")
        else "",
        ts=observed if basis == "observed" else t,
        timeBasis=basis,
        observedAt=observed,
        linkBasis="thread" if row.get("linkBasis") == "thread" else "direct",
        text=" ".join(text.split())[:1600],
        kind=row["kind"],
    )


def status(name, flag, ts=None, count=0, note=""):
    return dict(source=name, status=flag, ts=ts, count=count, note=note)


class Journal:
    """Append first-seen items. A later observation cannot change an old signal."""

    def __init__(self, store):
        self.store = store
        with store.lock, store.db:
            store.db.execute("""CREATE TABLE IF NOT EXISTS public_discussion(
                symbol TEXT,source TEXT,url TEXT,published INTEGER,seen INTEGER,body TEXT,
                PRIMARY KEY(symbol,source,url))""")
            store.db.execute(
                "CREATE INDEX IF NOT EXISTS discussion_time ON public_discussion(symbol,published)"
            )

    def record(self, symbol, rows, now):
        records = {}
        for raw in rows:
            r = sanitize(symbol, raw, now)
            if r:
                records.setdefault(
                    (r["source"], r["url"]),
                    (
                        symbol,
                        r["source"],
                        r["url"],
                        r["ts"],
                        now,
                        json.dumps(r, ensure_ascii=False, separators=(",", ":")),
                    ),
                )
        with self.store.lock, self.store.db:
            self.store.db.executemany(
                "INSERT OR IGNORE INTO public_discussion VALUES (?,?,?,?,?,?)", records.values()
            )
        return len(records)

    def asof(self, symbol, now):
        with self.store.lock:
            rows = self.store.db.execute(
                """SELECT body FROM public_discussion WHERE symbol=? AND
               published>? AND published<=? AND seen<=? ORDER BY published DESC,url""",
                (symbol, now - 24 * DAY, now, now),
            ).fetchall()
        return [json.loads(v) for (v,) in rows]

    def prune(self, now):
        with self.store.lock, self.store.db:
            self.store.db.execute("DELETE FROM public_discussion WHERE seen<?", (now - 90 * DAY,))


def public_summary(report):
    """No authors, user posts, raw X data or tokens go into the model prompt."""
    if not report or report.get("authors", 0) < 8 or report.get("classified", 0) < 3:
        return ""
    return report["summary"][:420]


def context(report, signal, price):
    """Keep public views, paper decisions and the price timeline independently auditable."""
    phases = [o["phase"] for o in signal.get("observations", [])]
    if not public_summary(report):
        return "公开表态不足，暂无独立情绪对照。数据缺口不计为无人问津。"
    by_key = {v["key"]: v for v in report["metrics"]}

    def voices(key):
        return by_key.get(key, {}).get("count", 0)

    if phases:
        relevant = {
            "极端高潮": ("chase",),
            "阴跌": ("dip", "technicalDip"),
            "极端恐惧": ("fear", "wait"),
            "上涨后磨盘": ("pullback",),
            "无人问津": ("abandon",),
        }
        keys = list(dict.fromkeys(k for p in phases for k in relevant[p]))
        notes = [f"{by_key[k]['label']} {voices(k)} 人" for k in keys if k in by_key]
        text = "模拟候选为" + "、".join(phases) + "。公开讨论中" + "、".join(notes) + "。"
    else:
        text = f"公开讨论有 {voices('fear')} 人表达担忧，{voices('dip')} 人提及抄底，{voices('pullback')} 人等回调。"
    if price and price["direction"] == "down" and voices("fear") and voices("dip"):
        text += "大趋势向下，担忧和抄底并存，尚不能确认见底。"
    panel = signal.get("crowd") or {}
    if panel.get("sample", 0) >= 8:
        text += f"模拟中 {panel['sample']} 人有有效观察，{panel['low']} 人低信心观望，{panel['buyers']} 人实际增持。"
    text += f"公开账号中 {voices('plan')} 人提到计划买入，{voices('bought')} 人自述已买，{voices('unfilled')} 人明确未买成。"
    return text + "各项可能重叠，自述未核实，不能相减推算未成交人数。"


class Hub:
    def __init__(self, store):
        self.store = store
        self.journal = Journal(store)
        self.lock = threading.Lock()
        self.latest = {}
        self.root = Path(store.directory)
        self.refresh(int(time.time()))

    def local_path(self, symbol):
        return self.root / "private-x" / (symbol + ".json")

    def providers(self, symbol):
        if symbol in ("BTC", "PEPE"):
            yield "Binance Square", square.fetch
        if symbol.endswith(".HK"):
            yield "老虎社区", discussions.fetch_tiger
            yield "新浪股市汇", discussions.fetch_sina
            yield "Stocktwits", discussions.fetch_st
        else:
            yield "Stocktwits", discussions.fetch
        if x_feed.enabled(symbol):
            yield "X", x_feed.fetch

    def key(self, symbol, src):
        return f"social:v1:{symbol}:{src}"

    def scan(self, symbol, src, fn, now):
        key = self.key(symbol, src)
        # Reserve a paid search before the request, including errors and restarts.
        if src == "X":
            with self.store.lock:
                last = self.store.get(key, {})
                if last.get("ts") and now - last["ts"] < X_COOLDOWN:
                    return
                self.store.put(key, status(src, "同步中", now))
        try:
            rows = fn(symbol, now)
            seen = max(now, int(time.time()))
            n = self.journal.record(symbol, rows, seen)
            entry = status(
                src,
                "已同步" if n else "无可用样本",
                seen,
                n,
                "热门回复按首次采集记时" if src == "Binance Square" else "抽样记录，不代表平台总量",
            )
        except Exception:
            entry = status(src, "请求失败", now, 0, "保留窗口内旧记录，未视作零讨论")
        self.store.put(key, entry)

    def measure(self, symbol, now):
        rows = self.journal.asof(symbol, now)
        feeds = []
        for src, _ in self.providers(symbol):
            entry = self.store.get(self.key(symbol, src), status(src, "待同步"))
            if (entry.get("ts") or 0) > now:
                entry = status(src, "待同步")
            feeds.append(entry)
        if not x_feed.enabled(symbol):
            feeds.append(status("X", "未启用", note="需单独启用官方接口，默认不发起计费请求"))
        # Local files are opt-in. No file contents are copied into the journal.
        path = self.local_path(symbol)
        if path.is_file() and not path.is_symlink():
            try:
                local = [v for r in x_feed.load(path, symbol, now) if (v := sanitize(symbol, r, now))]
                rows += local
                feeds.append(status(LOCAL, "已导入" if local else "无可用样本", now, len(local)))
            except (ValueError, RuntimeError, OSError, TypeError):
                feeds.append(status(LOCAL, "导入失败", now, note="请检查公开 API 数据的格式和时间"))
        return dict(sentiment.measure(rows, symbol, now), feeds=feeds)

    def refresh(self, now, symbols=ASSETS):
        updates = {s: self.measure(s, now) for s in symbols}
        with self.lock:
            self.latest = {**self.latest, **updates}

    def snapshot(self):
        with self.lock:
            return self.latest.copy()

    def run(self, stop, *, wait_online=None):
        def scan_if_online(symbol, name, fn):
            if not stop.is_set() and (wait_online is None or wait_online()):
                self.scan(symbol, name, fn, int(time.time()))

        with ThreadPoolExecutor(max_workers=4) as pool:
            while not stop.is_set():
                if wait_online is not None and not wait_online():
                    return
                now = int(time.time())
                jobs = {}
                for s in ASSETS:
                    for name, fn in self.providers(s):
                        if stop.is_set():
                            return
                        last = self.store.get(self.key(s, name), {})
                        if last.get("ts") and 0 <= now - last["ts"] < (
                            X_COOLDOWN if name == "X" else REFRESH
                        ):
                            continue
                        jobs[pool.submit(scan_if_online, s, name, fn)] = s
                for future in as_completed(jobs):
                    if stop.is_set():
                        return
                    future.result()
                    self.refresh(int(time.time()), [jobs[future]])
                self.journal.prune(now)
                self.refresh(int(time.time()))
                if stop.wait(60):
                    break
