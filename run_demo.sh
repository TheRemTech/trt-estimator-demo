#!/usr/bin/env bash
# Run the sample demo. Everything it prices comes from the SAMPLE data in this folder.
# PORT=8501 by default. The app opens no browser window.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"
PORT="${PORT:-8501}"
PYTHON="${PYTHON:-python3}"
if [ ! -x "$ROOT/venv/bin/python" ]; then
  "$PYTHON" -m venv "$ROOT/venv"
  "$ROOT/venv/bin/python" -m pip install --quiet --upgrade pip
  "$ROOT/venv/bin/python" -m pip install --quiet -r "$ROOT/requirements.txt"
  "$ROOT/venv/bin/python" -m pip install --quiet fastapi uvicorn
fi
[ -f customers.json ] || cp sample_data/customers.sample.json customers.json
export TRT_BOOKS_ROOT="${TRT_BOOKS_ROOT:-$ROOT/sample_data/books}"
export JOB_READER_NO_QWEN="${JOB_READER_NO_QWEN:-1}"
if [ -f .env.local ]; then set -a; . ./.env.local; set +a; fi
exec "$ROOT/venv/bin/streamlit" run estimator_server.py --server.port "$PORT" --server.headless true --browser.gatherUsageStats false
