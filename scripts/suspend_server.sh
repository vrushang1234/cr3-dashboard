#!/bin/sh
cd "$(dirname "$0")/.." || exit 1
if [ ! -x .venv/bin/python ]; then
    echo "Run scripts/setup.sh first."
    exit 1
fi
exec .venv/bin/python -m backend.tools.suspend_server "$@"
