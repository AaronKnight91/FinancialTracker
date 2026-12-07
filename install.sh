#!/bin/bash
# Thin wrapper: the real installer is install.py, which works the same on every OS.
#   ./install.sh [--lock] [--dev] [--dry-run]
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Python 3.10+ is required but '$PYTHON' was not found." >&2
  exit 1
fi
exec "$PYTHON" "$PROJECT_DIR/install.py" "$@"
