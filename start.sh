#!/usr/bin/env bash
# Tellgen LitPusher - start. Linux / macOS.
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  echo ".venv not found, running install.sh first ..."
  ./install.sh || exit 1
fi
echo "Starting Tellgen LitPusher ..."
.venv/bin/python server.py
