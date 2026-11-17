#!/bin/sh
cd "$(dirname "$0")/.." || exit 1
if ! command -v python3.14 >/dev/null 2>&1; then
    echo "Python 3.14 was not found. Install it from python.org for your own account."
    exit 3
fi
exec python3.14 -m backend.tools.preflight "$@"
