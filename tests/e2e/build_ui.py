"""Build the UI the way the product does (tools.md section 7) and print the build folder.

Usage: python tests/e2e/build_ui.py <data dir>
Calls ``backend.tools.ui_build.build_and_swap`` (``npm ci`` then ``npm run build`` into a
temporary folder, validation, swap) and prints the folder of the resulting build as the last line.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from backend.tools._common import default_runner  # noqa: E402
from backend.tools.ui_build import build_and_swap  # noqa: E402


def main() -> int:
    data_dir = Path(sys.argv[1]).resolve()
    build = build_and_swap(ROOT, data_dir, default_runner)
    print(build.folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
