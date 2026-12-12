"""Short-lived, read-only dsh profiles. The credential store is never parsed here."""

import json
import os
import re
import shutil
import subprocess
import tempfile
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


def parse(reply):
    clean = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", reply, flags=re.IGNORECASE)
    try:
        parsed = json.loads(clean, parse_constant=lambda _: None)
    except ValueError:
        raise RuntimeError("DeepSeek 输出不是 JSON") from None
    if not isinstance(parsed, dict) or re.search(r"sk-[a-zA-Z0-9_-]{16}", clean):
        raise RuntimeError("DeepSeek 返回格式不合法")
    return parsed


def ask(prompt, timeout=120):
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
            r = subprocess.run(
                cmd,
                input=prompt,
                cwd=scratch,
                env=env,
                timeout=timeout,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired) as err:
            raise RuntimeError("DSH 启动异常或超时") from err
        for line in r.stdout.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "final" and r.returncode == 0:
                return parse(ev.get("text", ""))
            if ev.get("type") == "error":
                code = str(ev.get("code", ""))
                if re.fullmatch(r"[A-Z_]{2,48}", code):
                    raise RuntimeError("DSH " + code)
        raise RuntimeError("DSH 请求失败，检查安装、密钥、余额和联网状态")
