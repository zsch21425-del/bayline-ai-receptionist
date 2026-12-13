#!/usr/bin/env bash
# Run every test offline. Uses pytest if installed, else the standard library runner.
set -euo pipefail
cd "$(dirname "$0")/.."
if python3 -c "import pytest" 2>/dev/null; then
  exec python3 -m pytest -q tests "$@"
fi
exec python3 -m unittest discover -s tests -t . "$@"
