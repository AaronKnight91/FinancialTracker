#!/bin/bash
# Cron wrapper: the real job is run_monthly.py (identical on every OS).
# Cron runs with a minimal environment, so use the project's venv explicitly.
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR" || exit 1
PYTHON="$PROJECT_DIR/venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="${PYTHON_FALLBACK:-python3}"
exec "$PYTHON" "$PROJECT_DIR/run_monthly.py" "$@"
