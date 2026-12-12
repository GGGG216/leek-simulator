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
    clean = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", reply, flags=re.IGNORECASE)
    try:
        parsed = json.loads(clean, parse_constant=lambda _: None)
    except ValueError:
        if refusal_marker(clean):
            raise ExplicitRefusal("模型返回拒答标记") from None
        raise RuntimeError("DeepSeek 输出不是 JSON") from None
    if not isinstance(parsed, dict) or re.search(r"sk-[a-zA-Z0-9_-]{16}", clean):
        raise RuntimeError("DeepSeek 返回格式不合法")
    if parsed.get("refusal") or any(refusal_marker(parsed.get(k)) for k in ("text", "message", "error")):
        raise ExplicitRefusal("模型返回拒答标记")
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
