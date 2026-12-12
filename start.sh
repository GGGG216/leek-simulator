#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
for python_bin in python3 python python3.15 python3.14 python3.13 python3.12 python3.11 python3.10; do
    if command -v "$python_bin" >/dev/null 2>&1 && "$python_bin" -c 'import sys; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1; then
        exec "$python_bin" -X utf8 bootstrap.py "$@"
    fi
done
echo '需要 Python 3.10 或更新版本。下载地址 https://www.python.org/downloads/' >&2
exit 1
