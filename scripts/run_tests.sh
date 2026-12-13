#!/usr/bin/env bash
# Run every test offline (no calls, no texts, no LLM: fakes only).
set -euo pipefail
cd "$(dirname "$0")/.."
PY=python3
[ -x .venv/bin/python ] && PY=.venv/bin/python
exec "$PY" -m pytest -q tests "$@"
