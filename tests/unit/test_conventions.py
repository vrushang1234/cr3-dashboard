"""The conventions of `CLAUDE.md` that can be read from the source, as tests (`M7-hardening.md`
11.1, T7.4). Rows 3, 4 and 17 are here; rows 1 and 2 are in `test_time_sources.py` and
`test_timed_waits.py`; rows 5 to 16 are in `test_windows_static.py`.

Every row has the same shape:

- a checker that returns the places that break the rule, found with `ast` or plain text;
- `PINNED`: an allowed exception, keyed by place, each with its reason (an entry without a reason
  fails, and so does an entry whose place no longer breaks the rule: nothing is pinned for good);
- `FINDINGS`: a place that breaks the rule and has not been ruled on yet. The test
  `test_<row>_places_are_pinned_or_findings` is green while the list is exact and fails the day a
  new place appears or a listed one is corrected without the list being updated; the strict
  expected failure `test_<row>_has_no_findings` names the finding and passes (so fails the gate)
  when the last one is fixed, which is when T7.12 removes it;
- a self-test that plants a violation in a source text and shows the checker finds it.

A place is `path::text-of-the-line` (stable when lines move), or `path` for row 17's serial
markers, where many lines of one file are alike.
"""

# ruff: noqa: E501  (long pinned texts and planted sources are kept on one line)

from __future__ import annotations

import ast
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

Place = tuple[str, int, str]  # (relative path, line number, text of the line)


def tracked(prefix: str, suffix: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", prefix], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(name for name in out.splitlines() if name.endswith(suffix))


def scan(
    prefixes: tuple[str, ...], check: Callable[[str], list[tuple[int, str]]], *, key: str = "line"
) -> Counter[str]:
    """Run `check(source)` over every tracked `.py` file under `prefixes`: place -> count."""
    found: Counter[str] = Counter()
    seen = 0
    for prefix in prefixes:
        for rel in tracked(prefix, ".py"):
            seen += 1
            source = (ROOT / rel).read_text(encoding="utf-8")
            for _lineno, text in check(source):
                found[rel if key == "file" else f"{rel}::{text}"] += 1
    assert seen > 10, "the scan found no files"
    return found


def lines_of(found: Counter[str]) -> str:
    return "\n".join(f"{n} x {place}" for place, n in sorted(found.items()))


def assert_pinned_or_finding(
    found: Counter[str],
    pinned: dict[str, tuple[int, str]],
    findings: dict[str, tuple[int, str]],
) -> None:
    assert not set(pinned) & set(findings)
    for table in (pinned, findings):
        for place, (count, reason) in table.items():
            assert count >= 1, place
            assert len(reason) > 15, f"no reason for {place}"
    expected = Counter({place: n for place, (n, _) in {**pinned, **findings}.items()})
    assert found == expected, (
        "a place was added, removed or corrected: pin it in PINNED with its reason, list it in "
        "FINDINGS, or fix it. Found now:\n" + lines_of(found)
    )


def assert_no_findings(found: Counter[str], pinned: dict[str, tuple[int, str]]) -> None:
    rest = Counter({p: n for p, n in found.items() if p not in pinned})
    assert not rest, lines_of(rest)


# ---------------------------------------------------------------------------- row 3: encoding

_TEXT_ENCODINGS = {"utf-8", "utf-8-sig"}
_NOT_A_FILE = {"webbrowser", "os", "socket", "zipfile", "tarfile", "asyncio", "serial"}


def _arg(call: ast.Call, name: str, position: int) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return call.args[position] if len(call.args) > position else None


def _is_text_mode(call: ast.Call, position: int) -> bool:
    mode = _arg(call, "mode", position)
    if mode is None:
        return True
    return not (
        isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "b" in mode.value
    )


def _utf8(call: ast.Call, position: int) -> bool:
    value = _arg(call, "encoding", position)
    return isinstance(value, ast.Constant) and value.value in _TEXT_ENCODINGS


def missing_encoding(source: str) -> list[tuple[int, str]]:
    """Calls that open a text file without `encoding="utf-8"` (or `"utf-8-sig"`).

    Builtin-style `open(file, mode, buffering, encoding)` (also `io.open`, `os.fdopen`), the
    path-style `<Path>.open(mode, buffering, encoding)`, `read_text(encoding)` and
    `write_text(data, encoding)`. A mode that is not a literal counts as text.
    """
    lines = source.splitlines()
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        bad = False
        if isinstance(func, ast.Name) and func.id == "open":
            bad = _is_text_mode(node, 1) and not _utf8(node, 3)
        elif isinstance(func, ast.Attribute):
            receiver = ast.unparse(func.value)
            if func.attr == "read_text":
                bad = not _utf8(node, 0)
            elif func.attr == "write_text":
                bad = not _utf8(node, 1)
            elif func.attr == "fdopen" or (func.attr == "open" and receiver == "io"):
                bad = _is_text_mode(node, 1) and not _utf8(node, 3)
            elif (
                func.attr == "open"
                and receiver.split(".")[0] not in _NOT_A_FILE
                # `<Path>.open(...)`; with no argument only a receiver named like a path counts.
                and (node.args or node.keywords or "path" in receiver.lower())
            ):
                bad = _is_text_mode(node, 0) and not _utf8(node, 2)
        if bad:
            found.append((node.lineno, lines[node.lineno - 1].strip()))
    return found


ENCODING_PINNED: dict[str, tuple[int, str]] = {
    "backend/core/logs.py::"
    'return Path(self.baseFilename).open(self.mode, encoding=self.encoding, newline="\\n")': (
        1,
        'the log handler opens its file with `self.encoding`, which its constructor sets to "utf-8"',
    ),
    "backend/tools/_common.py::"
    'with opener.open(f"http://127.0.0.1:{port}/api/v1/health", timeout=timeout_s) as reply:': (
        2,
        "`opener.open` is urllib's OpenerDirector (an HTTP request), not a file",
    ),
    'tests/unit/core/test_motion_sink.py::lock.open("fence-B")': (
        2,
        "`lock.open` is that test's own stand-in lock (a name), not a file",
    ),
    'tests/unit/core/test_motion_sink.py::lock.open("reset-C")': (
        1,
        "`lock.open` is that test's own stand-in lock (a name), not a file",
    ),
    'tests/unit/core/test_motion_sink.py::lock.open("tick-A")': (
        2,
        "`lock.open` is that test's own stand-in lock (a name), not a file",
    ),
}
ENCODING_FINDINGS: dict[str, tuple[int, str]] = {}


def test_row3_places_are_pinned_or_findings() -> None:
    found = scan(("backend", "scripts", "tests"), missing_encoding)
    assert_pinned_or_finding(found, ENCODING_PINNED, ENCODING_FINDINGS)


def test_row3_has_no_findings() -> None:
    assert_no_findings(scan(("backend", "scripts", "tests"), missing_encoding), ENCODING_PINNED)


@pytest.mark.parametrize(
    "line",
    [
        "open('a.txt')",
        "open('a.txt', 'w')",
        "open('a.txt', mode='r', newline='')",
        "Path('a').read_text()",
        "Path('a').write_text('x')",
        "Path('a').open('w')",
        "Path('a').open()",
        "open('a', encoding='latin-1')",
        "Path('a').read_text('cp1252')",
        "open('a', 'rt', encoding=name)",
        "open('a', mode)",
    ],
)
def test_row3_checker_finds_each_form(line: str) -> None:
    assert missing_encoding(f"def f():\n    {line}\n"), line


@pytest.mark.parametrize(
    "line",
    [
        "open('a.txt', encoding='utf-8')",
        "open('a.txt', 'w', encoding='utf-8', newline='')",
        "open('a.bin', 'rb')",
        "open('a.bin', mode='wb')",
        "Path('a').read_text(encoding='utf-8')",
        "Path('a').read_text('utf-8-sig')",
        "Path('a').write_text('x', encoding='utf-8')",
        "Path('a').open('ab')",
        "webbrowser.open(address)",
        "lock.open()",
    ],
)
def test_row3_checker_leaves_the_right_forms_alone(line: str) -> None:
    assert not missing_encoding(f"def f():\n    {line}\n"), line


# ------------------------------------------------------------------- row 4: no TestClient


def uses_testclient(source: str) -> list[tuple[int, str]]:
    """An import of `fastapi.testclient` / `starlette.testclient`, or a name `TestClient`."""
    lines = source.splitlines()
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        hit = False
        if isinstance(node, ast.Import):
            hit = any(a.name.endswith("testclient") for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            hit = module.endswith("testclient") or any(
                a.name in ("testclient", "TestClient") for a in node.names
            )
        elif isinstance(node, ast.Name):
            hit = node.id == "TestClient"
        elif isinstance(node, ast.Attribute):
            hit = node.attr in ("TestClient", "testclient")
        if hit:
            found.append((node.lineno, lines[node.lineno - 1].strip()))
    return found


TESTCLIENT_PINNED: dict[str, tuple[int, str]] = {}
TESTCLIENT_FINDINGS: dict[str, tuple[int, str]] = {}


def test_row4_places_are_pinned_or_findings() -> None:
    found = scan(("tests",), uses_testclient)
    assert_pinned_or_finding(found, TESTCLIENT_PINNED, TESTCLIENT_FINDINGS)


@pytest.mark.xfail(
    bool(TESTCLIENT_FINDINGS), strict=True, reason="findings: see TESTCLIENT_FINDINGS"
)
def test_row4_has_no_findings() -> None:
    assert_no_findings(scan(("tests",), uses_testclient), TESTCLIENT_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        "from fastapi.testclient import TestClient\n",
        "import fastapi.testclient\n",
        "from starlette.testclient import TestClient\n",
        "from fastapi import testclient\n",
        "import fastapi\nc = fastapi.testclient.TestClient(app)\n",
        "def f(TestClient):\n    return TestClient(app)\n",
    ],
)
def test_row4_checker_finds_each_form(source: str) -> None:
    assert uses_testclient(source), source


def test_row4_checker_ignores_text_and_httpx() -> None:
    source = '"""never fastapi.testclient.TestClient"""\nimport httpx\nx = "TestClient"\n'
    assert not uses_testclient(source)


# ------------------------------------------------ row 17: serial reasons, private core names

_REASON = re.compile(r"#\s*[a-e]\s*:")


def serial_without_reason(source: str) -> list[tuple[int, str]]:
    """Every `pytest.mark.serial` whose own line has no `# <letter a-e>:` comment (6.2)."""
    lines = source.splitlines()
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "serial"
            and ast.unparse(node.value) == "pytest.mark"
        ):
            line = lines[node.lineno - 1]
            if not _REASON.search(line):
                found.append((node.lineno, line.strip()))
    return found


# `M7-hardening.md` 6.2: T7.13 moves the unjustified `serial` tests to the parallel pass and writes
# the letter beside the rest. Until then every marker is a finding; counted per file.
SERIAL_WHY = "finding: no reason letter beside the marker (6.2); T7.13 moves or letters it"
SERIAL_FINDINGS: dict[str, tuple[int, str]] = {
    "tests/faults/test_clear_stop_window.py": (1, SERIAL_WHY),
    "tests/faults/test_drag_faults.py": (3, SERIAL_WHY),
    "tests/faults/test_drag_under_stop.py": (11, SERIAL_WHY),
    "tests/faults/test_external_motion_during_disable.py": (1, SERIAL_WHY),
    "tests/faults/test_feedback_during_motion.py": (1, SERIAL_WHY),
    "tests/faults/test_feedback_rules.py": (1, SERIAL_WHY),
    "tests/faults/test_first_send_discard.py": (1, SERIAL_WHY),
    "tests/faults/test_gripper_faults.py": (2, SERIAL_WHY),
    "tests/faults/test_gripper_stop_window.py": (1, SERIAL_WHY),
    "tests/faults/test_late_reader.py": (5, SERIAL_WHY),
    "tests/faults/test_late_replies.py": (1, SERIAL_WHY),
    "tests/faults/test_loop_watch.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_fault_latch.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_faults.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_fence.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_reconcile.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_stop.py": (1, SERIAL_WHY),
    "tests/faults/test_motion_stop_faults.py": (1, SERIAL_WHY),
    "tests/faults/test_owed_reset.py": (1, SERIAL_WHY),
    "tests/faults/test_shutdown_commands.py": (1, SERIAL_WHY),
    "tests/faults/test_shutdown_phase4.py": (1, SERIAL_WHY),
    "tests/faults/test_stop_carrying.py": (1, SERIAL_WHY),
    "tests/faults/test_stop_cause_origin.py": (2, SERIAL_WHY),
    "tests/faults/test_stop_guards.py": (1, SERIAL_WHY),
    "tests/faults/test_stop_hang.py": (1, SERIAL_WHY),
    "tests/faults/test_supervisor_guard.py": (1, SERIAL_WHY),
    "tests/faults/test_suspend_during_jog.py": (1, SERIAL_WHY),
    "tests/integration/test_api_drag.py": (1, SERIAL_WHY),
    "tests/integration/test_api_end_effector.py": (1, SERIAL_WHY),
    "tests/integration/test_calibration_core.py": (1, SERIAL_WHY),
    "tests/integration/test_characterise_run.py": (1, SERIAL_WHY),
    "tests/integration/test_check_path_recording.py": (1, SERIAL_WHY),
    "tests/integration/test_check_speeds_recording.py": (1, SERIAL_WHY),
    "tests/integration/test_core_feedback.py": (1, SERIAL_WHY),
    "tests/integration/test_core_monitor.py": (1, SERIAL_WHY),
    "tests/integration/test_drag_mode.py": (3, SERIAL_WHY),
    "tests/integration/test_goto.py": (6, SERIAL_WHY),
    "tests/integration/test_gripper.py": (5, SERIAL_WHY),
    "tests/integration/test_idle_disable.py": (2, SERIAL_WHY),
    "tests/integration/test_jog_control.py": (1, SERIAL_WHY),
    "tests/integration/test_kill_server.py": (1, SERIAL_WHY),
    "tests/integration/test_lock_recheck.py": (1, SERIAL_WHY),
    "tests/integration/test_motion_records.py": (1, SERIAL_WHY),
    "tests/integration/test_power_enable.py": (2, SERIAL_WHY),
    "tests/integration/test_priority_reported.py": (3, SERIAL_WHY),
    "tests/integration/test_recording.py": (1, SERIAL_WHY),
    "tests/integration/test_registry_diagnostics.py": (1, SERIAL_WHY),
    "tests/integration/test_reset_check.py": (3, SERIAL_WHY),
    "tests/integration/test_reset_check_clocks.py": (2, SERIAL_WHY),
    "tests/integration/test_review_exit.py": (1, SERIAL_WHY),
    "tests/integration/test_review_operations.py": (1, SERIAL_WHY),
    "tests/integration/test_server_process.py": (1, SERIAL_WHY),
    "tests/integration/test_stop_malformed.py": (2, SERIAL_WHY),
    "tests/integration/test_suspend_server_tool.py": (9, SERIAL_WHY),
    "tests/integration/test_take_over_drag.py": (2, SERIAL_WHY),
    "tests/integration/test_ws_lock.py": (1, SERIAL_WHY),
    "tests/integration/test_ws_motion_timing.py": (1, SERIAL_WHY),
    "tests/integration/test_ws_telemetry.py": (1, SERIAL_WHY),
    "tests/soak/test_stop_random.py": (1, SERIAL_WHY),
    "tests/unit/control/test_loop.py": (1, SERIAL_WHY),
    "tests/unit/control/test_ticker.py": (1, SERIAL_WHY),
    "tests/unit/core/test_end_effector.py": (3, SERIAL_WHY),
    "tests/unit/core/test_motion_sink.py": (4, SERIAL_WHY),
    "tests/unit/core/test_procstat.py": (5, SERIAL_WHY),
    "tests/unit/core/test_tracker.py": (1, SERIAL_WHY),
    "tests/unit/robot/test_motion_client.py": (8, SERIAL_WHY),
    "tests/unit/sim/test_sim_feedback.py": (2, SERIAL_WHY),
    "tests/unit/sim/test_sim_standalone.py": (1, SERIAL_WHY),
    "tests/unit/tools/test_check_speeds.py": (1, SERIAL_WHY),
}


def private_core_names(source: str) -> list[tuple[int, str]]:
    """An underscore name taken from `backend.core.*` by `from ... import` or as `module._name`
    (the module bound by `from backend.core import x` or `import backend.core.x as m`); a
    monkeypatch target string `"backend.core.x._name"`. Dunder names are not private names."""
    lines = source.splitlines()
    tree = ast.parse(source)
    modules: set[str] = set()
    found: list[tuple[int, str]] = []

    def private(name: str) -> bool:
        return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("backend.core"):
            for alias in node.names:
                if private(alias.name):
                    found.append((node.lineno, lines[node.lineno - 1].strip()))
                else:
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("backend.core") and alias.asname:
                    modules.add(alias.asname)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
            and private(node.attr)
        ) or (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and re.fullmatch(r"backend\.core[\w.]*\._\w+", node.value)
        ):
            found.append((node.lineno, lines[node.lineno - 1].strip()))
    return found


PRIVATE_112D = (
    "ruling 112(d): the motion sink is tested as a unit with a stand-in client, because a "
    "motion thread stalled in a tick is not reachable through the core, the API or the fake robot"
)
PRIVATE_WHY = (
    "finding: an underscore name of backend.core that neither ruling 112(d) nor 139 allows"
)
PRIVATE_PINNED: dict[str, tuple[int, str]] = {
    "tests/faults/test_loop_watch.py::from backend.core.robot_core import SUPERVISOR_PERIOD_S, _StampedSink": (
        1,
        PRIVATE_112D,
    ),
    "tests/unit/core/test_motion_sink.py::from backend.core.robot_core import Job, JobClass, RobotCore, _StampedSink": (
        1,
        PRIVATE_112D,
    ),
}
PRIVATE_FINDINGS: dict[str, tuple[int, str]] = {
    "tests/faults/test_owed_reset.py::self.real = robot_core_module._sleep_until_ns": (
        1,
        PRIVATE_WHY,
    ),
    "tests/unit/core/test_suspend_process.py::assert len(platform_support._handler_refs) == before + 1": (
        1,
        PRIVATE_WHY,
    ),
    "tests/unit/core/test_suspend_process.py::assert platform_support._handler_refs[-1] is routine": (
        1,
        PRIVATE_WHY,
    ),
    'tests/unit/core/test_suspend_process.py::assert platform_support._handler_refs[-1] is routine, "still referenced after the restore"': (
        1,
        PRIVATE_WHY,
    ),
    "tests/unit/core/test_suspend_process.py::before = len(platform_support._handler_refs)": (
        1,
        PRIVATE_WHY,
    ),
    "tests/unit/core/test_suspend_process.py::platform_support._handler_refs.pop()  # the stand-in was never real: leave the list as found": (
        1,
        PRIVATE_WHY,
    ),
}


def test_row17_serial_markers_each_carry_a_reason_letter() -> None:
    found = scan(("tests",), serial_without_reason, key="file")
    assert found == Counter({p: n for p, (n, _) in SERIAL_FINDINGS.items()}), lines_of(found)


@pytest.mark.xfail(bool(SERIAL_FINDINGS), strict=True, reason="findings: see SERIAL_FINDINGS")
def test_row17_has_no_serial_marker_without_a_reason() -> None:
    assert not scan(("tests",), serial_without_reason, key="file")


def test_row17_private_core_names_are_pinned_or_findings() -> None:
    found = scan(("tests",), private_core_names)
    assert_pinned_or_finding(found, PRIVATE_PINNED, PRIVATE_FINDINGS)


@pytest.mark.xfail(bool(PRIVATE_FINDINGS), strict=True, reason="findings: see PRIVATE_FINDINGS")
def test_row17_has_no_unlisted_private_core_import() -> None:
    assert_no_findings(scan(("tests",), private_core_names), PRIVATE_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\n@pytest.mark.serial\ndef test_a(): ...\n",
        "import pytest\n@pytest.mark.serial  # measures the freeze\ndef test_a(): ...\n",
        "import pytest\n@pytest.mark.serial  # f: not a reason letter\ndef test_a(): ...\n",
        "import pytest\npytestmark = pytest.mark.serial\n",
        "import pytest\npytestmark = [pytest.mark.slow, pytest.mark.serial]\n",
    ],
)
def test_row17_checker_finds_a_serial_marker_without_a_letter(source: str) -> None:
    assert serial_without_reason(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import pytest\n@pytest.mark.serial  # a: reset within 0.035 s\ndef test_a(): ...\n",
        "import pytest\npytestmark = pytest.mark.serial  # d: kills a process\n",
        "import pytest\n@pytest.mark.slow\ndef test_a(): ...\n",
    ],
)
def test_row17_checker_accepts_a_letter(source: str) -> None:
    assert not serial_without_reason(source), source


@pytest.mark.parametrize(
    "source",
    [
        "from backend.core.robot_core import RobotCore, _StampedSink\n",
        "from backend.core import robot_core\nx = robot_core._sleep_until_ns\n",
        "import backend.core.robot_core as rc\nx = rc._JobClass\n",
        "def f(monkeypatch):\n    monkeypatch.setattr('backend.core.robot_core._sleep_until_ns', g)\n",
    ],
)
def test_row17_checker_finds_each_private_core_form(source: str) -> None:
    assert private_core_names(source), source


def test_row17_checker_allows_public_names_and_other_packages() -> None:
    source = (
        "from backend.core.robot_core import RobotCore\n"
        "from backend.tools._common import EXIT_OK\n"
        "from backend.core import robot_core\n"
        "x = robot_core.RobotCore.__init__\n"
    )
    assert not private_core_names(source)


# ------------------------------------- row 18: `.http_client()` only in the header of a `with`
# A `rig.http_client()` kept in a variable and never closed leaves a socket open to the end of the
# session, and the serial pass ended in error on it (BOARD.md ruling 183(a), T7.16i).


def http_client_outside_with(source: str) -> list[tuple[int, str]]:
    """A call of an attribute named `http_client` that is not the context expression of a `with`."""
    tree = ast.parse(source)
    allowed = {
        id(item.context_expr)
        for node in ast.walk(tree)
        if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
    }
    lines = source.splitlines()
    return [
        (node.lineno, lines[node.lineno - 1].strip())
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "http_client"
        and id(node) not in allowed
    ]


HTTP_CLIENT_PINNED: dict[str, tuple[int, str]] = {}
HTTP_CLIENT_FINDINGS: dict[str, tuple[int, str]] = {}


def test_row18_places_are_pinned_or_findings() -> None:
    found = scan(("tests",), http_client_outside_with)
    assert_pinned_or_finding(found, HTTP_CLIENT_PINNED, HTTP_CLIENT_FINDINGS)


@pytest.mark.xfail(
    bool(HTTP_CLIENT_FINDINGS), strict=True, reason="findings: see HTTP_CLIENT_FINDINGS"
)
def test_row18_has_no_http_client_call_outside_a_with() -> None:
    assert_no_findings(scan(("tests",), http_client_outside_with), HTTP_CLIENT_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        "client = rig.http_client()\n",
        "with open(p) as f, make(rig.http_client()):\n    pass\n",
        "with rig.http_client().get(url) as r:\n    pass\n",
        "x = [rig.http_client()]\n",
    ],
)
def test_row18_checker_finds_each_form(source: str) -> None:
    assert http_client_outside_with(source), source


def test_row18_checker_allows_the_with_header() -> None:
    source = (
        "with rig.http_client() as client:\n    pass\n"
        "with a(), rig.http_client() as c:\n    pass\n"
        "async def f():\n    async with rig.http_client() as c:\n        pass\n"
    )
    assert not http_client_outside_with(source)
