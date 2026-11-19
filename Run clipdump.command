#!/bin/bash
# Double-click to launch clipdump from source.
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "First run: installing dependencies…"
  bash Setup.command
fi
exec .venv/bin/python app.py "$@"
