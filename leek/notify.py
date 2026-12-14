"""Server酱 Turbo outbox. Only the worker performs network I/O, outside SQLite locks."""

from __future__ import annotations

import ctypes
import http.client
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

from .model import ASSETS, DAY, PHASES

CHINA = timezone(timedelta(hours=8))
DEFAULTS = dict(
    enabled=False,
    symbols=list(ASSETS),
    phases=list(PHASES),
    minScore=80,
    invalidation=False,
    reversal=True,
    trend=True,
    rules=False,
    quietStart="",
    quietEnd="",
    dashboard="",
)
MAX_ATTEMPTS = 6
MAX_CONNECT_ATTEMPTS = 48
DISCONNECTED = "网络或 TLS 连接失败，尚未提交。"
SOURCES = {"trend": "已收盘日线", "deepseek": "DeepSeek", "rules": "规则推演"}
KEY = re.compile(r"SCT[A-Za-z0-9_-]{12,125}")
URL = re.compile(
    r"https://(?:[a-zA-Z0-9][a-zA-Z0-9-]{0,62}\.)+[a-zA-Z]{2,63}"
    r"(?::[1-9][0-9]{0,4})?(?:/[A-Za-z0-9./_~-]*)?(?:#[A-Za-z0-9_-]+)?"
)
UNCERTAIN = "未能确认服务商是否受理。请先核对推送日志，手动重试可能重复。"
WAITING = "('pending','retry')"


def _dpapi(value, protect):
    """Windows DPAPI binds the saved SendKey to the current user. No UI prompts."""

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("ptr", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(value)
    src, dst = Blob(len(value), ctypes.addressof(buffer)), Blob()
    lib = ctypes.windll.crypt32
    op = lib.CryptProtectData if protect else lib.CryptUnprotectData
    if not op(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise ValueError("无法访问此 Windows 账户的密钥，请重新填写 SendKey。")
    try:
        return ctypes.string_at(dst.ptr, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.ptr))


def _seal(key):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("请填写以 SCT 开头的 Server酱 Turbo SendKey。")
    data = key.encode("ascii")
    return b"W" + _dpapi(data, True) if os.name == "nt" else b"P" + data


def _unseal(secret):
    if secret.startswith(b"W") and os.name == "nt":
        data = _dpapi(secret[1:], False)
    elif secret.startswith(b"P"):
        data = secret[1:]
    else:
        raise ValueError("当前电脑无法读取密钥，请重新填写。")
    key = data.decode("ascii")
    if not KEY.fullmatch(key):
        raise ValueError("请重新填写 SendKey。")
    return key


def _validate(prefs):
    for key, default in DEFAULTS.items():
        if type(default) is bool and type(prefs[key]) is not bool:
            raise ValueError("请检查提醒开关。")
    for key, choices in (("symbols", ASSETS), ("phases", PHASES)):
        items = prefs[key]
        if not isinstance(items, list) or any(type(v) is not str or v not in choices for v in items):
            raise ValueError("请检查标的或信号类型。")
        prefs[key] = list(dict.fromkeys(items))
    score = prefs["minScore"]
    if type(score) not in (int, float) or not 80 <= score <= 100:
        raise ValueError("最低提醒分数须为 80 至 100 分。")
    start, end = prefs["quietStart"], prefs["quietEnd"]
    if (start, end) != ("", "") and (
        start == end
        or not all(
            isinstance(s, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", s)
            for s in (start, end)
        )
    ):
        raise ValueError("请同时设置不同的免打扰起止时间，或同时清空。")
    url = prefs["dashboard"]
    if url != "" and (
        not isinstance(url, str)
        or len(url) > 300
        or not URL.fullmatch(url)
        or re.search(
            r"\.(?:localhost|local|internal|lan)(?=[:/#]|$)|(?:sct|sk-)[a-z0-9_-]{12}", url, re.I
        )
    ):
        raise ValueError("看板请使用无凭据和查询参数的公网 HTTPS 域名地址，或留空。")
    if url:
        try:
            urlsplit(url).port
        except ValueError:
            raise ValueError("看板地址端口无效。") from None


def _quiet_until(prefs, now):
    start, end = prefs["quietStart"], prefs["quietEnd"]
    if not start:
        return 0
    at = datetime.fromtimestamp(now, CHINA)
    clock = at.strftime("%H:%M")
    quiet = start <= clock < end if start < end else clock >= start or clock < end
    if not quiet:
        return 0
    h, m = map(int, end.split(":"))
    until = at.replace(hour=h, minute=m, second=0)
    return int(until.timestamp()) + (DAY if until <= at else 0)


@dataclass(frozen=True)
class Result:
    state: str
    reason: str
    http: int | None = None
    code: int | None = None
    pushid: str | None = None


def _result(http, raw):
    # An error response may echo the entire request URL, credentials or HTML.
    # Keep only numeric receipt fields and a locally generated explanation.
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        data = {}
    code = data.get("code")
    if type(code) is not int or not -(2**31) <= code < 2**31:
        code = None
    if http == 429 or code == 429:
        return Result("limited", "服务商限流，暂停请求 24 小时。", http, code)
    if http >= 500 or http == 408:
        return Result("retry", "服务商暂时不可用。", http, code)
    if 200 <= http < 300 and code == 0:
        info = data.get("data")
        receipt = str(info.get("pushid")) if isinstance(info, dict) else ""
        pushid = receipt if re.fullmatch("[0-9]{1,30}", receipt) else None
        return Result("sent", "Server酱已受理，请在微信核对送达情况。", http, code, pushid)
    msg = str(data.get("message", "")).lower()
    if re.search("频率|频繁|每分钟|rate limit|too many", msg):
        return Result("slow", "请求频繁，稍后重试。", http, code)
    if re.search("额度|配额|上限|用完|耗尽|quota|daily limit|每日|每天", msg):
        return Result("quota", "发送额度受限，24 小时后重试。", http, code)
    if http in (401, 403) or re.search(
        r"sendkey|send key|密钥|鉴权|(?:invalid|unknown|bad) key|认证失败|错误的?key|key.{0,3}(?:无效|错误)",
        msg,
    ):
        return Result("auth", "密钥或授权无效，请核对 SendKey 和通道。", http, code)
    if 200 <= http < 300 and code is None:
        return Result("uncertain", UNCERTAIN, http)
    return Result("failed", "服务商拒绝请求，请核对通道配置和服务商日志。", http, code)


class ServerChan:
    """Direct HTTPS, no proxies or redirect following. Never log a request target."""

    def send(self, key, title, body):
        if not KEY.fullmatch(key):
            return Result("auth", "SendKey 格式无效。")
        conn = http.client.HTTPSConnection("sctapi.ftqq.com", timeout=8)
        conn.set_debuglevel(0)
        try:
            try:
                conn.connect()
            except (OSError, http.client.HTTPException):
                return Result("retry", DISCONNECTED)
            payload = urlencode(dict(title=title, desp=body, noip=1))
            conn.request(
                "POST", f"/{key}.send", payload, {"Content-Type": "application/x-www-form-urlencoded"}
            )
            response = conn.getresponse()
            try:
                raw = response.read(65536)
            except (OSError, http.client.HTTPException):
                # The HTTP status may be known even if the body never arrives.
                raw = b""
            return _result(response.status, raw)
        except (OSError, http.client.HTTPException):
            return Result("uncertain", UNCERTAIN)
        finally:
            conn.close()


def _stamp(ts):
    return datetime.fromtimestamp(ts, CHINA).strftime("%Y-%m-%d %H:%M")


def _message(event, action, snapshot):
    """Compose solely from known labels and measured numbers. No external prose."""
    symbol, phase, side = event["symbol"], event["phase"], event["direction"]
    name, unit, _ = ASSETS[symbol]
    trend = event["kind"] == "trend"
    signal = snapshot.get("signal") or {}
    point = snapshot.get("major") or {}
    price = event["price"]
    score = event.get("currentScore")
    source = SOURCES[event["source"]]
    label = {"long": "偏多", "short": "偏空"}
    side_text = label[side]
    if trend:
        side_text = "上行" if side == "long" else "下行"
        headline = side_text + "启动"
    else:
        headline = "强看多信号" if side == "long" else "强看空信号"
    if action == "invalid":
        headline = "原" + side_text + "已失效"
    elif action == "reversal":
        headline = "反转为" + side_text
    elif action == "upgrade":
        headline = "升级为" + headline
    title = f"【韭菜模拟器】{symbol} {phase} · {headline}"
    lines = [
        f"标的：{symbol}/{unit} · {name}",
        f"信号类型：{phase} · {headline}",
        f"首次方向：{side_text} · 判断来源：{source}",
        f"触发价格：{price:,.10f}".rstrip("0").rstrip(".") + f" {unit}",
        f"触发时间：{_stamp(event['ts'])}（北京时间）",
    ]
    if action == "invalid" or event["updated"] - event["ts"] > 60:
        lines.append(f"本次变化：{_stamp(event['updated'])}")
    if not trend:
        lines.append(f"首次共振评分：{event['score']:g}/100")
        if score is not None and score != event["score"]:
            lines.append(f"本次评分：{score:g}/100")
    if action == "invalid":
        lines.append("原信号已失效，请勿将首次方向视作当前判断。")
    elif trend:
        if point.get("rank") is not None:
            lines.append(f"核心依据：收盘位于近 40 根区间的 {point['rank']:.1f}%，价格趋势已确认。")
    else:
        counts, crowd = signal.get("counts") or {}, signal.get("crowd") or {}
        if all(type(counts.get(k)) is int for k in ("buy", "sell", "hold")):
            total = sum(counts[k] for k in ("buy", "sell", "hold"))
            lines.append(
                f"有效模拟票：{total} 人 · 买入 {counts['buy']} 人 · 卖出 {counts['sell']} 人 · "
                f"未动 {counts['hold']} 人"
            )
        if crowd.get("sample") and "low" in crowd and "small" in crowd:
            lines.append(f"低信心观望 {crowd['low']:d} 人 · 小额增持多仓 {crowd['small']:d} 人")
        match = next((v for v in signal.get("phases", []) if v["name"] == phase), {})
        if "people" in match and "styles" in match:
            lines.append(
                f"核心依据：{match['people']:d} 人符合「{phase}」，覆盖 {match['styles']:d} 类风格。"
            )
        if phase in PHASES[:2] and "riskOn" in match:
            lines.append(f"其中 {match['riskOn']:d} 人实际增加多仓。")
        if phase == "无人问津" and crowd.get("grade", {}).get("removed"):
            lines.append(f"含 {crowd['grade']['removed']:d} 位仍在自选移除期的角色。")
    price_side = {"up": "long", "down": "short"}.get(point.get("direction"))
    inverse = signal.get("direction")
    if price_side:
        lines.append("40 日趋势：" + ("上行" if price_side == "long" else "下行"))
    elif point:
        lines.append("40 日趋势：未定向")
    if signal:
        lines.append("逆向共振：" + label.get(inverse, "观望"))
    if price_side and inverse in label and price_side != inverse:
        lines.append("趋势与共振存在分歧，尚未确认反转。")
    return title, "\n\n".join(lines)


def _allowed(prefs, meta):
    if meta["action"] == "test":
        return True
    if not prefs["enabled"] or meta["symbol"] not in prefs["symbols"]:
        return False
    if meta["action"] == "invalid" and not prefs["invalidation"]:
        return False
    if meta["action"] == "reversal" and not prefs["reversal"]:
        return False
    if meta["kind"] == "trend":
        return prefs["trend"] and meta["source"] == "trend"
    return (
        meta["phase"] in prefs["phases"]
        and (meta["source"] == "deepseek" or meta["source"] == "rules" and prefs["rules"])
        and meta["score"] is not None
        and meta["score"] >= prefs["minScore"]
    )


class Job(NamedTuple):
    id: int
    ts: int
    title: str
    body: str
    attempts: int
    status: str
    dedup: str | None
    meta: str

    @property
    def warning(self):
        return {
            "invalid": "已结束",
            "reversed": "已反转",
            "paused": "监控暂停",
            "weakened": "已减弱",
        }.get(self.status, "")

    def summary(self):
        meta = json.loads(self.meta)
        label = self.title.removeprefix("【韭菜模拟器】")
        line = f"{_stamp(self.ts)} · {label} · {SOURCES[meta['source']]}"
        if meta["score"] is not None and meta["action"] != "invalid":
            line += f" · {meta['score']:g} 分"
        return line + (f"（{self.warning}）" if self.warning else "")


class Notifier:
    """The runtime owns the single worker and the directory writer lock."""

    def __init__(self, store, provider=None):
        self.store = store
        self.provider = provider or ServerChan()
        self._market_stalled = (store.get("market:lastSync", 0) or 0) < time.time() - 120
        with store.lock, store.db as db:
            db.execute("""CREATE TABLE IF NOT EXISTS notification_config(
                id INTEGER PRIMARY KEY CHECK(id=1), prefs TEXT NOT NULL, secret BLOB, mask TEXT,
                since INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0,
                invalid INTEGER NOT NULL DEFAULT 0)""")
            db.execute(
                "INSERT OR IGNORE INTO notification_config(id,prefs) VALUES(1,?)",
                (json.dumps(DEFAULTS),),
            )
            db.execute("""CREATE TABLE IF NOT EXISTS notification_queue(
                id INTEGER PRIMARY KEY, dedup TEXT UNIQUE, ts INTEGER NOT NULL, meta TEXT NOT NULL,
                title TEXT NOT NULL, body TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, next_at INTEGER, event_status TEXT DEFAULT 'active',
                reason TEXT NOT NULL DEFAULT '')""")
            db.execute("CREATE INDEX IF NOT EXISTS notify_due ON notification_queue(state,next_at)")
            db.execute("""CREATE TABLE IF NOT EXISTS notification_log(
                id INTEGER PRIMARY KEY, job INTEGER, ts INTEGER, state TEXT, reason TEXT,
                http INTEGER, code INTEGER, pushid TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS notify_log_by_job ON notification_log(job,id)")
            self._recover(db)

    @staticmethod
    def _recover(db):
        # Only one request can be in flight. Its remote outcome cannot be inferred locally.
        db.execute(
            """INSERT INTO notification_log(job,ts,state,reason)
                      SELECT id,?,'uncertain',? FROM notification_queue WHERE state='sending'""",
            (int(time.time()), UNCERTAIN),
        )
        db.execute(
            "UPDATE notification_queue SET state='uncertain',reason=? WHERE state='sending'",
            (UNCERTAIN,),
        )

    def _config(self):
        row = self.store.db.execute(
            "SELECT prefs,secret,mask,since,blocked,invalid FROM notification_config WHERE id=1"
        ).fetchone()
        return (json.loads(row[0]), *row[1:])

    def settings(self):
        with self.store.lock:
            prefs, secret, mask, _, blocked, invalid = self._config()
            rows = self.store.db.execute("""SELECT q.id,q.ts,q.title,q.state,q.attempts,q.next_at,
                    q.reason,l.http,l.code,l.pushid,q.dedup IS NOT NULL
                FROM notification_queue q LEFT JOIN notification_log l
                ON l.id=(SELECT MAX(id) FROM notification_log WHERE job=q.id)
                ORDER BY q.id DESC LIMIT 50""").fetchall()
        keys = "id ts title state attempts nextAt reason http code pushid automatic".split()
        records = [dict(zip(keys, row)) for row in rows]
        quiet = _quiet_until(prefs, int(time.time()))
        for item in records:
            automatic = item.pop("automatic")
            if item["nextAt"] is not None and blocked > item["nextAt"]:
                item.update(nextAt=blocked, reason=item["reason"] or "等待服务商冷却。")
            if automatic and item["nextAt"] is not None and quiet > item["nextAt"]:
                item.update(nextAt=quiet, reason="免打扰时段。" + item["reason"])
        return dict(
            prefs, hasKey=bool(secret), maskedKey=mask or "", records=records, keyInvalid=bool(invalid)
        )

    def configure(self, data):
        if (
            not isinstance(data, dict)
            or set(data) - DEFAULTS.keys() - {"sendKey", "removeKey"}
            or type(data.get("removeKey", False)) is not bool
            or not isinstance(data.get("sendKey", ""), str)
        ):
            raise ValueError("提醒设置格式无效。")
        now = int(time.time())
        key = data.get("sendKey", "").strip()
        remove = data.get("removeKey")
        with self.store.lock, self.store.db as db:
            prefs, secret, mask, since, _, invalid = self._config()
            enabled = prefs["enabled"]
            prefs.update({k: data[k] for k in DEFAULTS if k in data})
            _validate(prefs)
            if remove:
                secret, mask, invalid = None, None, 0
                prefs["enabled"] = False
            elif key:
                secret, mask, invalid = _seal(key), "SCT••••" + key[-4:], 0
            if prefs["enabled"] and not secret:
                raise ValueError("请先填写 SendKey。")
            if prefs["enabled"] and not enabled:
                since = now
            db.execute(
                """UPDATE notification_config SET prefs=?,secret=?,mask=?,since=?,invalid=?
                          WHERE id=1""",
                (json.dumps(prefs), secret, mask, since, invalid),
            )
            # Check outstanding jobs again before allowing them to leave the machine.
            for job, raw in db.execute(
                f"SELECT id,meta FROM notification_queue WHERE state IN {WAITING}"
            ).fetchall():
                meta = json.loads(raw)
                if (
                    not secret
                    or not _allowed(prefs, meta)
                    or enabled
                    and not prefs["enabled"]
                    or key
                    and meta["action"] == "test"
                ):
                    db.execute(
                        """UPDATE notification_queue SET state='cancelled',next_at=NULL,
                                  reason='提醒设置已更改，已取消。' WHERE id=?""",
                        (job,),
                    )

    def status(self, event_id, status):
        """Label a queued alert inside its originating transaction, including later manual retries."""
        self.store.db.execute(
            """UPDATE notification_queue SET event_status=? WHERE dedup=?
               AND state NOT IN ('sent','cancelled') AND event_status NOT IN ('invalid','reversed')""",
            (status, f"event:{event_id}"),
        )

    def expire(self, event_id):
        self.status(event_id, "invalid")

    def enqueue(self, event, action, snapshot):
        """Called inside the event transaction. No nested transaction or independent commit."""
        db = self.store.db
        invalidation = action == "invalid"
        token = f"event:{event['id']}"
        if invalidation:
            self.expire(event["id"])
            token += ":end"
        if db.execute("SELECT 1 FROM notification_queue WHERE dedup=?", (token,)).fetchone():
            return
        prefs, secret, _, since, _, invalid = self._config()
        ts = event["updated"] if invalidation else event["ts"]
        if not secret or not prefs["enabled"] or ts < since:
            return
        score = event.get("peak") if invalidation else event.get("currentScore", event.get("score"))
        meta = {k: event[k] for k in ("symbol", "phase", "source", "kind")}
        meta.update(action=action, score=score)
        if not _allowed(prefs, meta):
            return
        if not invalidation and event["kind"] == "resonance":
            signal = snapshot.get("signal") or {}
            if (
                signal.get("direction") != event["direction"]
                or event["direction"] not in ("long", "short")
                or signal.get("level") != "强"
                or signal.get("score", 0) < prefs["minScore"]
            ):
                return
        title, body = _message(event, action, snapshot)
        db.execute(
            """INSERT INTO notification_queue(dedup,ts,meta,title,body,state,next_at,reason)
                      VALUES (?,?,?,?,?,?,?,?)""",
            (
                token,
                ts,
                json.dumps(meta),
                title,
                body,
                "failed" if invalid else "pending",
                None if invalid else event["updated"],
                "请更换无效密钥后手动重试。" if invalid else "",
            ),
        )

    def test(self):
        now = int(time.time())
        with self.store.lock, self.store.db as db:
            _, secret, _, _, blocked, invalid = self._config()
            if not secret or invalid:
                raise ValueError("请先保存有效的 SendKey。")
            if blocked > now:
                raise ValueError("服务商冷却中，请稍后再试。")
            if db.execute(
                """SELECT 1 FROM notification_queue WHERE dedup IS NULL
                             AND (ts>? OR state IN ('pending','retry','sending'))""",
                (now - 60,),
            ).fetchone():
                raise ValueError("已有测试任务或距离上次测试不足一分钟。")
            db.execute(
                """INSERT INTO notification_queue(ts,meta,title,body,next_at)
                          VALUES (?,?,?,?,?)""",
                (
                    now,
                    json.dumps(dict(action="test")),
                    "【韭菜模拟器】微信提醒测试",
                    "这是一条配置测试消息，不含信号或账户数据。",
                    now,
                ),
            )

    def retry(self, job):
        if type(job) is not int or not 0 < job < 2**63:
            raise ValueError("无效的推送记录。")
        with self.store.lock, self.store.db as db:
            prefs, secret, _, _, _, invalid = self._config()
            row = db.execute(
                """SELECT meta FROM notification_queue
                                WHERE id=? AND state IN ('failed','uncertain')""",
                (job,),
            ).fetchone()
            if not row:
                raise ValueError("该记录不可重试。")
            if invalid or not secret or not _allowed(prefs, json.loads(row[0])):
                raise ValueError("请先检查当前密钥和提醒范围。")
            db.execute(
                """UPDATE notification_queue SET state='pending',attempts=0,next_at=?,
                          reason='等待手动重试。' WHERE id=?""",
                (int(time.time()), job),
            )

    def _claim(self, now):
        with self.store.lock, self.store.db as db:
            prefs, secret, _, _, blocked, invalid = self._config()
            if not secret or invalid or blocked > now:
                return
            # A recovered quote feed is a useful wake-up hint after an outage.
            # Never require prices to be online, or shorten a provider-imposed delay.
            stalled = (self.store.get("market:lastSync", 0) or 0) < now - 120
            if self._market_stalled and not stalled:
                db.execute(
                    """UPDATE notification_queue SET next_at=? WHERE state='retry'
                              AND reason=? AND next_at>?""",
                    (now, DISCONNECTED, now),
                )
            self._market_stalled = stalled
            quiet = _quiet_until(prefs, now)
            rows = db.execute(
                f"""SELECT id,ts,title,body,attempts,event_status,dedup,meta
                                  FROM notification_queue WHERE state IN {WAITING} AND next_at<=?
                                  AND (?=0 OR dedup IS NULL)
                                  ORDER BY ts,id LIMIT 10""",
                (now, quiet),
            ).fetchall()
            jobs = [Job(*row) for row in rows]
            if not jobs:
                return
            # Test messages are never bundled with research alerts.
            late = [j for j in jobs if now - j.ts >= 900 and j.dedup]
            jobs = late if jobs[0] in late else jobs[:1]
            db.executemany(
                """UPDATE notification_queue SET state='sending',reason='',next_at=NULL,
                              attempts=attempts+1 WHERE id=?""",
                [(job.id,) for job in jobs],
            )
            return jobs, secret, prefs["dashboard"]

    @staticmethod
    def _format(jobs, now, dashboard):
        first = jobs[0]
        title, body = first.title, first.body
        delayed = now - first.ts >= 900
        if len(jobs) > 1:
            title = f"【韭菜模拟器】延迟通知 · {len(jobs)} 条历史变动"
            body = "\n\n".join(j.summary() for j in jobs)
        elif delayed or first.warning:
            prefix = "【延迟通知】" if delayed else ""
            if first.warning:
                prefix += f"【{first.warning}】"
            title = prefix + title.removeprefix("【韭菜模拟器】")
        if delayed or first.warning:
            body = "以下为历史记录，不代表当前状态。\n\n" + body
        if first.dedup:
            if dashboard:
                body += f"\n\n[打开看板]({dashboard})"
            body += "\n\n仅供模拟研究，不构成投资建议。"
        return title[:32], body

    def _finish(self, jobs, secret, result, now):
        wait = {"limited": DAY, "quota": DAY, "slow": 60}.get(result.state, 2)
        with self.store.lock, self.store.db as db:
            prefs, current, _, _, _, _ = self._config()
            db.execute("UPDATE notification_config SET blocked=? WHERE id=1", (now + wait,))
            if result.state == "auth" and secret == current:
                db.execute("UPDATE notification_config SET invalid=1 WHERE id=1")
                db.execute(
                    f"""UPDATE notification_queue SET state='failed',next_at=NULL,reason=?
                               WHERE state IN {WAITING}""",
                    ("请更换无效密钥后手动重试。",),
                )
            limit = MAX_CONNECT_ATTEMPTS if result.reason == DISCONNECTED else MAX_ATTEMPTS
            for row in jobs:
                job, attempts = row.id, row.attempts
                state, reason, due = result.state, result.reason, None
                if state in ("limited", "quota", "slow", "retry"):
                    meta = json.loads(row.meta)
                    if secret != current or not _allowed(prefs, meta):
                        state, reason = "cancelled", "配置已变更，停止重试。"
                    elif attempts + 1 >= limit:
                        state, reason = "failed", reason + "已达自动重试上限。"
                    else:
                        state, due = "retry", now + max(wait, min(3600, 30 * 2**attempts))
                elif state == "auth":
                    state = "failed"
                db.execute(
                    """INSERT INTO notification_log(job,ts,state,reason,http,code,pushid)
                              VALUES (?,?,?,?,?,?,?)""",
                    (job, now, state, reason, result.http, result.code, result.pushid),
                )
                db.execute(
                    "UPDATE notification_queue SET state=?,next_at=?,reason=? WHERE id=?",
                    (state, due, reason, job),
                )

    def process(self):
        """Single worker only. Persist the claim before releasing the lock to contact the provider."""
        now = int(time.time())
        claim = self._claim(now)
        if not claim:
            return False
        jobs, secret, dashboard = claim
        try:
            key = _unseal(secret)
        except ValueError:
            result = Result("auth", "无法读取密钥，请重新填写 SendKey。")
        else:
            try:
                result = self.provider.send(key, *self._format(jobs, now, dashboard))
            except Exception:
                # A transport adapter may include credentials in exception arguments.
                result = Result("uncertain", UNCERTAIN)
        self._finish(jobs, secret, result, int(time.time()))
        return True

    def run(self, stop):
        recover = False
        while not stop.is_set():
            try:
                if recover:
                    with self.store.lock, self.store.db as db:
                        self._recover(db)
                    recover = False
                self.process()
            except sqlite3.Error:
                recover = True
                stop.wait(10)
            stop.wait(1)
