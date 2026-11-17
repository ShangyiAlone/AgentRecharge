#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if command -v uv >/dev/null 2>&1; then
  export UV_CACHE_DIR="${UV_CACHE_DIR:-${TMPDIR:-/tmp}/agentrecharge-uv}"
  if [[ ! -x .venv/bin/python ]]; then uv venv --python 3.12 .venv; fi
  uv pip install --python .venv/bin/python --require-hashes -r requirements.txt
else
  if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
  .venv/bin/python -m pip install --require-hashes -r requirements.txt
fi
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py seed_catalog
.venv/bin/python manage.py check
echo '初始化完成。创建管理员：.venv/bin/python manage.py create_operator'
echo '启动本地服务：bash scripts/dev.sh'
