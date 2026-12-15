#!/usr/bin/env bash
# Local OCR Studio 一键启动（macOS / Linux）
set -euo pipefail

cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
VENV=.venv

if [ ! -d "$VENV" ]; then
  echo "首次运行：创建虚拟环境并安装依赖（需要一次联网）…"
  "$PY" -m venv "$VENV"
  "$VENV/bin/pip" install --upgrade pip >/dev/null
  "$VENV/bin/pip" install -r requirements.txt
fi

exec "$VENV/bin/python" -m ocrstudio serve "$@"