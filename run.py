"""韭菜模拟器 · local launcher. No order routing or brokerage credentials."""

from __future__ import annotations

import argparse
import errno
import getpass
import gzip
import http.server
import json
import mimetypes
import os
import re
import secrets
import signal
import sqlite3
import sys
import threading
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from leek import harness
from leek.agents import pack
from leek.model import ASSETS, ROOT, skill
from leek.runtime import Runtime


class DirectoryBusy(RuntimeError):
    """Another server owns this local database."""


@contextmanager
def directory_lock(folder):
    """Keep one kernel lock through startup, operation and final database shutdown."""
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(folder / ".runtime.lock", flags, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                # The lock region can extend past EOF. No owner info or PID is stored.
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EDEADLK):
                raise DirectoryBusy from None
            raise
        yield
    finally:
        # Closing also unlocks on abrupt process death. Removing the file would
        # race a new opener and could allow two writers on different inodes.
        os.close(fd)


def handler(app):
    csrf = secrets.token_hex(32)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _json(self, data, status=200):
            body = pack(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                pass

        def _local(self):
            host = self.headers.get("Host")
            port = self.server.server_port
            return (
                self.client_address[0] == "127.0.0.1"
                and len(self.headers.get_all("Host", [])) == 1
                and host in (f"127.0.0.1:{port}", f"localhost:{port}")
                and self.headers.get("Sec-Fetch-Site", "same-origin") in ("none", "same-origin")
                and self.headers.get("Origin", "http://" + host) == "http://" + host
            )

        def do_POST(self):
            token = self.headers.get("X-CSRF-Token", "")
            if (
                not self._local()
                or app.offline
                or not self.headers.get("Origin")
                or not token.isascii()
                or not secrets.compare_digest(token, csrf)
            ):
                return self._json({"error": "仅限本机在线模式，请刷新页面后重试。"}, 403)
            length = self.headers.get("Content-Length", "")
            if (
                self.headers.get_content_type() != "application/json"
                or not re.fullmatch(r"[0-9]{1,5}", length)
                or int(length) > 32768
                or self.headers.get("Transfer-Encoding")
            ):
                return self._json({"error": "请求格式不正确。"}, 400)
            try:
                self.connection.settimeout(5)
                data = json.loads(self.rfile.read(int(length)).decode())
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, RecursionError, OSError):
                return self._json({"error": "请求内容无效。"}, 400)
            try:
                if self.path == "/api/alerts":
                    app.alerts.mark(data.get("action"), data.get("ids"))
                elif self.path == "/api/notify":
                    app.notifier.configure(data)
                elif self.path == "/api/notify/test" and not data:
                    app.notifier.test()
                elif self.path == "/api/notify/retry":
                    app.notifier.retry(data.get("id"))
                else:
                    return self._json({"error": "无效操作。"}, 404)
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            except (TypeError, OverflowError):
                return self._json({"error": "参数无效。"}, 400)
            except (sqlite3.Error, OSError):
                return self._json({"error": "本机保存失败，请检查磁盘或稍后重试。"}, 503)
            self._json({"ok": True})

        def do_GET(self):
            port = self.server.server_port
            if self.headers.get("Host") not in {
                f"localhost:{port}",
                f"127.0.0.1:{port}",
                "localhost",
                "127.0.0.1",
            }:
                return self.send_error(403)
            path = urlsplit(self.path).path
            encoding = None
            if path.startswith(("/api/alerts", "/api/notify")):
                if not self._local():
                    return self._json({"error": "仅允许本机访问。"}, 403)
                try:
                    if path == "/api/notify":
                        return self._json(app.notifier.settings())
                    if path == "/api/alerts":
                        data = app.alerts.query(app.snapshot["assets"])
                        return self._json(dict(data, csrf=csrf, offline=app.offline))
                    match = re.fullmatch(r"/api/alerts/([1-9][0-9]{0,18})", path)
                    if match and int(match[1]) < 2**63:
                        detail = app.alerts.query(app.snapshot["assets"], int(match[1]))
                        if detail:
                            return self._json(detail)
                    return self._json({"error": "未找到记录。"}, 404)
                except sqlite3.Error:
                    return self._json({"error": "暂时无法读取记录。"}, 503)
            if path == "/api/state":
                # Snapshot replacement is atomic. Reuse the compressed bytes across tabs.
                snapshot = app.snapshot
                etag = f'"{snapshot["updated"]}-{id(snapshot)}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.end_headers()
                    return
                state = getattr(self.server, "last", None)
                if not state or state[0] != etag:
                    body = pack(snapshot).encode()
                    state = (etag, body, gzip.compress(body, compresslevel=3))
                    self.server.last = state
                encoding = "gzip" if "gzip" in self.headers.get("Accept-Encoding", "") else None
                body = state[2 if encoding else 1]
                mime = "application/json"
            elif re.fullmatch(r"/api/history/p(?:0[1-9]|1[0-9]|2[0-4])", path):
                pid = path.rsplit("/", 1)[1]
                query = re.fullmatch(re.escape(path) + r"(?:\?before=([1-9][0-9]{0,18}))?", self.path)
                if not query or (query[1] and int(query[1]) >= 2**63):
                    return self.send_error(400, "Invalid history cursor")
                before = int(query[1]) if query[1] else None
                try:
                    rows = app.ledger.recent(pid, limit=51, before=before)
                except sqlite3.Error:
                    return self.send_error(503, "History temporarily unavailable")
                cursor = rows[49]["id"] if len(rows) > 50 else None
                body = pack({"rows": rows[:50], "next": cursor}).encode()
                mime = "application/json"
            elif re.fullmatch(r"/api/skill/p[0-9]{2}", path):
                try:
                    body = skill(path.split("/")[-1]).encode()
                except FileNotFoundError:
                    return self.send_error(404)
                mime = "text/plain"
            else:
                name = "index.html" if path == "/" else path[1:]
                if not re.fullmatch(r"[A-Za-z0-9_.-]+\.(?:css|js|svg|html|woff2|png)", name):
                    return self.send_error(404)
                file = ROOT / "web" / name
                if not file.is_file() or file.is_symlink():
                    return self.send_error(404)
                body = file.read_bytes()
                mime = "text/javascript" if name.endswith(".js") else mimetypes.guess_type(name)[0]
            self.send_response(200)
            self.send_header("Content-Type", (mime or "application/octet-stream") + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            cache = "private, no-store" if path.startswith("/api/history/") else "private, no-cache"
            self.send_header("Cache-Control", cache)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:",
            )
            if path == "/api/state":
                self.send_header("ETag", etag)
                self.send_header("Vary", "Accept-Encoding")
            if encoding:
                self.send_header("Content-Encoding", encoding)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                pass

    return Handler


def serve(args, server):
    stopping = False

    def stop_requested(*_):
        nonlocal stopping
        stopping = True

    previous = {sig: signal.signal(sig, stop_requested) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        app = Runtime(
            args.data,
            0 if args.rules or args.offline else args.budget,
            args.behavior,
            args.focus,
            args.private_windows,
            offline=args.offline,
        )
        opener = None
        try:
            if stopping:
                return
            server.RequestHandlerClass = handler(app)
            server.timeout = 0.25
            addr = f"http://127.0.0.1:{server.server_port}/"
            if args.offline:
                mode = "离线查看 · 仅使用本地缓存，暂停模拟和联网。去掉 --offline 重启即可同步。"
            else:
                mode = (
                    f"DeepSeek Flash · 每日 {app.limit} 次任务上限"
                    if app.limit
                    else "规则模式 · 不调用模型"
                )
                app.start()
            print("韭菜模拟器", addr, "\n" + mode, "\n仅限模拟研究。按 Ctrl+C 停止。", flush=True)
            if not args.no_open:
                opener = threading.Timer(0.6, lambda: webbrowser.open(addr))
                opener.daemon = True
                opener.start()
            while not stopping:
                server.handle_request()
        finally:
            if opener:
                opener.cancel()
            server.server_close()
            if app.close(timeout=3) is False:
                # Python waits for ThreadPoolExecutor workers even in daemon
                # threads. Never release the writer lock to a second process
                # while an unresponsive network worker is still running.
                print(
                    "等待后台任务超时，停止进程。重启将从最后一次提交恢复。", file=sys.stderr, flush=True
                )
                os._exit(0)
    finally:
        for sig, target in previous.items():
            signal.signal(sig, target)


def run_replay(args):
    from leek.replay import run

    stop = threading.Event()
    finished = threading.Event()
    interrupted = None

    def stop_requested(sig, _frame):
        nonlocal interrupted
        if interrupted is None:
            interrupted = sig
            stop.set()

    def watchdog():
        # Model processes can be cancelled, but a pending network read can keep
        # ThreadPoolExecutor.shutdown() waiting indefinitely.
        stop.wait()
        if interrupted is not None and not finished.wait(3):
            os._exit(128 + interrupted)

    watcher = threading.Thread(target=watchdog, name="replay-stop", daemon=True)
    previous = {sig: signal.signal(sig, stop_requested) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        watcher.start()
        run(args.data, models=not args.rules, offline=args.offline, stop=stop)
    except (ValueError, OSError, RuntimeError) as exc:
        if interrupted is None:
            print("回放中断，已完成的请求仍在本地。", exc, file=sys.stderr)
            raise SystemExit(1) from None
    finally:
        finished.set()
        for sig, target in previous.items():
            signal.signal(sig, target)
        stop.set()
        if watcher.ident is not None:
            watcher.join()
    if interrupted is not None:
        print("回放已停止，已完成的请求仍在本地。", file=sys.stderr)
        raise SystemExit(128 + interrupted)


def main():
    p = argparse.ArgumentParser(description="韭菜模拟器 · 本地虚拟交易实验室")
    p.add_argument("--port", type=int, default=8765, help="默认本机 8765")
    p.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    p.add_argument("--rules", action="store_true", help="禁用所有模型调用，仍同步公开行情和资料")
    p.add_argument("--budget", type=int, default=48, help="每天最多启动几次 Harness 任务（按 UTC 日）")
    p.add_argument("--data", type=Path, default=ROOT / "data", help="本地数据库与回放目录")
    p.add_argument("--replay", action="store_true", help="独立运行三例截断回测并退出")
    p.add_argument(
        "--behavior",
        choices=("classic", "intent", "order", "attention"),
        default="attention",
        help="实时人物提示，默认分开记录关注度、信心与模拟委托",
    )
    p.add_argument("--focus", choices=tuple(ASSETS), help="关注该品种的人物，每天首次看盘优先观察它")
    p.add_argument(
        "--offline",
        action="store_true",
        help="只查看本地缓存并暂停联网和模拟，配合 --replay 时只用已有快照与模型回答",
    )
    p.add_argument("--private-windows", action="store_true", help="显示另行生成的本地评论阶段回放")
    args = p.parse_args()
    if args.private_windows and not (args.data / "private-windows/report.json").is_file():
        p.error("请先运行 python3 -m leek.windows --with-comments --rules 生成本地报告")
    if not 0 <= args.port <= 65535:
        p.error("无效的本地端口")
    if not 0 <= args.budget <= 1000:
        p.error("任务预算范围 0 至 1000")
    if (
        not args.rules
        and not args.offline
        and (args.replay or args.budget)
        and not harness.configured()
        and sys.stdin.isatty()
    ):
        value = getpass.getpass("DeepSeek API Key（仅本进程使用，留空进入规则模式） ")
        if value.strip():
            os.environ["DEEPSEEK_API_KEY"] = value.strip()
        else:
            args.rules = True
    if args.replay:
        return run_replay(args)
    try:
        with directory_lock(args.data):
            try:
                server = http.server.ThreadingHTTPServer(
                    ("127.0.0.1", args.port), http.server.BaseHTTPRequestHandler
                )
            except OSError:
                p.error("启动失败，端口可能已占用，请用 --port 指定其他端口")
            with server:
                serve(args, server)
    except DirectoryBusy:
        p.error("此数据目录已有运行中的实例。请先关闭旧实例，或用 --data 选择独立目录。")
    except sqlite3.DatabaseError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            p.error("本地数据库被占用。请关闭其他写入程序后重试。")
        p.error("本地数据库无法读取，可能损坏。请保留整个数据目录并从备份恢复，不要删除日志文件。")
    except OSError:
        p.error("无法访问本地数据，请检查目录的读写权限及剩余磁盘空间。")
    except (ValueError, KeyError, TypeError):
        p.error("本地记录格式异常。请备份整个数据目录，检查数据库和回放报告的版本。")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
