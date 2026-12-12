"""韭菜模拟器 · local launcher. No order routing or brokerage credentials."""

from __future__ import annotations

import argparse
import getpass
import gzip
import http.server
import mimetypes
import os
import re
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from leek import harness
from leek.agents import pack
from leek.model import ASSETS, ROOT, skill
from leek.runtime import Runtime


def handler(app):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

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
            self.send_header("Cache-Control", "private, no-cache")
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
    p.add_argument("--offline", action="store_true", help="回放只用本地快照与已有模型回答")
    p.add_argument("--private-windows", action="store_true", help="显示另行生成的本地评论阶段回放")
    args = p.parse_args()
    if args.private_windows and not (args.data / "private-windows/report.json").is_file():
        p.error("请先运行 python3 -m leek.windows --with-comments --rules 生成本地报告")
    if args.offline and not args.replay:
        p.error("--offline 仅用于 --replay")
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
        from leek.replay import run

        try:
            run(args.data, models=not args.rules, offline=args.offline)
        except (ValueError, OSError, RuntimeError) as exc:
            print("回放中断，已完成的请求仍在本地。", exc, file=sys.stderr)
            raise SystemExit(1) from None
        return
    try:
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", args.port), http.server.BaseHTTPRequestHandler
        )
    except OSError:
        p.error("启动失败，端口可能已占用，请用 --port 指定其他端口")
    app = Runtime(
        args.data, 0 if args.rules else args.budget, args.behavior, args.focus, args.private_windows
    )
    server.RequestHandlerClass = handler(app)
    addr = f"http://127.0.0.1:{server.server_port}/"
    print(
        "韭菜模拟器",
        addr,
        f"\nDeepSeek Flash · 每日 {app.limit} 次任务上限" if app.limit else "\n规则模式 · 不调用模型",
        "\n仅限模拟研究。按 Ctrl+C 停止。",
        flush=True,
    )
    app.start()
    if not args.no_open:
        threading.Timer(0.6, lambda: webbrowser.open(addr)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
