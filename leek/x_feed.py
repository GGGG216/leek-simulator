"""Opt-in X recent search and offline import of public X API v2 search results."""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import unquote, urlencode

from .comments import SECRET
from .model import DAY

# GOLD can refer to a listed company. Numbers alone are not reliable HK tickers.
_TAGS = {
    "BTC": ("BTC",),
    "PEPE": ("PEPE",),
    "GOLD": ("XAUUSD", "GC_F"),
    "3690.HK": ("3690.HK", "03690.HK", "MPNGY", "MPNGF"),
    "0100.HK": ("0100.HK", "00100.HK", "MNMXF", "MMXGY"),
    "AAPL": ("AAPL",),
    "KO": ("KO",),
    "MU": ("MU",),
    "QQQ": ("QQQ",),
}
_CASHTAG = re.compile(r"(?<![\w$])\$(\w+(?:\.\w+)*)", re.ASCII)
_ID = re.compile(r"[1-9][0-9]{0,19}")
_LINK = "https://x.com/i/status/"
_MAX_BYTES = 16 * 1024 * 1024


def _token(symbol):
    if os.getenv("LEEK_X_ENABLE") != "1":
        return ""
    allowed = {s.strip().upper() for s in os.getenv("LEEK_X_SYMBOLS", "BTC").split(",")} & _TAGS.keys()
    if not allowed or (symbol is not None and (not isinstance(symbol, str) or symbol not in allowed)):
        return ""
    token = os.getenv("X_BEARER_TOKEN", "").strip()
    return token if re.fullmatch(r"[!-~]+", token) else ""


def enabled(symbol=None) -> bool:
    """Check local configuration without making a request."""
    return bool(_token(symbol))


def _request(symbol, token):
    # Quote compound tags for text search. Recheck every match in the post body.
    terms = [f"${tag}" if tag.isalpha() else f'"${tag}"' for tag in _TAGS[symbol]]
    tags = " OR ".join(terms)
    if len(terms) > 1:
        tags = f"({tags})"
    query = urlencode(
        {
            "query": f"{tags} (lang:en OR lang:zh-CN OR lang:zh-TW) -is:retweet",
            "tweet.fields": "author_id,created_at,lang,referenced_tweets,conversation_id,withheld,scopes",
            "expansions": "referenced_tweets.id,author_id",
            "user.fields": "protected,withheld",
            "max_results": 10,
            "sort_order": "recency",
        }
    )
    # One fixed HTTPS origin, no redirects, retries, pagination or links from posts.
    try:
        conn = HTTPSConnection("api.x.com", timeout=7)
        try:
            conn.request(
                "GET",
                "/2/tweets/search/recent?" + query,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                },
            )
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f"X 近期搜索失败，HTTP {response.status}")
            return response.read(_MAX_BYTES + 1)
        finally:
            conn.close()
    except (OSError, HTTPException, ValueError):
        raise RuntimeError("X 近期搜索连接失败") from None


def _stamp(post):
    value = post.get("created_at")
    if not isinstance(value, str):
        return None
    match = re.fullmatch(
        r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
        value,
        re.ASCII,
    )
    if not match:
        return None
    try:
        # Python 3.10 accepts only 3 or 6 fractional digits and numeric offsets.
        base, fraction, zone = match.groups("")
        stamp = base + "." + fraction.ljust(6, "0") + zone.replace("Z", "+00:00")
        return datetime.fromisoformat(stamp).timestamp()
    except (ValueError, OverflowError):
        return None


def _text(post, token):
    text = post.get("text")
    if not isinstance(text, str) or not text.strip() or re.search(r"[\x00\ud800-\udfff]", text):
        return ""
    decoded = unquote(text)
    if SECRET.search(decoded) or (token and (token in text or token in decoded)):
        return ""
    return " ".join(text.split())


def _public(post, protected):
    author = post.get("author_id")
    scopes = post.get("scopes", {})
    return (
        isinstance(author, str)
        and _ID.fullmatch(author)
        and author not in protected
        and not post.get("protected")
        and not post.get("withheld")
        and isinstance(scopes, dict)
        and not scopes.get("followers")
    )


def _item(post, symbol, now, days, parents, protected, token):
    pid = post.get("id")
    if not isinstance(pid, str) or not _ID.fullmatch(pid) or not _public(post, protected):
        return None
    if post.get("lang") not in ("zh", "zh-cn", "zh-tw", "zh-CN", "zh-TW", "en"):
        return None
    stamp = _stamp(post)
    if stamp is None or not now - days * DAY <= stamp <= now:
        return None
    text = _text(post, token)
    body = re.sub(r"https?://\S+", " ", text, flags=re.I)
    if not any(tag.upper() in _TAGS[symbol] for tag in _CASHTAG.findall(body)):
        return None

    # The v2 quickstart and the current OpenAPI schema use different names.
    refs = post.get("referenced_tweets", post.get("referenced_posts", []))
    if not isinstance(refs, list) or any(
        not isinstance(ref, dict) or ref.get("type") not in ("replied_to", "quoted") for ref in refs
    ):
        return None  # includes retweets
    replies = [ref.get("id") for ref in refs if ref["type"] == "replied_to"]
    parent_url = title = ""
    if replies:
        ref = replies[0]
        if len(replies) != 1 or not isinstance(ref, str) or not _ID.fullmatch(ref) or ref == pid:
            return None
        parent_url = _LINK + ref
        if ref in parents:
            parent = parents[ref]
            published = _stamp(parent)
            if published is None or published > stamp or not _public(parent, protected):
                return None
            title = _text(parent, token)[:180]
    elif post.get("conversation_id", pid) != pid or post.get("in_reply_to_user_id"):
        return None  # no direct parent ID, never guess from the thread's root
    return dict(
        symbol=symbol,
        source="X",
        url=_LINK + pid,
        ts=math.ceil(stamp),
        author="x-" + sha256(post["author_id"].encode()).hexdigest()[:16],
        text=text,
        kind="reply" if replies else "post",
        parentUrl=parent_url,
        parentTitle=title,
    )


def _parse(raw, symbol, now, days, token=""):
    if len(raw) > _MAX_BYTES:
        raise ValueError("X 数据超过 16 MiB，请缩小单次输入")
    try:
        page = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("无效的 X JSON") from None
    if (
        not isinstance(page, dict)
        or page.get("status", 200) != 200
        or not isinstance(page.get("meta", {}), dict)
    ):
        raise ValueError("需要公开 X API v2 搜索响应")
    data = page.get("data")
    if "data" not in page and page.get("meta", {}).get("result_count") == 0:
        data = []
    if not isinstance(data, list) or (
        not data and (page.get("errors") or page.get("meta", {}).get("result_count"))
    ):
        raise ValueError("X 搜索响应缺少有效数据")
    includes = page.get("includes", {})
    if not isinstance(includes, dict):
        raise ValueError("X 搜索扩展字段无效")
    users = includes.get("users", [])
    expanded = includes.get("tweets", includes.get("posts", []))
    if not isinstance(users, list) or not isinstance(expanded, list):
        raise ValueError("X 搜索扩展字段无效")
    posts = expanded + data
    if any(isinstance(p, dict) and ("dm_conversation_id" in p or "event_type" in p) for p in posts):
        raise ValueError("只接受公开 X 帖子")
    protected = {
        u["id"]
        for u in users
        if isinstance(u, dict)
        and (u.get("protected") or u.get("withheld"))
        and isinstance(u.get("id"), str)
    }
    parents = {p["id"]: p for p in posts if isinstance(p, dict) and isinstance(p.get("id"), str)}
    items = {}
    for post in data:
        if isinstance(post, dict):
            item = _item(post, symbol, now, days, parents, protected, token)
            if item:
                items.setdefault(item["url"], item)
    return sorted(items.values(), key=lambda item: (-item["ts"], item["url"]))


def _validate(symbol, now):
    if not isinstance(symbol, str) or symbol not in _TAGS:
        raise ValueError("不支持的 X 标的")
    if type(now) is not int or now <= 0:
        raise ValueError("需要正整数 UTC 截止秒")


def fetch(symbol, now) -> list[dict]:
    """One page from X recent search. Disabled access is distinct from zero results."""
    _validate(symbol, now)
    token = _token(symbol)
    if not token:
        raise RuntimeError("此标的未启用 X 近期搜索")
    return _parse(_request(symbol, token), symbol, now, 7, token)


def load(path, symbol, now) -> list[dict]:
    """Read a local public search response without any network access or token."""
    _validate(symbol, now)
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
    except (OSError, ValueError, TypeError):
        raise ValueError("无法读取本地 X 数据") from None
    return _parse(raw, symbol, now, 24)
