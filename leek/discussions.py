"""Public trader posts and first-level replies, sampled independently of the news feed."""

from __future__ import annotations

import html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from hashlib import sha256
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, unquote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .comments import SECRET
from .model import DAY

_ST = "https://api.stocktwits.com/api/2/streams/"
_TIGER = "https://www.laohu8.com/"
_SINA = "https://guba.sina.cn/"
_SINA_INDEX = "https://guba.sina.com.cn/"
_CST = timezone(timedelta(hours=8))
_CODES = {
    "BTC": ("BTC.X",),
    "PEPE": ("PEPE.X",),
    "GOLD": ("GLD", "GC_F", "XAUUSD"),
    "QQQ": ("QQQ",),
    "MU": ("MU",),
    "KO": ("KO",),
    "AAPL": ("AAPL",),
    "3690.HK": ("MPNGY",),
    "0100.HK": ("MMXGY", "MNMXF"),
}
_HK = {"0100.HK": "00100", "3690.HK": "03690"}
_BAD = (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError)
_NOISE = re.compile(r"https?://\S+|@\w+|\$[^\s$()]+\(\d{5}\)\$|\$[A-Za-z][\w.]*", re.I)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@lru_cache(maxsize=96)
def _request(url, window):
    tiger = url.startswith(_TIGER)
    sina = url.startswith((_SINA, _SINA_INDEX))
    headers = {
        "User-Agent": "LeekSimulator/1.0",
        "Accept": "text/html" if tiger or sina else "application/json",
    }
    try:
        with build_opener(_NoRedirect).open(Request(url, headers=headers), timeout=5) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000 or response.status != 200:
                raise ValueError
            if sina:
                year = parsedate_to_datetime(response.headers["Date"]).astimezone(_CST).year
                return raw.decode("gb18030"), year
        if tiger:
            match = re.search(r'id="__APP_DATA__">(.*?)</textarea>', raw.decode("utf8"), re.DOTALL)
            obj = json.loads(html.unescape(match[1]))
            data = obj["data"]
            if data.get("need_auth") or data.get("need_login_tip") or data.get("subscribersOnly"):
                raise ValueError
        else:
            obj = json.loads(raw)
            if obj["response"]["status"] != 200 or not isinstance(obj["messages"], list):
                raise ValueError
        return obj
    except HTTPError as exc:
        exc.close()
        raise RuntimeError(f"公开讨论请求失败 HTTP {exc.code}") from None
    except (OSError, HTTPException, RecursionError, *_BAD):
        if sina:
            raise RuntimeError("新浪股市汇公开页暂不可用") from None
        raise RuntimeError("老虎社区公开页暂不可用" if tiger else "Stocktwits 公开流暂不可用") from None


def _get(url):
    return _request(
        url, int(time.time()) // (3600 if url.startswith((_TIGER, _SINA, _SINA_INDEX)) else 300)
    )


def _positive(n):
    if type(n) is not int or n <= 0:
        raise ValueError
    return n


def _text(value):
    if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
        raise ValueError
    text = " ".join(html.unescape(value).split())
    if (
        not any(c.isalnum() for c in _NOISE.sub("", text))
        or text.lower() in ("[deleted]", "[removed]")
        or SECRET.search(unquote(text))
    ):
        raise ValueError
    return text


def _author(source, user_id):
    return sha256(f"{source}/{_positive(user_id)}".encode()).hexdigest()[:20]


def _item(symbol, source, url, ts, uid, text, parent=None):
    row = dict(
        symbol=symbol,
        source=source,
        url=url,
        ts=ts,
        author=_author(source, uid),
        text=text,
        kind="reply" if parent else "post",
        parentUrl=parent["url"] if parent else "",
    )
    if parent:
        if parent["author"] == row["author"] or ts < parent["ts"] or url == parent["url"]:
            raise ValueError
        row["parentTitle"] = parent["text"][:180]
    return row


def _stamp(message):
    stamp = datetime.fromisoformat(message["created_at"].replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError
    return _positive(int(stamp.timestamp()) + bool(stamp.microsecond))


def _page(ticker, cursor=None):
    url = _ST + f"symbol/{ticker}.json"
    obj = _get(url if cursor is None else url + f"?max={cursor}")
    if obj["symbol"]["symbol"] != ticker:
        raise ValueError
    page = []
    for msg in obj["messages"]:
        try:
            page.append((_positive(msg["id"]), _stamp(msg), msg))
        except _BAD:
            continue
    if obj["messages"] and not page:
        raise ValueError
    return sorted(page, key=lambda row: -row[0])


def _seek(ticker, end):
    """Estimate a max-ID cursor. Only message timestamps determine eligibility."""
    page = _page(ticker)
    if not page or page[-1][1] <= end:
        return page
    high, high_ts, _ = page[-1]
    # Stocktwits message IDs are global. Refine the rate estimate on each probe.
    step = max(1, (high_ts - end) * 90_000 // DAY)
    low = low_ts = 0
    older = []
    for _ in range(9):
        if high - low < 2:
            break
        if low:
            step = (high - low) * (high_ts - end) // (high_ts - low_ts)
        cursor = max(low + 1, high - max(1, step))
        found = _page(ticker, cursor)
        if not found:
            break
        newest, latest, _ = found[0]
        oldest, earliest, _ = found[-1]
        if earliest <= end <= latest:
            return found
        if latest < end:
            low, low_ts, older = newest, latest, found
            if end - latest < 60:
                break
        elif oldest < high:
            step = (high - oldest) * (earliest - end) // max(1, high_ts - earliest)
            high, high_ts = oldest, earliest
        else:
            break
    return older


def _st_row(symbol, msg, parent=None):
    user = msg["user"]
    name = user["username"]
    if user.get("official") or name == "StocktwitsNews" or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError
    text = _text(re.sub(r"^\s*@\w+\b", "", msg["body"]) if parent else msg["body"])
    url = f"https://stocktwits.com/{name}/message/{_positive(msg['id'])}"
    row = _item(symbol, "Stocktwits", url, _stamp(msg), user["id"], text, parent)
    # The author's optional per-message stance is distinct from text classification.
    # Never attribute quoted sentiment, multi-symbol tags, or the parent's tag to a reply.
    try:
        labels = msg["symbols"]
        basic = msg["entities"]["sentiment"]["basic"]
        if (
            len(labels) == 1
            and labels[0]["symbol"] in _CODES[symbol]
            and basic in ("Bullish", "Bearish")
            and not any(msg.get(k) for k in ("reshare_message", "quoted_message", "repost"))
            and not re.match(r"^\s*(?:RT\s+@|>|转发微博|//@)", text, re.I)
        ):
            row["declared"] = basic.lower()
    except _BAD:
        pass
    return row


def _st_replies(symbol, pid, post, end):
    try:
        thread = _get(_ST + f"conversation/{pid}.json")
        root = _st_row(symbol, thread["parent"])
        # Conversation endpoints sometimes omit the optional sentiment entity.
        if any(root.get(k) != post[k] for k in post if k != "declared"):
            return []
    except (RuntimeError, *_BAD):
        return []
    rows = []
    for msg in thread["messages"]:
        try:
            rel = msg["conversation"]
            if (
                rel["parent_message_id"] != pid
                or rel["in_reply_to_message_id"] != pid
                or rel.get("parent")
            ):
                continue
            tags = {s["symbol"] for s in msg.get("symbols", [])}
            if tags and tags.isdisjoint(_CODES[symbol]):
                continue
            reply = _st_row(symbol, msg, post)
            if reply["ts"] <= end:
                rows.append(reply)
        except _BAD:
            continue
    return sorted(rows, key=lambda row: (row["ts"], row["url"]))[:8]


def _stocktwits(symbol, ticker, start, end, historical):
    page = _seek(ticker, end) if historical else _page(ticker)
    posts = {}
    targets = {}
    for n in range(2):
        for pid, ts, msg in page:
            try:
                if not start <= ts <= end or pid in posts:
                    continue
                tags = {s["symbol"] for s in msg["symbols"]}
                rel = msg.get("conversation", {})
                if ticker not in tags or rel.get("in_reply_to_message_id") or rel.get("parent") is False:
                    continue
                # Exclude tag lists attached to another asset's post.
                if tags.difference(_CODES[symbol]) and not re.match(
                    r"^\s*\$" + re.escape(ticker) + r"(?![\w.])", msg["body"], re.I
                ):
                    continue
                post = _st_row(symbol, msg)
                posts[pid] = post
                if rel.get("parent_message_id") == pid and rel.get("replies", 0) > 0:
                    targets[pid] = post
            except _BAD:
                continue
        if n or not page or len(posts) >= 12 or page[-1][1] <= start or page[-1][0] <= 1:
            break
        try:
            page = _page(ticker, page[-1][0])
        except (RuntimeError, *_BAD):
            if not posts:
                raise
            break
    rows = list(posts.values())
    for pid in list(targets)[:4]:
        rows.extend(_st_replies(symbol, pid, targets[pid], end))
    return rows


def _tiger_stamp(obj):
    latest = max(_positive(obj["gmtCreate"]), obj.get("gmtModify") or 0, obj.get("gmtUserModify") or 0)
    return (_positive(latest) + 999) // 1000


def _tiger_replies(symbol, pid, post, end):
    try:
        page = _get(post["url"])
        obj = page["data"]
        if (
            obj["id"] != pid
            or obj.get("repostId")
            or _HK[symbol] not in obj["symbols"]
            or _author("老虎社区", obj["author"]["id"]) != post["author"]
            or _tiger_stamp(obj) != post["ts"]
        ):
            return []
    except (RuntimeError, *_BAD):
        return []
    rows = []
    for comment in page.get("commentList") or []:
        try:
            if (
                comment["objectId"] != pid
                or comment.get("supId")
                or comment.get("prevId")
                or comment.get("commentType") != "valid"
            ):
                continue
            text = _text(comment["text"])
            # Tiger comments are rendered on the post. Their IDs are not post permalinks.
            url = post["url"] + "#:~:text=" + quote(text[:72], safe="").replace("-", "%2D")
            ts = _tiger_stamp(comment)
            if ts <= end:
                reply = _item(symbol, "老虎社区", url, ts, comment["authorId"], text, post)
                rows.append(dict(reply, linkBasis="thread"))
        except _BAD:
            continue
    return rows


def _tiger(symbol, start, end):
    code = _HK[symbol]
    obj = _get(_TIGER + "stock/" + code)
    data = obj["data"]
    cards = data["tweetData"]["list"]
    if (
        obj["symbol"] != code
        or obj["tab"] != "community"
        or data["stockData"]["market"] != "HK"
        or data["stockData"]["symbol"] != code
        or not isinstance(cards, list)
    ):
        raise ValueError
    rows = []
    targets = {}
    for card in cards[:10]:
        try:
            msg = card["cardData"][0]
            pid = _positive(int(msg["tweetId"]))
            tags = set(msg["symbols"])
            if (
                card["cardType"] != "TWEET"
                or card["cardId"] != f"TWEET.{pid}"
                or msg["auditStatus"] != "PASSED"
                or msg.get("subscribersOnly")
                or msg.get("commentAndTweetFlag")
                or msg.get("repostId")
                or code not in tags
                or tags.difference(_CODES[symbol], {code})
            ):
                continue
            ts = _tiger_stamp(msg)
            if not start <= ts <= end:
                continue
            url = _TIGER + f"post/{pid}"
            post = _item(symbol, "老虎社区", url, ts, int(msg["authorId"]), _text(msg["plainDigest"]))
            rows.append(post)
            if msg.get("commentCount", 0) > 0:
                targets[pid] = post
        except _BAD:
            continue
    for pid in list(targets)[:4]:
        rows.extend(_tiger_replies(symbol, pid, targets[pid], end))
    return rows


def _sina_stamp(body, year):
    value = re.search(r'<time class="time">([^<]+)</time>', body)[1]
    if len(value) == 11:
        value = f"{year}-{value}"
    dt = datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=_CST)
    # Do not let a post from later in the minute through a historical cutoff.
    return int(dt.timestamp()) + 59


def _sina_config(body, code):
    conf = json.loads(re.search(r"var PAGE_CONFIG = (\{[^\n]+\});", body)[1])
    if conf["stockCode"] != code or conf["stockMarket"] != "hk" or conf["stockType"] != "hk":
        raise ValueError
    return conf


def _sina_text(block, code, uid):
    if uid == 3031084391 or "新浪财经客户端" in block or "已编辑" in block or "编辑于" in block:
        raise ValueError
    match = re.search(r'<div class="content(?: open-mainpost)?"([^>]*)>(.*?)</div>', block, re.S)
    full = re.search(r'data-long="([^"]+)"', match[1])
    text = _text(re.sub(r"<[^>]+>", " ", unquote(full[1]) if full else match[2]))
    if text.startswith(("【", "弹幕欢乐炒股", "转发微博")) or set(re.findall(r"\((\d{5})\)", text)) - {
        code
    }:
        raise ValueError
    return text


def _sina_replies(block, year, symbol, post, bid, pid, end):
    rows = []
    for part in re.findall(r'<article class="reply-post [^>]+>.*?</article>', block, re.S)[:10]:
        try:
            rel = re.search(r'data-bid="(\d+)" data-tid="(\d+)" data-pid="(\d+)" data-uid="(\d+)"', part)
            if int(rel[1]) != bid or int(rel[2]) != pid or "user open-user" in part:
                continue
            ts = _sina_stamp(part, year)
            if ts <= end:
                uid = int(rel[4])
                item = _item(
                    symbol,
                    "新浪股市汇",
                    post["url"] + "#reply-" + rel[3],
                    ts,
                    uid,
                    _sina_text(part, _HK[symbol], uid),
                    post,
                )
                rows.append(dict(item, linkBasis="thread"))
        except _BAD:
            continue
    return rows


def _sina_archive(symbol, bid, start, end):
    # The mobile list contains only 30 recent items. Discover older thread IDs
    # from the dated public desktop index. Never count the truncated index title.
    code = _HK[symbol]
    seen = set()
    targets = []
    for n in range(1, 7):
        body, year = _get(_SINA_INDEX + f"?s=bar&name={code[1:]}hk&type=0&page={n}")
        if f"bid:'{bid}'" not in body or f'var papercode = "{code[1:]}hk"' not in body:
            raise ValueError
        stamps = []
        for row in re.findall(r'<tr class="[^"]*">.*?</tr>', body, re.S):
            mid = re.search(rf'\?s=thread&tid=(\d+)&bid={bid}"', row)
            dt = re.search(r"<td>(?:(\d{4})年)?(\d+)月(\d+)日\s*</td>", row)
            if not mid or not dt:
                continue
            day = int(datetime(int(dt[1] or year), int(dt[2]), int(dt[3]), tzinfo=_CST).timestamp())
            stamps.append(day)
            pid = int(mid[1])
            if start < day + DAY and day <= end and pid not in seen and "approve_co" not in row:
                targets.append(pid)
                seen.add(pid)
        if not stamps or max(stamps) < start - DAY or len(targets) >= 12:
            break
    return targets[:12]


def _sina(symbol, start, end, historical):
    code = _HK[symbol]
    body, year = _get(_SINA + f"list_hk{code}.html")
    conf = _sina_config(body, code)
    bid = _positive(int(conf["bid"]))
    rows = {}
    targets = []
    oldest = _positive(conf["latestPostsRelateValue"])
    if historical and start < oldest and end >= oldest - 120 * DAY:
        targets = _sina_archive(symbol, bid, start, end)
    for block in re.findall(r'<article class="normal-post [^>]*>.*?</article>', body, re.S)[:30]:
        try:
            rel = re.search(r'data-bid="(\d+)" data-tid="(\d+)" data-uid="(\d+)"', block)
            if int(rel[1]) != bid:
                continue
            pid, uid = int(rel[2]), int(rel[3])
            ts = _sina_stamp(block, year)
            if not start <= ts <= end:
                continue
            url = _SINA + f"view_{bid}_{pid}.html"
            text = _sina_text(block.split("<footer", 1)[0], code, uid)
            rows[pid] = _item(symbol, "新浪股市汇", url, ts, uid, text)
            if 'class="comments-wrapper"' in block and len(targets) < 4:
                targets.append(pid)
        except _BAD:
            continue
    replies = []
    for pid in dict.fromkeys(targets):
        url = _SINA + f"view_{bid}_{pid}.html"
        try:
            page, year = _get(url)
            config = _sina_config(page, code)
            if int(config["bid"]) != bid or int(config["tid"]) != pid:
                continue
            block = page.split('<section class="s-mainpost">', 1)[1].split("<footer", 1)[0]
            uid = int(re.search(r'href="/user_(\d+)\.html"', block)[1])
            ts = _sina_stamp(block, year)
            if not start <= ts <= end:
                continue
            post = _item(symbol, "新浪股市汇", url, ts, uid, _sina_text(block, code, uid))
            if pid in rows and rows[pid] != post:
                continue
            rows[pid] = post
            replies.extend(_sina_replies(page, year, symbol, post, bid, pid, end))
        except (RuntimeError, *_BAD):
            continue
    return [*rows.values(), *replies]


def _collect(symbol, start, end, historical, source=None):
    if (
        not isinstance(symbol, str)
        or symbol not in _CODES
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start <= end
    ):
        raise ValueError("请使用自选标的代码和有效的 UTC 秒区间")
    end = min(end, int(time.time()))
    if start > end:
        return []
    rows = {}
    failed = False
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = []
        if symbol in _HK:
            if source in (None, "tiger"):
                jobs.append(pool.submit(_tiger, symbol, start, end))
            if source in (None, "sina"):
                jobs.append(pool.submit(_sina, symbol, start, end, historical))
        jobs += [
            pool.submit(_stocktwits, symbol, code, start, end, historical)
            for code in _CODES[symbol]
            if source in (None, "st")
        ]
        for job in jobs:
            try:
                items = job.result()
            except (RuntimeError, *_BAD):
                failed = True
                continue
            for item in items:
                rows[item["url"]] = item
    if failed and not rows:
        raise RuntimeError("公开讨论流暂不可用")
    return sorted(rows.values(), key=lambda row: (-row["ts"], row["url"]))


def fetch(symbol: str, now: int) -> list[dict]:
    """Sample recent public posts (up to 30 days old) and their direct replies."""
    if type(now) is not int:
        raise ValueError("请使用 UTC 整数秒")
    return _collect(symbol, max(0, now - 30 * DAY), now, False)


def history(symbol: str, start: int, end: int) -> list[dict]:
    """Bounded sample near the end of [start, end], in UTC seconds. Not a census."""
    return _collect(symbol, start, end, True)


def _single(symbol, now, source):
    if type(now) is not int:
        raise ValueError("请使用 UTC 整数秒")
    return _collect(symbol, max(0, now - 30 * DAY), now, False, source)


def fetch_sina(symbol, now):
    return _single(symbol, now, "sina")


def fetch_st(symbol, now):
    return _single(symbol, now, "st")


def fetch_tiger(symbol, now):
    return _single(symbol, now, "tiger")
