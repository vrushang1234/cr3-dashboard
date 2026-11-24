"""The conventions of `CLAUDE.md` that can be read from the source, as tests (`M7-hardening.md`
11.1, T7.4). Rows 3, 4, 17, 18, 19 and 20 are here; rows 1 and 2 are in `test_time_sources.py` and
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


# `M7-hardening.md` 6.2: every `serial` marker carries its reason letter (T7.13 wrote them and moved
# the tests no reason holds for to the parallel pass). A new marker without one is a finding.
SERIAL_FINDINGS: dict[str, tuple[int, str]] = {}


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


# ------------------------------ row 19: a test rig's `uvicorn.Config(` passes `ws_max_size`
# The product's web server takes no WebSocket frame longer than `WS_MAX_FRAME_BYTES` (ruling
# 191(c)); a rig that leaves the setting at uvicorn's default of 16 MiB tests another server.


def uvicorn_config_without_ws_max_size(source: str) -> list[tuple[int, str]]:
    """Calls of `uvicorn.Config(...)` (or a bare `Config(...)` of `from uvicorn import Config`)
    that do not pass `ws_max_size`."""
    tree = ast.parse(source)
    lines = source.splitlines()
    bare = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "uvicorn"
        and any(a.name == "Config" for a in n.names)
        for n in ast.walk(tree)
    )
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        is_config = name == "uvicorn.Config" or (bare and name == "Config")
        if is_config and not any(k.arg == "ws_max_size" for k in node.keywords):
            found.append((node.lineno, lines[node.lineno - 1].strip()))
    return found


WS_MAX_SIZE_PINNED: dict[str, tuple[int, str]] = {}
WS_MAX_SIZE_FINDINGS: dict[str, tuple[int, str]] = {}


def test_row19_places_are_pinned_or_findings() -> None:
    found = scan(("tests",), uvicorn_config_without_ws_max_size)
    assert_pinned_or_finding(found, WS_MAX_SIZE_PINNED, WS_MAX_SIZE_FINDINGS)


@pytest.mark.xfail(
    bool(WS_MAX_SIZE_FINDINGS), strict=True, reason="findings: see WS_MAX_SIZE_FINDINGS"
)
def test_row19_every_uvicorn_config_passes_ws_max_size() -> None:
    assert_no_findings(scan(("tests",), uvicorn_config_without_ws_max_size), WS_MAX_SIZE_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        'server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))\n',
        "c = uvicorn.Config(\n    app,\n    ws_ping_interval=None,\n)\n",
        "from uvicorn import Config\nc = Config(app)\n",
    ],
)
def test_row19_checker_finds_each_form(source: str) -> None:
    assert uvicorn_config_without_ws_max_size(source), source


def test_row19_checker_allows_the_setting_and_other_configs() -> None:
    source = (
        "c = uvicorn.Config(app, ws_max_size=WS_MAX_FRAME_BYTES)\n"
        "d = SomethingElse.Config(app)\n"
        "e = Config(app)\n"
    )
    assert not uvicorn_config_without_ws_max_size(source)


# --------------- row 20: no port is picked by binding port 0 and closing the socket again
# `bind(("127.0.0.1", 0))`, read the number, `close()`: in the time before the child binds it any
# other test process can be handed the same number (ruling 199(c)). A port that another process
# is to bind, or that must stay closed, comes from `tests/portutil.py` (`free_port`).
#
# The rule, exact enough to leave the listeners that are kept alone: in one function (or the
# module), a socket `v` is bound to port 0 (`v.bind((host, 0))`) and is closed there (`v.close()`
# or `with ... as v`), and is neither listened on (`v.listen(...)`: a blocker or a server that
# holds the port while it is used) nor handed on (returned, yielded, stored in an attribute, a
# subscript or a list). `tests/portutil.py` itself is the one place that binds and releases.

PORTUTIL = "tests/portutil.py"


def _binds_port_0(call: ast.Call) -> str | None:
    """The receiver's text if `call` is `<v>.bind((<host>, 0))`."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "bind" and len(call.args) == 1):
        return None
    address = call.args[0]
    if not (isinstance(address, ast.Tuple) and len(address.elts) == 2):
        return None
    port = address.elts[1]
    if isinstance(port, ast.Constant) and port.value == 0:
        return ast.unparse(func.value)
    return None


def _is_or_holds(value: ast.expr, key: str) -> bool:
    """`value` is the socket itself or a tuple or list that holds it (not `key.getsockname()`)."""
    if ast.unparse(value) == key:
        return True
    if isinstance(value, (ast.Tuple, ast.List)):
        return any(_is_or_holds(e, key) for e in value.elts)
    return False


def _handed_on(scope: ast.AST, key: str) -> bool:
    for node in ast.walk(scope):
        if (
            isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom))
            and node.value is not None
            and _is_or_holds(node.value, key)
        ):
            return True
        if (
            isinstance(node, ast.Assign)
            and ast.unparse(node.value) == key
            and any(isinstance(t, (ast.Attribute, ast.Subscript)) for t in node.targets)
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("append", "add", "enter_context", "callback")
            and any(ast.unparse(a) == key for a in node.args)
        ):
            return True
    return False


def port_picked_then_closed(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    lines = source.splitlines()
    scopes: list[ast.AST] = [
        n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    scopes.append(tree)
    found: dict[int, str] = {}
    for scope in scopes:
        for node in ast.walk(scope):
            if not isinstance(node, ast.Call):
                continue
            key = _binds_port_0(node)
            if key is None or ("." in key.replace("self.", "", 1) and key.startswith("self.")):
                continue
            if key.startswith("self."):
                continue  # stored on an object that lives on
            closed = any(
                (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr == "close"
                    and ast.unparse(n.func.value) == key
                )
                or (
                    isinstance(n, (ast.With, ast.AsyncWith))
                    and any(
                        i.optional_vars is not None and ast.unparse(i.optional_vars) == key
                        for i in n.items
                    )
                )
                for n in ast.walk(scope)
            )
            listened = any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "listen"
                and ast.unparse(n.func.value) == key
                for n in ast.walk(scope)
            )
            if closed and not listened and not _handed_on(scope, key):
                found[node.lineno] = lines[node.lineno - 1].strip()
    return sorted(found.items())


def _row20_scan() -> Counter[str]:
    found = scan(("tests",), port_picked_then_closed)
    return Counter({p: n for p, n in found.items() if not p.startswith(PORTUTIL)})


PORT_PICK_PINNED: dict[str, tuple[int, str]] = {}
PORT_PICK_FINDINGS: dict[str, tuple[int, str]] = {}


def test_row20_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(_row20_scan(), PORT_PICK_PINNED, PORT_PICK_FINDINGS)


@pytest.mark.xfail(bool(PORT_PICK_FINDINGS), strict=True, reason="findings: see PORT_PICK_FINDINGS")
def test_row20_no_port_is_picked_by_bind_and_close() -> None:
    assert_no_findings(_row20_scan(), PORT_PICK_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        'def f():\n    with socket.socket() as probe:\n        probe.bind(("127.0.0.1", 0))\n        return probe.getsockname()[1]\n',
        'def f():\n    s = socket.socket()\n    s.bind(("127.0.0.1", 0))\n    port = s.getsockname()[1]\n    s.close()\n    return port\n',
        'def f():\n    s = socket.socket()\n    try:\n        s.bind(("", 0))\n        return s.getsockname()[1]\n    finally:\n        s.close()\n',
        'probe = socket.socket()\nprobe.bind(("127.0.0.1", 0))\nprobe.close()\n',
    ],
)
def test_row20_checker_finds_each_form(source: str) -> None:
    assert port_picked_then_closed(source), source


def test_row20_checker_leaves_the_kept_listeners_alone() -> None:
    source = (
        'def blocker():\n    b = socket.socket()\n    b.bind(("127.0.0.1", 0))\n    b.listen(1)\n'
        "    try:\n        use(b.getsockname()[1])\n    finally:\n        b.close()\n"
        'def listener():\n    s = socket.socket()\n    s.bind(("127.0.0.1", 0))\n    return s\n'
        'class Peer:\n    def __init__(self):\n        self.sock = socket.socket()\n        self.sock.bind(("127.0.0.1", 0))\n'
        'def fixture(request):\n    s = socket.socket()\n    s.bind(("127.0.0.1", 0))\n    request.addfinalizer(s.close)\n    return 1\n'
    )
    assert not port_picked_then_closed(source)
