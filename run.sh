#!/usr/bin/env bash
# Start the app. Creates the Python environment on the first run, and installs
# the packages whenever requirements.txt has changed since they were installed.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/pip ]; then
  python3 -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip || true
fi
if ! cmp -s requirements.txt .venv/requirements.txt; then
  echo "Installing the Python packages. This can take a few minutes the first time."
  if .venv/bin/pip install --quiet -r requirements.txt; then
    cp requirements.txt .venv/requirements.txt
  elif .venv/bin/python -c "import htr.app" 2>/dev/null; then
    echo "The packages could not be updated. The app starts with the ones it has." >&2
  else
    echo "The packages could not be installed. Check the internet connection and start the app again." >&2
    exit 1
  fi
fi
exec .venv/bin/python -m htr "$@"
