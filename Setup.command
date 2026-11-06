#!/bin/bash
# Double-click this once to install ClipSort's dependencies on your Mac.
set -e
cd "$(dirname "$0")"

echo "Setting up ClipSort…"
if command -v uv >/dev/null 2>&1; then
  # --allow-existing lets you run Setup again without deleting .venv first
  uv venv --allow-existing --python 3.12 .venv
  uv pip install --python .venv/bin/python -r requirements.txt
else
  PY=$(command -v python3.12 || command -v python3.11 || command -v python3.10 || command -v python3)
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
fi

echo ""
echo "Done. Double-click 'Run ClipSort.command' to open the app."
