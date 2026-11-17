"""Write or check ``backend/api/openapi.json``.

python -m backend.api.export_schema           write the file
python -m backend.api.export_schema --check   exit 1 if the committed file is out of date
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Final

from backend.api.schema import schema_bytes, schema_sha256

__all__ = ["OPENAPI_PATH", "main"]

OPENAPI_PATH: Final = Path(__file__).resolve().parent / "openapi.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.api.export_schema")
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if the committed file differs from a fresh export",
    )
    args = parser.parse_args(argv)
    fresh = schema_bytes()
    if args.check:
        try:
            committed = OPENAPI_PATH.read_bytes()
        except OSError:
            print(f"{OPENAPI_PATH} cannot be read; run python -m backend.api.export_schema.")
            return 1
        if committed != fresh:
            print(
                f"{OPENAPI_PATH} is out of date; run python -m backend.api.export_schema "
                "and commit the result."
            )
            return 1
        print(f"openapi.json is up to date (sha256 {schema_sha256()}).")
        return 0
    OPENAPI_PATH.write_bytes(fresh)  # bytes: no newline translation on Windows
    print(f"wrote {OPENAPI_PATH} (sha256 {schema_sha256()}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
