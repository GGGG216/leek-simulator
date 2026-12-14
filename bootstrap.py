"""Prepare project-local runtime dependencies, then start run.py."""

from __future__ import annotations

import importlib
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
PACKAGES = RUNTIME / "python"
DSH = RUNTIME / "node_modules/@deepseek-ai/dsh/lib/bin.js"
DSH_VERSION = "0.2.2-rc.5"


def _setup_env():
    # Only pass the variables needed to resolve executables, TLS and proxies.
    # Keep installer state and the dsh version probe away from user profiles.
    allowed = (
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "COMSPEC",
        "WINDIR",
        "TMP",
        "TEMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
        "REQUESTS_CA_BUNDLE",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
    )
    env = {name: os.environ[name] for name in allowed if name in os.environ}
    home = RUNTIME / "setup"
    home.mkdir(parents=True, exist_ok=True)
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        DSH_HOME=str(home / "dsh"),
        NPM_CONFIG_CACHE=str(home / "npm"),
        PIP_NO_INPUT="1",
    )
    return env


def _run(cmd, timeout=12):
    try:
        result = subprocess.run(
            cmd,
            cwd=ROOT,
            env=_setup_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _has_zones():
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        ZoneInfo("America/New_York")
        ZoneInfo("Asia/Hong_Kong")
    except ZoneInfoNotFoundError:
        return False
    return True


def _include_local_packages():
    sys.path.insert(0, str(PACKAGES))
    old = os.getenv("PYTHONPATH")
    os.environ["PYTHONPATH"] = str(PACKAGES) + (os.pathsep + old if old else "")


def _prepare_zones():
    if _has_zones():
        return True
    print("正在为行情安装时区数据 tzdata…", flush=True)
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "--disable-pip-version-check",
        "--no-cache-dir",
        "install",
        "--target",
        str(PACKAGES),
        "--upgrade",
        "--only-binary=:all:",
        "--retries",
        "1",
        "--timeout",
        "15",
        "tzdata",
    ]
    if _run(cmd, timeout=100) is None:
        return False
    if str(PACKAGES) not in sys.path:
        _include_local_packages()
    importlib.invalidate_caches()
    return _has_zones()


def _prepare_dsh():
    node = shutil.which("node")
    version = _run([node, "--version"]) if node else None
    match = re.fullmatch(r"v(\d+)\.(\d+)\.\d+", version or "")
    if not match or tuple(map(int, match.groups())) < (24, 9):
        return "DeepSeek Harness 需要 Node.js 24.9 或更高版本"

    local = [node, str(DSH), "--version"]
    if DSH.is_file():
        if _run(local) == DSH_VERSION:
            return None
    else:
        binary = shutil.which("dsh")
        if binary and _run([binary, "--version"]) == DSH_VERSION:
            return None

    npm = shutil.which("npm")
    if not npm:
        return "未找到 npm，无法安装 DeepSeek Harness"
    print(
        f"正在项目内安装 DeepSeek Harness {DSH_VERSION}，首次安装约占 1.5 GiB。可用 --rules 跳过安装。",
        flush=True,
    )
    cmd = [
        npm,
        "install",
        "--prefix",
        ".runtime",
        "--no-audit",
        "--no-fund",
        "--save-exact",
        "--ignore-scripts",
        "--fetch-retries=1",
        f"@deepseek-ai/dsh@{DSH_VERSION}",
    ]
    if _run(cmd, timeout=240) is None or _run(local) != DSH_VERSION:
        return "DeepSeek Harness 安装或版本检查失败，请检查网络和项目目录的写入权限"
    return None


def main(args):
    if sys.version_info < (3, 10):
        print("需要 Python 3.10 或更高版本。", file=sys.stderr)
        return 1
    os.chdir(ROOT)
    if PACKAGES.is_dir():
        _include_local_packages()
    if not any(arg in args for arg in ("--help", "-h", "--offline")):
        if not _prepare_zones():
            print(
                "缺少时区数据。请检查联网和 pip，然后执行 python -m pip install --target .runtime/python tzdata。",
                file=sys.stderr,
            )
            return 1
        if "--rules" not in args:
            reason = _prepare_dsh()
            if reason:
                print(f"{reason}。本次使用本地规则模式。", file=sys.stderr, flush=True)
                args = ["--rules", *args]
    cmd = [sys.executable, "-X", "utf8", "run.py", *args]
    if os.name == "nt":
        # Console Ctrl+C reaches both processes. Let run.py finish its own
        # database shutdown instead of subprocess.call killing it mid-write.
        previous = signal.signal(signal.SIGINT, lambda *_: None)
        try:
            return subprocess.call(cmd)
        finally:
            signal.signal(signal.SIGINT, previous)
    os.execv(sys.executable, cmd)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
