#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "[Xport] Creating local Python virtual environment..."
  python3 -m venv .venv
  echo "[Xport] Installing dependencies..."
  .venv/bin/pip install -r requirements.txt
  echo "[Xport] Ensuring Playwright Chromium browser is installed..."
  .venv/bin/playwright install chromium
fi

echo "[Xport] Launching Xport – X Bookmark Exporter..."
exec .venv/bin/python run.py
