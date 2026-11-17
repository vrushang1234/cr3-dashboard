"""The client and the preflight tool import with nothing but the standard library installed."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

MODULES = [
    "backend.tools.preflight",
    "backend.robot",
    "backend.robot.errors",
    "backend.robot.wire",
    "backend.robot.feedback",
    "backend.robot.transport",
    "backend.robot.dashboard",
    "backend.robot.alarms",
    "backend.robot.modes",
]

SCRIPT = """
import importlib, sys
sys.path.insert(0, {root!r})
importlib.import_module({module!r})
files = {{getattr(m, "__file__", None) or "" for m in sys.modules.values()}}
bad = sorted(f for f in files if "site-packages" in f or "dist-packages" in f)
print("LOADED_FROM_SITE_PACKAGES=" + repr(bad))
"""


@pytest.mark.parametrize("module", MODULES)
def test_import_with_isolated_interpreter_loads_nothing_from_site_packages(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", SCRIPT.format(root=str(REPO_ROOT), module=module)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "LOADED_FROM_SITE_PACKAGES=[]" in result.stdout
    assert "Traceback" not in result.stderr
