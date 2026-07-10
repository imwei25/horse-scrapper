#!/usr/bin/env bash
# Tellgen LitPusher - install (create local .venv). Linux / macOS.
set -e
cd "$(dirname "$0")"

PY="$(command -v python3 || command -v python || true)"
if [ -z "$PY" ]; then
  echo "[ERROR] Python 3 not found. Install it first: https://www.python.org/downloads/"
  exit 1
fi
echo "Using Python: $PY"

if [ -x ".venv/bin/python" ]; then
  echo ".venv already exists, skip creating."
else
  echo "Creating virtual environment .venv ..."
  "$PY" -m venv .venv
fi

# Only stdlib is used; requirements is empty by design.
.venv/bin/python -m pip install --upgrade pip >/dev/null 2>&1 || true
[ -f requirements.txt ] && .venv/bin/python -m pip install -r requirements.txt || true

echo "[DONE] Installed. Run ./start.sh to launch."
