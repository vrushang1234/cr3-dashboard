"""Run the whole Python test suite: the parallel part, then the `serial` part alone.

Usage: python scripts/run_tests.py [extra pytest arguments]

Tests marked `serial` measure timing and must not share the machine with other tests, so they
run in a second pytest process without workers. Works the same on Windows and Linux.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(extra_args: list[str]) -> int:
    """Run both parts and return the first non-zero exit code (or 0)."""
    parallel = [sys.executable, "-m", "pytest", "-m", "not soak and not serial", *extra_args]
    serial = [sys.executable, "-m", "pytest", "-n", "0", "-m", "serial and not soak", *extra_args]
    code = 0
    for command in (parallel, serial):
        result = subprocess.run(command, cwd=ROOT, check=False).returncode
        # Exit code 5 means "no tests collected", which is fine until tests carry the marker.
        if result not in (0, 5) and code == 0:
            code = result
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
