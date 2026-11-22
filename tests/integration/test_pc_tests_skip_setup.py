"""The bench run's tests-only way to skip its set-up (ruling 154(b), T7.16b).

`scripts/pc_tests.py` builds `.venv-test` from the lock file. For its own tests it has one
variable, `CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV`, naming an existing environment.
A run made that way proves nothing about the lock file, so the report must say so in three places
(its first line, its options and its notes), and the tool must fail, with a report, when the
folder holds no Python. These tests start the tool for real over a stand-in suite (the helpers are
those of `test_pc_tests_report_run.py`).
"""

from __future__ import annotations

import sys
from pathlib import Path

from tests.integration.test_pc_tests_report_run import (
    SKIP_SETUP_VARIABLE,
    Run,
    run_tool,
    write_suite,
)

PASSING = {"test_x.py": "def test_x():\n    pass\n"}


def _first_line(run: Run) -> str:
    return run.text.splitlines()[0]


def test_a_run_with_the_variable_says_so_in_its_first_line_its_options_and_its_notes(
    tmp_path: Path,
) -> None:
    run = run_tool(tmp_path, write_suite(tmp_path / "suite", PASSING), "--workers", "1")
    assert run.code == 0, run.stdout[-2000:]
    mark = f"SET-UP SKIPPED: {SKIP_SETUP_VARIABLE} is set"
    assert mark in _first_line(run), _first_line(run)
    options = [ln for ln in run.text.splitlines() if ln.startswith("Options:")]
    assert len(options) == 1, options
    assert mark in options[0], options
    notes = run.section("Notes")
    assert "SET-UP SKIPPED" in notes, notes
    assert SKIP_SETUP_VARIABLE in notes, notes
    assert "did not install from requirements-dev.lock" in notes
    assert "not a real run" in options[0]
    # and the console says it too, before anything else of the run
    assert f"WARNING: {SKIP_SETUP_VARIABLE} is set" in run.stdout


def test_a_folder_with_no_python_fails_the_run_with_a_report_that_says_why(tmp_path: Path) -> None:
    nothing = tmp_path / "nothing-here"
    nothing.mkdir()
    run = run_tool(
        tmp_path,
        write_suite(tmp_path / "suite", PASSING),
        "--workers",
        "1",
        env={SKIP_SETUP_VARIABLE: str(nothing)},
    )
    assert run.code != 0
    assert "| FAILED |" in _first_line(run)
    assert "names no environment with a Python" in run.text
    assert "SET-UP SKIPPED" in _first_line(run)  # still marked: it did not run with the lock either
    assert "PASSED" not in _first_line(run)


def test_the_environment_named_is_the_one_the_tests_run_in(tmp_path: Path) -> None:
    """The stand-in suite reports its own interpreter's prefix: it is the named folder's."""
    suite = write_suite(
        tmp_path / "suite",
        {
            "test_where.py": (
                "import sys\n"
                "def test_where(record_property):\n"
                "    record_property('prefix', sys.prefix)\n"
                "    assert sys.prefix == " + repr(sys.prefix) + "\n"
            )
        },
    )
    run = run_tool(tmp_path, suite, "--workers", "1")
    assert run.code == 0, run.stdout[-2000:]
