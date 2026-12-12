"""公开新闻与原帖一级回复。只采集能核对来源和时间的配对。"""

from __future__ import annotations

import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from http.client import HTTPException
from threading import Lock
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

_DAY = 86400
_ST = "https://api.stocktwits.com/api/2/streams/"
_HN = "https://hn.algolia.com/api/v1/"
_HN_ITEM = "https://news.ycombinator.com/item?id="
_HK = {"MiniMax": "0100.HK", "Meituan": "3690.HK"}
_TIGER = "https://www.laohu8.com/"
_HK_HEADLINES = {"03690": ("3690.HK", r"美团|美團|Meituan"), "00100": ("0100.HK", r"MiniMax|稀宇")}
_LINK_DOMAINS = {
    "finance.yahoo.com",
    "www.reuters.com",
    "www.cnbc.com",
    "www.rapidticker.com",
    "www.ft.com",
    "www.bloomberg.com",
    "www.marketwatch.com",
    "www.wsj.com",
    "www.kitco.com",
    "www.coindesk.com",
    "cointelegraph.com",
    "www.scmp.com",
}
_EXTRA_STREAMS = {
    "crypto": ["PEPE.X"],
    "gold": ["GLD", "XAUUSD"],
    "us": ["KO", "AAPL"],
    "hk": ["MPNGY", "MNMXF", "MMXGY"],
}
# Match the publisher's tags AND the headline. QQQ and SOXX also cover index drivers.
_TAGS = {
    "crypto": {
        "BTC": ({"BTC.X"}, r"bitcoin|\bbtc\b"),
        "PEPE": ({"PEPE.X"}, r"\bpepe\b"),
    },
    "gold": {"GOLD": ({"XAUUSD", "GLD", "IAU", "GC_F"}, r"\bgold\b|\bxauusd\b")},
    "hk": {
        "0100.HK": ({"MNMXF", "MMXGY"}, r"\bminimax\b"),
        "3690.HK": ({"MPNGY", "MPNGF"}, r"\bmeituan\b"),
    },
    "us": {
        "AAPL": ({"AAPL"}, r"\bapple\b|\baapl\b|iphone"),
        "KO": ({"KO"}, r"coca.cola|\bko\b"),
        "QQQ": (
            {"QQQ"},
            r"nasdaq|\bqqq\b|s&p 500|dow |\bfed\b|\brate (?:hike|cut)|jobs report|big tech|tech stocks",
        ),
    },
    "chips": {
        "MU": ({"MU"}, r"micron|\bmu\b|\bdram\b|memory"),
        "SOXX": (
            {"SOXX"},
            r"\bsoxx\b|semiconductor|nvidia|\bnvda\b|micron|\bmu\b|chip|hynix|\bamd\b|\bintel\b|marvell|\bmrvl\b",
        ),
    },
}
_PARSE_ERRORS = (KeyError, ValueError, TypeError, AttributeError, IndexError, OverflowError)


def _plain(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


def _https(value: str) -> bool:
    if not isinstance(value, str) or any(ord(c) < 33 or c in '<>"\\' for c in value):
        return False
    try:
        parts = urlsplit(value)
        return parts.scheme == "https" and bool(parts.hostname) and not parts.username
    except ValueError:
        return False


def _ts(value: str) -> int:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("时间缺少时区")
    return int(stamp.timestamp())


def _valid_stamp(value, minimum, cutoff):
    return type(value) is int and minimum <= value <= cutoff


def asof(items: list[dict], cutoff: int) -> list[dict]:
    """时间均为 UTC 秒。过滤后再去重，不用未来的评论、点赞或回帖数决定排序。"""
    eligible = []
    for item in items:
        if not (
            isinstance(item, dict)
            and isinstance(item.get("id"), (str, int))
            and item["id"]
            and isinstance(item.get("title"), str)
            and item["title"].strip()
            and isinstance(item.get("comments"), list)
            and _https(item.get("url"))
            and _valid_stamp(item.get("ts"), 1, cutoff)
        ):
            continue
        valid = [
            c
            for c in item["comments"]
            if isinstance(c, dict)
            and _valid_stamp(c.get("ts"), item["ts"], cutoff)
            and _https(c.get("url"))
            and c.get("author")
            and isinstance(c.get("text"), str)
            and c["text"].strip()
        ]
        comments, links, texts = [], set(), set()
        for c in sorted(valid, key=lambda c: (c["ts"], c["url"])):
            key = " ".join(c["text"].casefold().split())
            if c["url"] not in links and key not in texts:
                comments.append({k: c[k] for k in ("text", "author", "ts", "url")})
                links.add(c["url"])
                texts.add(key)
        if comments:
            # Do not pass through provider metadata such as current scores or total replies.
            keys = ("id", "title", "url", "ts", "sector", "symbols", "source", "community", "thread_url")
            row = {key: item[key] for key in keys if key in item}
            eligible.append({**row, "comments": comments})
    result, ids, urls, titles = [], set(), set(), set()
    for item in sorted(eligible, key=lambda a: (-a["ts"], str(a["id"]))):
        title = " ".join(item["title"].casefold().split())
        url = item["url"].split("#", 1)[0]
        if item["id"] in ids or url in urls or title in titles:
            continue
        result.append(item)
        ids.add(item["id"])
        urls.add(url)
        titles.add(title)
    return result


def _st_header(post, sector):
    user = post["user"]["username"]
    if not re.fullmatch(r"[A-Za-z0-9_]+", user) or len(post["links"]) != 1:
        return None
    link = post["links"][0]["url"]
    if not _https(link):
        return None
    host = urlsplit(link).hostname
    if user == "StocktwitsNews" and link.startswith("https://stocktwits.com/news/"):
        title = _plain(post["body"].splitlines()[0])
        source = "Stocktwits News"
    elif host in _LINK_DOMAINS and urlsplit(link).path.strip("/"):
        title = _plain(post["links"][0]["title"])
        source = host + " · Stocktwits 转帖"
    else:
        return None
    tags = {s["symbol"] for s in post["symbols"]}
    symbols = [
        key
        for key, (tickers, pattern) in _TAGS[sector].items()
        if tickers & tags and re.search(pattern, title, re.IGNORECASE)
    ]
    if not symbols:
        return None
    pid = int(post["id"])
    return dict(
        id=f"st-{pid}",
        sector=sector,
        symbols=symbols,
        title=title,
        url=link,
        ts=_ts(post["created_at"]),
        source=source,
        community="Stocktwits 投资社区",
        comments=[],
        thread_url=f"https://stocktwits.com/{user}/message/{pid}",
    )


def _st_item(thread, sector, pid):
    if thread["parent"]["id"] != pid:
        return None
    item = _st_header(thread["parent"], sector)
    if not item:
        return None
    poster = thread["parent"]["user"]["username"]
    for msg in thread["messages"]:
        try:
            rel = msg["conversation"]
            username = msg["user"]["username"]
            if (
                rel["parent_message_id"] != pid
                or rel["in_reply_to_message_id"] != pid
                or username == poster
                or not re.fullmatch(r"[A-Za-z0-9_]+", username)
            ):
                continue
            text = _plain(msg["body"]).removeprefix("@" + poster).strip()
            if not text:
                continue
            item["comments"].append(
                dict(
                    author=username,
                    text=text[:360],
                    ts=_ts(msg["created_at"]),
                    url=f"https://stocktwits.com/{username}/message/{int(msg['id'])}",
                )
            )
        except _PARSE_ERRORS:
            continue
    return item


def _hn_item(story, name, pid):
    title = _plain(story["title"])
    if (
        story["id"] != pid
        or story["type"] != "story"
        or not _https(story["url"])
        or not re.search(r"\b" + name + r"\b", title, re.IGNORECASE)
    ):
        return None
    if name == "MiniMax" and not re.search(
        r"\b(?:AI|M\d|H\d|model|models|OpenRouter|LLM|shares|IPO|MFlashKV)", title, re.IGNORECASE
    ):
        return None
    item = dict(
        id=f"hn-{pid}",
        sector="hk",
        symbols=[_HK[name]],
        title=title,
        url=story["url"],
        ts=int(story["created_at_i"]),
        source="Hacker News · " + urlsplit(story["url"]).hostname,
        community="Hacker News 技术社区（未核实投资者身份）",
        comments=[],
        thread_url=_HN_ITEM + str(pid),
    )
    for reply in story["children"]:
        try:
            if (
                reply["type"] != "comment"
                or reply["parent_id"] != pid
                or reply["story_id"] != pid
                or reply["author"] == story["author"]
            ):
                continue
            text = _plain(reply["text"])
            if text and text.casefold() not in {"[dead]", "[deleted]"}:
                item["comments"].append(
                    dict(
                        author=reply["author"],
                        text=text[:360],
                        ts=int(reply["created_at_i"]),
                        url=_HN_ITEM + str(int(reply["id"])),
                    )
                )
        except _PARSE_ERRORS:
            continue
    return item


def _tiger_page(raw):
    """Read only the public list or reply data embedded in the rendered page."""
    match = re.search(r'id="__APP_DATA__">(.*?)</textarea>', raw.decode("utf8"), re.DOTALL)
    if not match:
        return {}
    obj = json.loads(html.unescape(match[1]))
    data = obj["data"]
    if "newsData" in data:
        return {
            "headlines": [
                {"id": m["id"], "title": m["title"], "ts": m["pubTimestamp"]}
                for m in data["newsData"]["listData"]
            ]
        }
    if data.get("need_auth") or data.get("need_login_tip"):
        return {}
    return {k: data[k] for k in ("id", "title", "media", "pubTimestamp")} | {
        "comments": obj.get("commentList") or []
    }


def _tiger_item(raw, code, pid):
    symbol, pattern = _HK_HEADLINES[code]
    title = _plain(raw["title"])
    if str(raw["id"]) != str(pid) or not re.search(pattern, title, re.IGNORECASE):
        return None
    link = _TIGER + "news/" + str(pid)
    item = dict(
        id=f"tiger-{pid}",
        sector="hk",
        symbols=[symbol],
        title=title,
        url=link,
        ts=int(raw["pubTimestamp"]),
        source=_plain(raw["media"]) or "老虎资讯",
        community="老虎投资社区",
        thread_url=link,
        comments=[],
    )
    for c in raw["comments"]:
        try:
            if str(c["repostId"]) != str(pid):
                continue
            # The site supplies millisecond modification times. Round up to the
            # first whole second when this version could have been available.
            ms = max(int(c["gmtCreate"]), int(c.get("gmtModify") or 0))
            item["comments"].append(
                dict(
                    text=_plain(c["text"])[:360],
                    author=_plain(c["author"]["name"]),
                    ts=(ms + 999) // 1000,
                    url=_TIGER + "post/" + str(int(c["id"])),
                )
            )
        except _PARSE_ERRORS:
            continue
    return item


def _tiger_threads(cutoff):
    targets = {}
    for code, (_, pattern) in _HK_HEADLINES.items():
        data = _get(_TIGER + "stock/" + code + "/news")
        for headline in data.get("headlines", [])[:20]:
            try:
                if _valid_stamp(headline["ts"], cutoff - 30 * _DAY, cutoff) and re.search(
                    pattern, headline["title"], re.IGNORECASE
                ):
                    targets[int(headline["id"])] = code
            except _PARSE_ERRORS:
                continue

    def read(pid):
        try:
            return _tiger_item(_get(_TIGER + "news/" + str(pid)), targets[pid], pid)
        except _PARSE_ERRORS:
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        return [item for item in pool.map(read, targets) if item]


# Shared by sector workers. Only fixed provider hosts and integer IDs are
# requested, never arbitrary URLs found in a post.
_feed_lock = Lock()


@lru_cache(maxsize=96)
def _request(url: str, window: int) -> dict:
    tiger = url.startswith(_TIGER)
    headers = {"User-Agent": "LeekSimulator/1.0", "Accept": "text/html" if tiger else "application/json"}
    try:
        with urlopen(Request(url, headers=headers), timeout=5) as r:
            body = r.read(2_000_000)
            data = _tiger_page(body) if tiger else json.loads(body)
        return data if isinstance(data, dict) else {}
    except (OSError, HTTPException, KeyError, TypeError, AttributeError, ValueError, RecursionError):
        return {}


def _get(url):
    if url.startswith(_TIGER):
        return _tiger_cached(url, int(time.time()) // (6 * 3600))
    window = int(time.time()) // 300
    if url.startswith(_ST + "user/StocktwitsNews"):
        # A cache miss in one sector shouldn't cause four identical requests.
        with _feed_lock:
            return _request(url, window)
    return _request(url, window)


# Keep a separate cache because this provider needs one page per headline.
@lru_cache(maxsize=96)
def _tiger_cached(url, window):
    return _request(url, window)


def _page(stream, cursor=None):
    url = _ST + stream + ".json"
    if cursor is not None:
        url += "?max=" + str(cursor)
    posts = _get(url).get("messages")
    if not isinstance(posts, list):
        return []
    return [
        m
        for m in posts
        if isinstance(m, dict) and type(m.get("id")) is int and isinstance(m.get("created_at"), str)
    ]


def _seek(stream, cutoff):
    """Locate the first page spanning cutoff. IDs are only a cursor, never a date."""
    page = _page(stream)
    if not page or _ts(page[-1]["created_at"]) <= cutoff:
        return page
    # Approximate volume seeds a secant search. Verify all boundaries using UTC.
    high, high_ts = page[0]["id"], _ts(page[0]["created_at"])
    step = int((high_ts - cutoff) * 90_000 / _DAY)
    low = low_ts = fallback = None
    for _ in range(10):
        if low is None:
            guess = max(1, high - max(step, 1))
        else:
            if high - low <= 1:
                break
            guess = low + int((high - low) * (cutoff - low_ts) / (high_ts - low_ts))
            # If the target is in a gap between posts, sample just after it.
            # A page containing only earlier posts would miss some headlines.
            if cutoff - low_ts < 6 * 3600:
                guess += 20_000
            guess = max(low + 1, min(high - 1, guess))
        found = _page(stream, guess)
        if not found:
            break
        latest, oldest = _ts(found[0]["created_at"]), _ts(found[-1]["created_at"])
        if oldest <= cutoff <= latest:
            return found
        if latest < cutoff:
            low, low_ts, fallback = guess, latest, found
            # A known newer page will cover the gap when paginating backwards.
            if high_ts - cutoff < 6 * 3600:
                break
        else:
            step = int((high - found[-1]["id"]) * (oldest - cutoff) / max(1, high_ts - oldest))
            page, high, high_ts = found, found[-1]["id"], oldest
    if fallback and high_ts - cutoff > _DAY:
        return fallback
    return page


def _candidates(stream, sector, cutoff, pages, historical):
    try:
        page = _seek(stream, cutoff) if historical else _page(stream)
        seen = set()
        for n in range(pages):
            if not page or page[-1]["id"] in seen:
                break
            seen.add(page[-1]["id"])
            for post in page:
                try:
                    if not post.get("conversation", {}).get("replies"):
                        continue
                    header = _st_header(post, sector)
                    if header and cutoff - 30 * _DAY <= header["ts"] <= cutoff:
                        yield post["id"]
                except _PARSE_ERRORS:
                    continue
            if n + 1 >= pages or _ts(page[-1]["created_at"]) < cutoff - 30 * _DAY:
                break
            page = _page(stream, page[-1]["id"] - 1)
    except _PARSE_ERRORS:
        return


def _stocktwits(sector, cutoff, historical):
    ids = {}
    if sector != "hk":
        for pid in _candidates("user/StocktwitsNews", sector, cutoff, 20, historical):
            ids[pid] = None
            if not historical and len(ids) >= 10:
                break
    if not historical:
        for ticker in _EXTRA_STREAMS.get(sector, []):
            for pid in _candidates("symbol/" + ticker, sector, cutoff, 3, False):
                ids[pid] = None
                if len(ids) >= 20:
                    break

    def read(pid):
        try:
            return _st_item(_get(_ST + f"conversation/{pid}.json"), sector, pid)
        except _PARSE_ERRORS:
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        return [item for item in pool.map(read, ids) if item]


def _hn_threads(cutoff):
    candidates = []
    for name in _HK:
        query = urlencode(
            dict(
                query=name,
                tags="story",
                hitsPerPage=100,
                typoTolerance="false",
                restrictSearchableAttributes="title",
                numericFilters=f"created_at_i>={cutoff - 30 * _DAY},created_at_i<={cutoff}",
            )
        )
        hits = _get(_HN + "search_by_date?" + query).get("hits")
        if not isinstance(hits, list):
            continue
        for hit in hits[:12]:
            try:
                if hit["num_comments"] and _https(hit["url"]):
                    candidates.append((name, int(hit["objectID"])))
            except _PARSE_ERRORS:
                continue

    def read(pair):
        name, pid = pair
        try:
            return _hn_item(_get(_HN + "items/" + str(pid)), name, pid)
        except _PARSE_ERRORS:
            return None

    with ThreadPoolExecutor(max_workers=3) as pool:
        return [item for item in pool.map(read, candidates) if item]


def _collect(sector: str, cutoff: int, historical: bool) -> list[dict]:
    if sector not in _TAGS:
        raise ValueError(f"未知板块 {sector!r}")
    rows = _stocktwits(sector, cutoff, historical)
    if sector == "hk":
        rows.extend(_hn_threads(cutoff))
        if not historical:
            rows.extend(_tiger_threads(cutoff))
    paired = asof(rows, cutoff)
    return [
        {**row, "comments": row["comments"][:6]} for row in paired if row["ts"] >= cutoff - 30 * _DAY
    ][:20]


def fetch(sector: str) -> list[dict]:
    """获取板块近期新闻与可核验的直接回复。没有可用配对时返回空列表。"""
    return _collect(sector, int(time.time()), False)


def history(sector: str, cutoff: int) -> list[dict]:
    """从公开存档按时间回溯，返回截止 UTC 秒之前至多 30 天的可用配对。"""
    return _collect(sector, min(cutoff, int(time.time())), True)
