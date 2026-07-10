#!/usr/bin/env bash
# Niuma LitPusher - start. Linux / macOS.
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  echo ".venv not found, running install.sh first ..."
  ./install.sh || exit 1
fi

# Free port 8760 (stop old server) so we never connect to a stale version
if command -v lsof >/dev/null 2>&1; then
  lsof -ti tcp:8760 | xargs -r kill -9 2>/dev/null || true
elif command -v fuser >/dev/null 2>&1; then
  fuser -k 8760/tcp 2>/dev/null || true
fi

echo "Starting Niuma LitPusher ..."
.venv/bin/python server.py
