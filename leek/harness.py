"""Short-lived, read-only dsh profiles. The credential store is never parsed here."""

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DSH_VERSION = "0.2.2-rc.5"
PATCH = Path(__file__).with_name("safe.patch.yml")
CREDENTIAL = Path(os.getenv("DSH_HOME") or Path.home() / ".dsh") / ".credentials.yaml"


def cli():
    entry = ROOT / ".runtime/node_modules/@deepseek-ai/dsh/lib/bin.js"
    if entry.is_file() and shutil.which("node"):
        return [shutil.which("node"), str(entry)]
    binary = shutil.which("dsh")
    return [binary] if binary else []


def configured():
    return bool(os.getenv("DEEPSEEK_API_KEY") or CREDENTIAL.is_file())


def available():
    return bool(cli() and configured())


class Cancelled(RuntimeError):
    """The service was stopped before a model response could be accepted."""


class ExplicitRefusal(RuntimeError):
    """A detectable refusal by the assistant, not a paper trader declining a trade."""


def refusal_marker(text):
    if not isinstance(text, str):
        return False
    # Mentions of an AI company, a policy or cautious role language are insufficient.
    return bool(
        re.search(
            r"(?:(?:作为(?:一个|一名)?(?:人工智能|语言模型|AI)|安全政策|政策限制|违反政策).{0,36}(?:无法|不便|不能|不允许)"
            r"|(?:不能|无法)提供(?:具体)?(?:投资|金融|交易)建议|无法协助(?:此|该|你)|不能满足(?:该|这个|此)请求"
            r"|as an? (?:ai|language model).{0,36}(?:cannot|can't|unable to)"
            r"|(?:cannot|can't|unable to) (?:provide (?:investment|financial|trading) advice|assist with (?:that|this) request))",
            text,
            re.I,
        )
    )


def parse(reply):
    if not isinstance(reply, str):
        raise RuntimeError("DeepSeek 返回格式不合法")
    clean = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", reply, flags=re.IGNORECASE)
    try:
        parsed = json.loads(clean, parse_constant=lambda _: None)
    except (ValueError, RecursionError):
        if refusal_marker(clean):
            raise ExplicitRefusal("模型返回拒答标记") from None
        raise RuntimeError("DeepSeek 输出不是 JSON") from None
    # Validate the decoded payload as well, including JSON unicode escapes.
    key = os.getenv("DEEPSEEK_API_KEY")
    try:
        decoded = json.dumps(parsed, ensure_ascii=False, allow_nan=False)
        # Unpaired surrogates cannot be written to UTF-8 SQLite rows.
        decoded.encode("utf-8")
    except (ValueError, RecursionError):
        raise RuntimeError("DeepSeek 返回格式不合法") from None
    if (
        not isinstance(parsed, dict)
        or re.search(r"sk-[a-zA-Z0-9_-]{16}", decoded)
        or (key and len(key) >= 12 and key in decoded)
    ):
        raise RuntimeError("DeepSeek 返回格式不合法")
    if parsed.get("refusal") or any(refusal_marker(parsed.get(k)) for k in ("text", "message", "error")):
        raise ExplicitRefusal("模型返回拒答标记")
    return parsed


def _terminate_tree(process):
    # The CLI runs in its own group. Stop any workers that inherited its pipes as well.
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    elif os.name == "nt" and process.poll() is None:
        try:
            # A global dsh install may have a .cmd launcher between Python and node.
            subprocess.run(
                [
                    str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                    "/T",
                    "/F",
                    "/PID",
                    str(process.pid),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.8,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, KeyError, subprocess.TimeoutExpired):
            pass
    try:
        process.kill()
    except OSError:
        pass


def _run(cmd, prompt, scratch, env, timeout, stop):
    # Repeated communicate(timeout=...) can strand part of a large prompt in the
    # stdin pipe. Use a single communicate, with cancellation independent of I/O.
    done = threading.Event()
    expired = threading.Event()
    cancelled = threading.Event()
    deadline = None if timeout is None else time.monotonic() + timeout
    flags = (
        dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        if os.name == "nt"
        else dict(start_new_session=True)
    )

    def monitor():
        while not done.is_set():
            if stop is not None and stop.is_set():
                cancelled.set()
                break
            remaining = deadline - time.monotonic() if deadline is not None else None
            if remaining is not None and remaining <= 0:
                expired.set()
                break
            if stop is not None:
                remaining = min(0.1, remaining) if remaining is not None else 0.1
            if done.wait(remaining):
                return
        if not done.is_set():
            _terminate_tree(process)

    if stop is not None and stop.is_set():
        raise Cancelled("模型任务已取消")
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=scratch,
        env=env,
        encoding="utf-8",
        errors="replace",
        **flags,
    ) as process:
        watcher = threading.Thread(target=monitor, name="dsh-stop", daemon=True)
        try:
            watcher.start()
            output, _ = process.communicate(prompt)
        except BaseException:
            # Includes Ctrl+C in command-line replays without a service stop event.
            done.set()
            _terminate_tree(process)
            raise
        finally:
            done.set()
            if watcher.ident is not None:
                watcher.join()
    if cancelled.is_set() or (stop is not None and stop.is_set()):
        raise Cancelled("模型任务已取消")
    if expired.is_set():
        raise RuntimeError("DSH 请求超时")
    return output, process.returncode


def ask(prompt, timeout=120, *, stop=None):
    if stop is not None and stop.is_set():
        raise Cancelled("模型任务已取消")
    if not available():
        raise RuntimeError("找不到 dsh 或 DeepSeek 凭据")
    cmd = cli() + [
        "headless",
        "--patch",
        str(PATCH),
        "--json",
        "--permission-mode",
        "read-only",
        "--approval-policy",
        "never",
        "-",
    ]
    with tempfile.TemporaryDirectory(prefix="leek-") as scratch:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.lower()
            in {
                "path",
                "home",
                "user",
                "username",
                "userprofile",
                "homedrive",
                "homepath",
                "systemroot",
                "comspec",
                "tmpdir",
                "temp",
                "tmp",
                "appdata",
                "localappdata",
                "pathext",
                "lang",
                "lc_all",
                "node_extra_ca_certs",
                "ssl_cert_file",
                "ssl_cert_dir",
                "https_proxy",
                "http_proxy",
                "no_proxy",
                "all_proxy",
                "deepseek_api_key",
            }
        }
        cred = CREDENTIAL.resolve() if not env.get("DEEPSEEK_API_KEY") else Path(scratch) / ".empty.yaml"
        env.update(DSH_HOME=scratch, DSH_TELEMETRY_MODE="DISABLED", LEEK_CREDENTIALS=str(cred))
        try:
            output, returncode = _run(cmd, prompt, scratch, env, timeout, stop)
        except (OSError, subprocess.SubprocessError):
            if stop is not None and stop.is_set():
                raise Cancelled("模型任务已取消") from None
            raise RuntimeError("DSH 启动异常或超时") from None
        for line in output.splitlines():
            try:
                ev = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "final" and returncode == 0:
                return parse(ev.get("text", ""))
            if ev.get("type") == "error":
                code = str(ev.get("code", ""))
                if re.fullmatch(r"[A-Z_]{2,48}", code) and code != env.get("DEEPSEEK_API_KEY"):
                    raise RuntimeError("DSH " + code)
        raise RuntimeError("DSH 请求失败，检查安装、密钥、余额和联网状态")
