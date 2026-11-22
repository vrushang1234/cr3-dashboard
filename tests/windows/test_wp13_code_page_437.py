"""WP13 (`M7-hardening.md` 11.3): a console in code page 437.

Every tool (and the server) is run with `--help`, with an option it does not have, and (those that
take `--config`) with a configuration that does not exist, with its output set to code page 437 in
strict mode (`PYTHONIOENCODING=cp437:strict`): a character that the console could not show makes
the program fail with `UnicodeEncodeError`. The bytes that came out must also be all ASCII, which
is what the tools promise (`tools.md` 1). Recorded: any character that could not be encoded, and
the programs and cases run. Runs on Linux too (the codec exists there); no Windows-only line.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.windows.benchutil import REPO_ROOT
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: runs many processes and reports the result


def tool_modules() -> list[str]:
    names = []
    for path in sorted((REPO_ROOT / "backend" / "tools").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not path.name.startswith("_") and "def main(" in text and "__main__" in text:
            names.append(f"backend.tools.{path.stem}")
    return [*names, "backend.api"]


def _run(module: str, *args: str) -> tuple[int, bytes]:
    env = {**os.environ, "PYTHONIOENCODING": "cp437:strict"}
    done = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def test_the_tools_are_found() -> None:
    modules = tool_modules()
    assert {"backend.tools.doctor", "backend.tools.start", "backend.api"} <= set(modules), modules


def test_no_tool_prints_what_a_437_console_cannot_show(tmp_path: Path, probe: Probe) -> None:
    missing = str(tmp_path / "no-such-config.yaml")
    problems: list[str] = []
    ran = 0
    for module in tool_modules():
        cases = [("--help",), ("--no-such-option",)]
        if module in ("backend.tools.doctor", "backend.tools.start", "backend.api"):
            cases.append(("--config", missing))
        for args in cases:
            code, output = _run(module, *args)
            ran += 1
            text = output.decode("ascii", errors="replace")
            if b"UnicodeEncodeError" in output or not output.isascii():
                bad = sorted({c for c in output.decode("utf-8", "replace") if ord(c) > 127})
                problems.append(f"{module} {' '.join(args[:1])}: {bad!a} {text[-120:]!a}")
            elif re.search(r"Traceback \(most recent call last\)", text):
                problems.append(f"{module} {args[0]}: a traceback (exit {code})")
    probe.record("programs_run_count", ran)
    probe.record("unencodable_characters", ascii(problems) if problems else "none")
    assert not problems, problems
