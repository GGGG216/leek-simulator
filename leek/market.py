"""公开行情。日线按交易日排序，盘中快照标为 complete=False。"""

from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote as escape
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

_CRYPTO = {"BTC", "PEPE"}
_HK = {"3690.HK", "0100.HK"}
_US = {"MU", "QQQ", "AAPL", "KO", "SOXX"}
_SYMBOLS = _CRYPTO | _HK | _US | {"GOLD"}
_FIELDS = ("open", "high", "low", "close", "volume")
_UTC = timezone.utc
_DAY = 86400


class MarketError(RuntimeError):
    """市场行情暂不可用。"""


def _read(url: str) -> tuple[object, int]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; LeekSimulator/1.0)", "Accept": "application/json"}
    with urlopen(Request(url, headers=headers), timeout=6) as response:
        payload = json.load(response)
        now = int(time.time())
        if response.headers.get("Date"):
            server_time = parsedate_to_datetime(response.headers["Date"])
            now = min(now, int(server_time.timestamp()))
    return payload, now


def _bar(day, end, observed, values, source):
    o, h, low, c, v = map(float, values)
    if not (
        all(map(math.isfinite, (o, h, low, c, v))) and v >= 0 and 0 < low <= min(o, c) <= max(o, c) <= h
    ):
        raise ValueError(f"{day} OHLCV 异常")
    return dict(
        date=day,
        ts=min(end, observed),
        complete=end <= observed,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
        source=source,
    )


def _binance(symbol, data, now):
    source = f"Binance · {symbol}USDT"
    bars = {}
    if not isinstance(data, list):
        raise ValueError("无效的现货行情")
    for row in data:
        start = int(row[0]) // 1000
        if start > now:
            continue
        if start % _DAY or int(row[6]) != (start + _DAY) * 1000 - 1:
            raise ValueError("非 UTC 日线")
        day = datetime.fromtimestamp(start, _UTC).date().isoformat()
        bars[day] = _bar(day, start + _DAY, now, row[1:6], source)
    return [bars[d] for d in sorted(bars)]


def _yahoo(symbol, data, now):
    result = data["chart"]["result"][0]
    meta = result["meta"]
    ticker = "GC=F" if symbol == "GOLD" else symbol
    if meta["symbol"] != ticker:
        raise ValueError("返回的行情代码有误")
    source = f"Yahoo Finance · {ticker}"
    tz = ZoneInfo("Asia/Hong_Kong" if symbol in _HK else "America/New_York")
    hour, minute = (16, 10) if symbol in _HK else (17 if symbol == "GOLD" else 16, 0)
    # 同一组原始 OHLCV，避免把含分红的 adjclose 与不含分红的 OHL 混用。
    values = result["indicators"]["quote"][0]
    observed = min(now, int(meta["regularMarketTime"]))
    bars = {}
    for i, start in enumerate(result.get("timestamp", [])):
        if start > observed:
            continue
        prices = [values[key][i] for key in _FIELDS]
        if None in prices:  # 稀疏的休市日占位，不前向填充
            continue
        local = datetime.fromtimestamp(start, tz)
        day = local.date().isoformat()
        end = int(local.replace(hour=hour, minute=minute, second=0).timestamp())
        # 港股竞价结束时间、期货最后一笔和提前收市日可能早于常规收盘。
        # 若行情仍显示盘中时间，留出半小时延迟窗口再认定已经收盘。
        available = now if now >= end + 1800 else observed
        bars[day] = _bar(day, end, available, prices, source)
    return [bars[d] for d in sorted(bars)]


def _request(symbol: str, path: str, *, history=False) -> list[dict]:
    if symbol in _CRYPTO:
        hosts = ("api.binance.com", "data-api.binance.vision")
        parse = _binance
    else:
        hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
        parse = _yahoo
    errors = []
    for host in hosts:
        try:
            bars = parse(symbol, *_read("https://" + host + path))
            if bars or history:
                return bars
            errors.append(f"{host} 无有效日线")
        except HTTPError as exc:
            with exc:
                if history and exc.code == 400 and b"Data doesn't exist for startDate" in exc.read(1024):
                    return []  # 请求截止日在上市前
            errors.append(f"{host} HTTP {exc.code}")
        except (
            OSError,
            HTTPException,
            ValueError,
            TypeError,
            IndexError,
            KeyError,
            OverflowError,
        ) as exc:
            errors.append(f"{host} {exc}")
    raise MarketError(f"{symbol} 行情获取失败，" + "，".join(errors))


def _path(symbol: str) -> str:
    if symbol not in _SYMBOLS:
        raise ValueError(f"不支持的行情代码 {symbol!r}")
    if symbol in _CRYPTO:
        return f"/api/v3/klines?symbol={symbol}USDT&interval=1d"
    ticker = escape("GC=F" if symbol == "GOLD" else symbol)
    return f"/v8/finance/chart/{ticker}?interval=1d"


def fetch(symbol: str) -> list[dict]:
    """取最近两年日线（加密资产 1000 天），按日期正序，可能含未收盘快照。"""
    query = "&limit=1000" if symbol in _CRYPTO else "&range=2y"
    return _request(symbol, _path(symbol) + query)


def quote(symbol: str) -> dict:
    """取最新快照，close 为最近成交价或收盘价，可能有延迟。"""
    query = "&limit=2" if symbol in _CRYPTO else "&range=5d"
    return _request(symbol, _path(symbol) + query)[-1]


def fetch_history(symbol: str, start: str, end: str) -> list[dict]:
    """按交易所当地日期 YYYY-MM-DD 取闭区间历史，未上市或无交易时返回空表。"""
    path = _path(symbol)
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end or first > last:
        raise ValueError("请按 YYYY-MM-DD 指定起止日期，结束日期应不早于开始日期")
    epoch = date(1970, 1, 1)
    cursor = (first - epoch).days * _DAY
    stop = min((last - epoch).days * _DAY + _DAY, int(time.time()) + _DAY)
    if cursor >= stop:
        return []
    if symbol in _CRYPTO:
        bars = []
        cursor = max(cursor, 0)
        while cursor < stop:
            query = f"&startTime={cursor * 1000}&endTime={stop * 1000 - 1}&limit=1000"
            page = _request(symbol, path + query, history=True)
            if not page:
                break
            next_start = page[-1]["ts"]
            if next_start <= cursor and page[-1]["complete"]:
                raise MarketError(f"{symbol} 历史行情分页没有推进")
            bars.extend(page)
            if len(page) < 1000 or not page[-1]["complete"]:
                break
            cursor = next_start
    else:
        # 时间参数按 UTC 秒计算。查询两端留出时差后，再按当地交易日截取。
        query = f"&period1={cursor - _DAY}&period2={stop + _DAY}"
        bars = _request(symbol, path + query, history=True)
    return [bar for bar in bars if start <= bar["date"] <= end]
