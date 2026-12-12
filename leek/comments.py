"""Import public posts and direct replies from local files. Never fetch links."""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urlsplit

from .model import ASSETS, ROOT

FIELDS = ("symbol", "source", "title", "post_url", "post_time", "reply_url", "reply_time", "text")
# A guard against common copy/paste mistakes. The caller must still remove private data.
SECRET = re.compile(
    r"sk-[\w-]{16,}|-----BEGIN [^\n]*PRIVATE KEY|bearer\s+\S+|"
    r"(?:password|passwd|cookie|authorization|api[-_]?key|secret|token|session(?:id)?|"
    r"signature|密码|密钥|私钥)\s*[:=：]",
    re.I,
)


def _path(folder, symbol):
    if symbol not in ASSETS:
        raise ValueError("未知标的，请使用项目自选代码")
    return Path(folder) / "private-comments" / (symbol + ".json")


def load(folder, symbol):
    """Read the uncut archive. Call runtime.valid_items for each observation time."""
    path = _path(folder, symbol)
    if not path.is_file():
        return []
    items = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(items, list) or any(
        not isinstance(item, dict)
        or item.get("symbols") != [symbol]
        or item.get("sector") != ASSETS[symbol][2]
        for item in items
    ):
        raise ValueError("本地评论文件与标的不符")
    return items


def _stamp(text):
    match = re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[T ]\d\d:\d\d(:\d\d(?:\.\d{1,6})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", text
    )
    if not match:
        raise ValueError("时间必须含日期、时分与明确时区，如 2026-06-28T15:20:00+08:00")
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("无效的日期或时间") from None
    # A reply shown only to the minute could have arrived after the cutoff second.
    return stamp if match[1] else stamp.replace(second=59)


def _seconds(stamp):
    # The archive is in integer UTC seconds. Never round a later reply down to the cutoff.
    return int(stamp.timestamp()) + bool(stamp.microsecond)


def _check_url(link):
    p = urlsplit(link)
    if (
        p.scheme != "https"
        or not p.hostname
        or "." not in p.hostname
        or p.username is not None
        or any(ord(c) < 33 or c in '<>"\\' for c in link)
    ):
        raise ValueError("请提供不含登录信息的公开 HTTPS 链接")


def _read(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as stream:
        suffix = Path(path).suffix.lower()
        if suffix == ".csv":
            reader = csv.DictReader(stream, strict=True)
            if len(reader.fieldnames or ()) != len(FIELDS):
                raise ValueError("请使用 docs/comments-template.csv 的 8 列表头")
            rows = list(reader)
        elif suffix == ".json":
            rows = json.load(stream)
        else:
            raise ValueError("只接受 CSV 或 JSON 文件")
    if not isinstance(rows, list) or not rows:
        raise ValueError("请提供至少一条公开原帖与回复的配对记录")
    return rows


def _pair(raw):
    if (
        not isinstance(raw, dict)
        or set(raw) != set(FIELDS)
        or any(not isinstance(v, str) or not v.strip() for v in raw.values())
    ):
        raise ValueError("字段须与 CSV 模板一致，八项均为非空文本")
    row = {k: v.strip() for k, v in raw.items()}
    if any(SECRET.search(unquote(v)) for v in row.values()):
        raise ValueError("可能含凭据，请先移除私密信息")
    symbol = row["symbol"].upper()
    if symbol not in ASSETS:
        raise ValueError("未知标的，请使用项目自选代码")
    post, reply = row["post_url"], row["reply_url"]
    for link in (post, reply):
        _check_url(link)
    if post == reply:
        raise ValueError("请提供可定位回复的独立链接或真实锚点")
    published, replied = _stamp(row["post_time"]), _stamp(row["reply_time"])
    if not 0 < published.timestamp() <= replied.timestamp() <= time.time():
        raise ValueError("回复不能早于原帖或晚于当前时间")
    item = dict(
        id="local-" + sha256(post.encode()).hexdigest(),
        sector=ASSETS[symbol][2],
        symbols=[symbol],
        source=row["source"],
        community=row["source"] + " · 本地导入",
        url=post,
        thread_url=post,
        title=row["title"],
        ts=_seconds(published),
    )
    comment = dict(author="匿名", text=row["text"], ts=_seconds(replied), url=reply)
    return symbol, item, comment


def _append(posts, links, item, reply):
    post = posts.setdefault(item["url"], dict(item, comments=[]))
    if any(post[k] != v for k, v in item.items()):
        raise ValueError("同一原帖的内容、时间或来源不一致，请核对版本")
    ref = (post["url"], reply)
    if reply["url"] in links:
        if links[reply["url"]] != ref:
            raise ValueError("同一回复链接对应了不同的原帖、内容或时间")
        return
    links[reply["url"]] = ref
    post["comments"].append(reply)


def ingest(path, folder=ROOT / "data"):
    """Validate all rows before replacing any per-symbol archive."""
    archives = {}
    for index, raw in enumerate(_read(path), 1):
        try:
            symbol, item, reply = _pair(raw)
            if symbol not in archives:
                existing = load(folder, symbol)
                archives[symbol] = (
                    {p["url"]: p for p in existing},
                    {c["url"]: (p["url"], c) for p in existing for c in p["comments"]},
                )
            _append(*archives[symbol], item, reply)
        except ValueError as exc:
            raise ValueError(f"第 {index} 条记录，{exc}") from None
    counts = {}
    for symbol, (posts, links) in archives.items():
        # Keep separate posts even when their titles coincide. Dedup at the actual cutoff.
        items = sorted(posts.values(), key=lambda p: (p["ts"], p["url"]))
        for item in items:
            item["comments"].sort(key=lambda c: (c["ts"], c["url"]))
        target = _path(folder, symbol)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=target.parent, encoding="utf8", delete=False) as out:
            json.dump(items, out, ensure_ascii=False, indent=2)
            out.write("\n")
        Path(out.name).replace(target)
        counts[symbol] = (len(posts), len(links))
    return counts


def main():
    parser = argparse.ArgumentParser(
        description="从 CSV 或 JSON 导入公开帖子与直接回复。仅写本地，不联网。"
    )
    parser.add_argument("file", type=Path, help="按 docs/comments-template.csv 整理的文件")
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="本地数据目录")
    args = parser.parse_args()
    try:
        for symbol, (posts, replies) in ingest(args.file, args.data).items():
            print(f"{symbol} 本地累计 {posts} 篇原帖，{replies} 条回复")
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
