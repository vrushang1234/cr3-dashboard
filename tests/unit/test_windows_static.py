"""Known Windows risks, read from the source (`M7-hardening.md` 11.1, T7.4, rows 5 to 16).

Nothing since the `phase-2` tag has run on Windows. These are `ast` and plain-text checks that need
no Windows. Rows 1 to 4 and 17 are in `test_time_sources.py`, `test_timed_waits.py` and
`test_conventions.py`, whose module text describes the common shape: a checker, `PINNED` (allowed
exceptions, each with its reason), `FINDINGS` (places that break the rule, not yet ruled on),
`..._are_pinned_or_findings` (green while the lists are exact, fails the day a place appears or a
listed one is corrected) and a strict expected failure `..._has_no_findings` that fails the gate when
the last finding is fixed, which is when T7.12 removes it.

"A branch taken only off Windows" (rows 5, 6, 8, 16) is found from the tests of the code itself: the
body of `if sys.platform != "win32":` / `if os.name == "posix":` / `if not _WINDOWS:`, the `else` of
`if _WINDOWS:` (also `sys.platform == "win32"`, `os.name == "nt"`), and the rest of a block after
`if <windows>: return/raise`. A function that is only called from such a branch is pinned instead,
by name, with the call named in its reason.
"""

# ruff: noqa: E501  (long pinned texts and planted sources are kept on one line)

from __future__ import annotations

import ast
import re
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.unit.test_conventions import assert_no_findings, assert_pinned_or_finding, scan

ROOT = Path(__file__).resolve().parents[2]
PRODUCT = ("backend", "scripts")
Pin = dict[str, tuple[int, str]]

# ----------------------------------------------------------------------------- platform branches

_WINDOWS_NAMES = {"_WINDOWS", "WINDOWS", "IS_WINDOWS", "_IS_WINDOWS"}


def _flip(kind: str | None) -> str | None:
    return {"windows": "posix", "posix": "windows"}.get(kind or "")


def _classify(test: ast.expr) -> str | None:
    """ "windows" when `test` is true only on Windows, "posix" when true only off Windows."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _flip(_classify(test.operand))
    if isinstance(test, ast.Name | ast.Attribute):
        tail = test.id if isinstance(test, ast.Name) else test.attr
        return "windows" if tail in _WINDOWS_NAMES else None
    if (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Attribute)
        and test.func.attr == "startswith"
        and ast.unparse(test.func.value) == "sys.platform"
        and test.args
        and isinstance(test.args[0], ast.Constant)
        and str(test.args[0].value).startswith("win")
    ):
        return "windows"
    if isinstance(test, ast.BoolOp):
        kinds = [_classify(v) for v in test.values]
        if isinstance(test.op, ast.And) and "posix" in kinds:
            return "posix"
        if isinstance(test.op, ast.Or) and all(k == "windows" for k in kinds):
            return "windows"
        return None
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, op, right = ast.unparse(test.left), test.ops[0], test.comparators[0]
        if not (isinstance(right, ast.Constant) and isinstance(right.value, str)):
            return None
        equal = isinstance(op, ast.Eq)
        if not equal and not isinstance(op, ast.NotEq):
            return None
        if left == "sys.platform":
            kind = "windows" if right.value.startswith("win") else "posix"
        elif left == "os.name":
            kind = "windows" if right.value == "nt" else "posix"
        else:
            return None
        if kind == "posix" and right.value not in ("posix", "linux", "darwin"):
            return None
        return kind if equal else _flip(kind)
    return None


def _terminal(body: list[ast.stmt]) -> bool:
    """The block always ends in `return` or `raise` (also a `try` whose body and handlers do)."""
    if not body:
        return False
    last = body[-1]
    if isinstance(last, ast.Try):
        return _terminal(last.body) and all(_terminal(h.body) for h in last.handlers)
    if isinstance(last, ast.With | ast.AsyncWith):
        return _terminal(last.body)
    return isinstance(last, ast.Return | ast.Raise)


def walk_platform(tree: ast.AST) -> Iterator[tuple[ast.AST, str | None, str]]:
    """Every node with the platform its branch is known to run on (None: any) and its scope."""

    def block(
        stmts: list[ast.stmt], plat: str | None, qual: str
    ) -> Iterator[tuple[ast.AST, str | None, str]]:
        for stmt in stmts:
            yield from node(stmt, plat, qual)
            if isinstance(stmt, ast.If) and not stmt.orelse and _terminal(stmt.body):
                kind = _classify(stmt.test)
                if kind is not None:
                    plat = _flip(kind)  # the rest of this block runs only on the other side

    def node(n: ast.AST, plat: str | None, qual: str) -> Iterator[tuple[ast.AST, str | None, str]]:
        yield n, plat, qual
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            qual = n.name if qual == "<module>" else f"{qual}.{n.name}"
        if isinstance(n, ast.If | ast.IfExp):
            kind = _classify(n.test)
            yield from node(n.test, plat, qual)
            body = n.body if isinstance(n.body, list) else [n.body]
            orelse = n.orelse if isinstance(n.orelse, list) else [n.orelse]
            body_plat = "posix" if kind == "posix" else "windows" if kind == "windows" else plat
            else_plat = "windows" if kind == "posix" else "posix" if kind == "windows" else plat
            for part, part_plat in ((body, body_plat), (orelse, else_plat)):
                if isinstance(n, ast.If):
                    yield from block(part, part_plat, qual)
                else:
                    for item in part:
                        yield from node(item, part_plat, qual)
            return
        for _field, value in ast.iter_fields(n):
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                yield from block(value, plat, qual)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        yield from node(item, plat, qual)
            elif isinstance(value, ast.AST):
                yield from node(value, plat, qual)

    yield from node(tree, None, "<module>")


def platform_hits(source: str, wanted) -> list[tuple[int, str]]:  # type: ignore[no-untyped-def]
    """`(line, scope)` of every node `wanted(node, plat)` accepts."""
    return [
        (n.lineno, qual)
        for n, plat, qual in walk_platform(ast.parse(source))
        if hasattr(n, "lineno") and wanted(n, plat)
    ]


# --------------------------------------------------------------------------------------- row 5

_POSIX_CALLS = {"os.kill", "os.fork", "os.getpgid", "os.killpg"}
_POSIX_SIGNALS = {"SIGKILL", "SIGSTOP", "SIGCONT", "SIGHUP"}


def _posix_only_use(n: ast.AST, plat: str | None) -> bool:
    if plat == "posix":
        return False
    if isinstance(n, ast.Call):
        return ast.unparse(n.func) in _POSIX_CALLS
    if isinstance(n, ast.Attribute):
        return n.attr in _POSIX_SIGNALS and ast.unparse(n.value) == "signal"
    if isinstance(n, ast.ImportFrom) and n.module == "signal":
        return any(a.name in _POSIX_SIGNALS for a in n.names)
    return False


def posix_only_calls(source: str) -> list[tuple[int, str]]:
    return platform_hits(source, _posix_only_use)


POSIX_CALL_PINNED: Pin = {
    "backend/core/platform_support.py::_posix_stop_or_continue": (
        3,
        (
            "`suspend_process` calls it only after its Windows branch has returned (NtSuspendProcess); "
            "`signal.SIGSTOP`, `signal.SIGCONT` and `os.kill` are the POSIX way to freeze a process"
        ),
    ),
}
POSIX_CALL_FINDINGS: Pin = {}


def test_row5_posix_only_calls_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(
        scan(PRODUCT, posix_only_calls), POSIX_CALL_PINNED, POSIX_CALL_FINDINGS
    )


def test_row5_has_no_findings() -> None:
    assert_no_findings(scan(PRODUCT, posix_only_calls), POSIX_CALL_PINNED)


def test_row5_pinned_function_is_called_only_off_windows() -> None:
    """The reason of the pin: `_posix_stop_or_continue` is reached only on the non-Windows side."""
    tree = ast.parse((ROOT / "backend/core/platform_support.py").read_text(encoding="utf-8"))
    calls = [
        (plat, qual)
        for n, plat, qual in walk_platform(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "_posix_stop_or_continue"
    ]
    assert calls, "the pinned function is no longer called"
    assert all(plat == "posix" for plat, _ in calls), calls


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.kill(pid, 0)\n",
        "import os\ndef f():\n    os.killpg(1, 9)\n",
        "import os\nx = os.fork()\n",
        "import signal\nsignal.signal(signal.SIGHUP, h)\n",
        "import signal\nx = signal.SIGKILL\n",
        "from signal import SIGSTOP\n",
        "import sys, os\nif sys.platform == 'win32':\n    os.kill(1, 0)\n",
        "import sys, os\nif sys.platform != 'win32':\n    pass\nelse:\n    os.kill(1, 0)\n",
    ],
)
def test_row5_checker_finds_each_form(source: str) -> None:
    assert posix_only_calls(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import sys, os\nif sys.platform != 'win32':\n    os.kill(1, 0)\n",
        "import os\nif os.name == 'posix':\n    os.kill(1, 0)\n",
        "import os\nif os.name == 'nt':\n    pass\nelse:\n    os.kill(1, 0)\n",
        "import os\n_WINDOWS = True\nif _WINDOWS:\n    pass\nelse:\n    os.kill(1, 0)\n",
        "import os\nif not _WINDOWS:\n    os.kill(1, 0)\n",
        "import os, sys\ndef f():\n    if sys.platform == 'win32':\n        return 1\n    os.kill(1, 0)\n",
        "import os\nx = os.kill if not IS_WINDOWS else None\n",
        "import signal\nNAMES = ['SIGHUP']\nx = getattr(signal, 'SIGHUP', None)\n",
    ],
)
def test_row5_checker_allows_a_branch_taken_only_off_windows(source: str) -> None:
    assert not posix_only_calls(source), source


# --------------------------------------------------------------------------------------- row 6

_POSIX_MODULES = {"fcntl", "pty", "termios", "resource", "pwd", "grp"}
_POSIX_METHODS = {"add_signal_handler", "add_reader", "add_writer"}


def _posix_only_module_use(n: ast.AST, plat: str | None) -> bool:
    if plat == "posix":
        return False
    if isinstance(n, ast.Import):
        return any(a.name.split(".")[0] in _POSIX_MODULES for a in n.names)
    if isinstance(n, ast.ImportFrom):
        root = (n.module or "").split(".")[0]
        return root in _POSIX_MODULES or (
            root == "socket" and any(a.name == "AF_UNIX" for a in n.names)
        )
    if isinstance(n, ast.Attribute):
        return n.attr == "AF_UNIX" and ast.unparse(n.value) == "socket"
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
        return n.func.attr in _POSIX_METHODS
    return False


def posix_only_modules(source: str) -> list[tuple[int, str]]:
    return platform_hits(source, _posix_only_module_use)


MODULE_PINNED: Pin = {}
MODULE_FINDINGS: Pin = {}


def test_row6_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(scan(PRODUCT, posix_only_modules), MODULE_PINNED, MODULE_FINDINGS)


def test_row6_has_no_findings() -> None:
    assert_no_findings(scan(PRODUCT, posix_only_modules), MODULE_PINNED)


def test_row6_the_one_branch_of_the_core_is_seen_as_off_windows() -> None:
    """`platform_support` imports `fcntl` in the `else` of `if _WINDOWS:`: the checker must
    understand that branch (else the row would pass with an empty scan)."""
    tree = ast.parse((ROOT / "backend/core/platform_support.py").read_text(encoding="utf-8"))
    imports = [
        (a.name, plat)
        for n, plat, _ in walk_platform(tree)
        if isinstance(n, ast.Import)
        for a in n.names
        if a.name in ("fcntl", "msvcrt")
    ]
    assert imports == [("msvcrt", "windows"), ("fcntl", "posix")], imports


@pytest.mark.parametrize(
    "source",
    [
        "import fcntl\n",
        "import pty, os\n",
        "from termios import tcgetattr\n",
        "import resource\n",
        "from pwd import getpwnam\n",
        "import grp\n",
        "import socket\ns = socket.socket(socket.AF_UNIX)\n",
        "from socket import AF_UNIX\n",
        "def f(loop):\n    loop.add_signal_handler(2, g)\n",
        "def f(loop):\n    loop.add_reader(3, g)\n",
        "import sys\nif sys.platform == 'win32':\n    import fcntl\n",
    ],
)
def test_row6_checker_finds_each_form(source: str) -> None:
    assert posix_only_modules(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import sys\nif sys.platform != 'win32':\n    import fcntl\n",
        "_WINDOWS = 1\nif _WINDOWS:\n    import msvcrt\nelse:\n    import fcntl\n",
        "import sys\nif sys.platform != 'win32':\n    def f(loop):\n        loop.add_signal_handler(2, g)\n",
        "import socket\nx = socket.AF_INET\n",
    ],
)
def test_row6_checker_allows_a_branch_taken_only_off_windows(source: str) -> None:
    assert not posix_only_modules(source), source


# --------------------------------------------------------------------------------------- row 7


def _renames(n: ast.AST, _plat: str | None) -> bool:
    return (
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("rename", "renames")
    )


def renames(source: str) -> list[tuple[int, str]]:
    lines = source.splitlines()
    return [(n, lines[n - 1].strip()) for n, _ in platform_hits(source, _renames)]


RENAME_PINNED: Pin = {}
RENAME_FINDINGS: Pin = {}


def test_row7_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(scan(PRODUCT, renames), RENAME_PINNED, RENAME_FINDINGS)


def test_row7_has_no_findings() -> None:
    assert_no_findings(scan(PRODUCT, renames), RENAME_PINNED)


@pytest.mark.parametrize(
    "line", ["os.rename(a, b)", "path.rename(other)", "Path(a).rename(b)", "os.renames(a, b)"]
)
def test_row7_checker_finds_each_form(line: str) -> None:
    assert renames(f"def f():\n    {line}\n"), line


@pytest.mark.parametrize("line", ["os.replace(a, b)", "path.replace(b)", "s.replace('a', 'b')"])
def test_row7_checker_allows_replace(line: str) -> None:
    assert not renames(f"def f():\n    {line}\n"), line


# --------------------------------------------------------------------------------------- row 8


def _reuse_addr(n: ast.AST, plat: str | None) -> bool:
    return plat != "posix" and isinstance(n, ast.Attribute) and n.attr == "SO_REUSEADDR"


def reuse_address(source: str) -> list[tuple[int, str]]:
    return platform_hits(source, _reuse_addr)


REUSE_PINNED: Pin = {}
REUSE_FINDINGS: Pin = {}


def test_row8_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(scan(("backend",), reuse_address), REUSE_PINNED, REUSE_FINDINGS)


def test_row8_has_no_findings() -> None:
    assert_no_findings(scan(("backend",), reuse_address), REUSE_PINNED)


def test_row8_the_three_sites_exist_and_are_guarded() -> None:
    """Without this, an empty scan would pass: the three known uses are seen, all off Windows."""
    seen = {}
    for rel in ("backend/tools/_common.py", "backend/api/__main__.py", "backend/sim/server.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        seen[rel] = [
            plat
            for n, plat, _ in walk_platform(tree)
            if isinstance(n, ast.Attribute) and n.attr == "SO_REUSEADDR"
        ]
    assert seen == {rel: ["posix"] for rel in seen}, seen


@pytest.mark.parametrize(
    "source",
    [
        "import socket\ns.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n",
        "import socket, sys\nif sys.platform == 'win32':\n    s.setsockopt(1, socket.SO_REUSEADDR, 1)\n",
    ],
)
def test_row8_checker_finds_each_form(source: str) -> None:
    assert reuse_address(source), source


def test_row8_checker_allows_the_guarded_form() -> None:
    source = "import socket, sys\nif sys.platform != 'win32':\n    s.setsockopt(1, socket.SO_REUSEADDR, 1)\n"
    assert not reuse_address(source)


# --------------------------------------------------------------------------------------- row 9

_POSIX_PATHS = ("/tmp", "/dev/", "/proc/", "~/")


def _docstrings(tree: ast.AST) -> set[int]:
    return {
        id(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
    }


_REGEX_CALLS = {
    "match",
    "search",
    "fullmatch",
    "sub",
    "subn",
    "split",
    "findall",
    "finditer",
    "compile",
}


def _in_regex(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """The literal is (part of) an argument of an `re` call, or the value of a `*PATTERN*`/`*_RE`
    name."""
    current: ast.AST | None = node
    while current is not None and not isinstance(current, ast.stmt):
        current = parents.get(current)
        if isinstance(current, ast.Call):
            func = current.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _REGEX_CALLS:
                return True
    if isinstance(current, ast.Assign | ast.AnnAssign):
        targets = current.targets if isinstance(current, ast.Assign) else [current.target]
        return any(
            isinstance(t, ast.Name) and re.search(r"PATTERN|REGEX|(^|_)RE($|_)", t.id)
            for t in targets
        )
    return False


def literal_paths(source: str) -> list[tuple[int, str]]:
    """String literals that begin `/tmp`, `/dev/`, `/proc/`, `~/` (unless off Windows) or contain
    a backslash (unless the branch is Windows-only). Docstrings and bare strings are skipped."""
    tree = ast.parse(source)
    lines = source.splitlines()
    skip = _docstrings(tree)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    found: list[tuple[int, str]] = []
    for n, plat, _ in walk_platform(tree):
        if not (isinstance(n, ast.Constant) and isinstance(n.value, str)) or id(n) in skip:
            continue
        value = n.value
        posix_path = value.startswith(_POSIX_PATHS) and plat != "posix"
        # A backslash alone ("/" or "\\" tested for in a name), or in a regular expression, is not a path.
        backslash = (
            "\\" in value
            and plat != "windows"
            and (value.strip("\\/") != "" or isinstance(parents.get(n), ast.JoinedStr))
            and not _in_regex(n, parents)
        )
        if posix_path or backslash:
            found.append((n.lineno, lines[n.lineno - 1].strip()))
    return found


_TEXT_ABOUT_BAT = (
    "text for the operator that names the Windows wrapper `scripts\\<name>.bat`; not a path used"
)
_LINUX_ONLY_READER = (
    "read only on Linux: the function returns None first unless sys.platform starts with linux"
)
_PLUGIN_TEXT = (
    "the source text of the pytest plugin the tool writes to a temporary folder; its backslashes "
    "are the line continuation and escapes of that text, not a path"
)
PATH_PINNED: Pin = {
    'backend/tools/_robots.py::say("Fix config.yaml (or run scripts\\\\setup.bat), then try again.")': (
        1,
        _TEXT_ABOUT_BAT,
    ),
    'backend/tools/characterise.py::say("Fix config.yaml (or run scripts\\\\setup.bat), then try again.")': (
        1,
        _TEXT_ABOUT_BAT,
    ),
    'backend/tools/setup.py::"Run scripts\\\\setup.bat (or scripts/setup.sh), which uses the system\'s Python.",': (
        1,
        _TEXT_ABOUT_BAT,
    ),
    'backend/tools/start.py::say("Run scripts\\\\setup.bat first.")': (1, _TEXT_ABOUT_BAT),
    'backend/tools/start.py::"The user interface is missing or out of date. "': (
        1,
        _TEXT_ABOUT_BAT,
    ),
    'backend/tools/setup.py::"import sys\\n"': (
        1,
        "source text run by the child interpreter; its only backslash is the `\\n` of a `print`",
    ),
    # The Linux readers of the process figures (M7 12.2), in the platform module since T7.6b: each
    # function returns None at once unless `sys.platform` starts with "linux" (an early return, which
    # the branch recognition of this rule does not follow).
    'backend/core/platform_support.py::with Path("/proc/self/status").open(encoding="utf-8") as handle:': (
        1,
        _LINUX_ONLY_READER,
    ),
    'backend/core/platform_support.py::return max(sum(1 for _ in Path("/proc/self/fd").iterdir()) - 1, 0)': (
        1,
        _LINUX_ONLY_READER,
    ),
    'backend/core/platform_support.py::_log.debug("/proc/self/status could not be read: %r", error)': (
        1,
        "a log text that names the file the Linux reader could not read; not a path used",
    ),
    'backend/core/platform_support.py::_log.debug("/proc/self/fd could not be listed: %r", error)': (
        1,
        "a log text that names the folder the Linux reader could not list; not a path used",
    ),
    # The bench report tool (M7 11.2).
    'scripts/pc_tests.py::for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():': (
        1,
        "inside `other_os_facts`, which the tool calls only off Windows (Windows has `windows_facts`)",
    ),
    'scripts/pc_tests.py::path = r"SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"': (
        1,
        "a Windows registry key read with `winreg` on Windows only; not a file path",
    ),
    'scripts/pc_tests.py::PLUGIN_SOURCE = """\\': (
        1,
        _PLUGIN_TEXT,
    ),
}
PATH_FINDINGS: Pin = {}


def test_row9_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(scan(PRODUCT, literal_paths), PATH_PINNED, PATH_FINDINGS)


def test_row9_has_no_findings() -> None:
    assert_no_findings(scan(PRODUCT, literal_paths), PATH_PINNED)


@pytest.mark.parametrize(
    "line",
    [
        'p = "/tmp/x"',
        'p = "/dev/null"',
        'p = Path("/proc/cpuinfo")',
        'p = "~/data"',
        'p = "C:\\\\data\\\\x"',
        'p = f"{a}\\\\{b}"',
    ],
)
def test_row9_checker_finds_each_form(line: str) -> None:
    assert literal_paths(f"def f():\n    {line}\n"), line


@pytest.mark.parametrize(
    "source",
    [
        "def f():\n    '''the /tmp folder'''\n    return 1\n",
        "import sys\nif sys.platform != 'win32':\n    p = '/proc/cpuinfo'\n",
        "import sys\nif sys.platform == 'win32':\n    p = 'C:\\\\x'\n",
        "p = 'data/x.csv'\nq = 'a\\nb'\n",
    ],
)
def test_row9_checker_allows_text_and_branches(source: str) -> None:
    assert not literal_paths(source), source


# -------------------------------------------------------------------------------------- row 10

_FORBIDDEN_NAME_CHARS = set('<>:"/\\|?*')
RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_PATH_CALLS = {
    "with_name",
    "with_suffix",
    "joinpath",
    "open",
    "writestr",
    "replace",
    "Path",
    "mkdir",
}


def _string_constants(tree: ast.AST) -> dict[str, str]:
    out: dict[str, str] = {}
    for n in ast.walk(tree):
        target = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1:
            target = n.targets[0]
        elif isinstance(n, ast.AnnAssign):
            target = n.target
        if (
            isinstance(target, ast.Name)
            and isinstance(getattr(n, "value", None), ast.Constant)
            and isinstance(n.value.value, str)  # type: ignore[union-attr]
        ):
            out[target.id] = n.value.value  # type: ignore[union-attr]
    return out


def _unsafe_format(fmt: str) -> bool:
    return bool(set(fmt) & _FORBIDDEN_NAME_CHARS) or any(ord(c) < 32 for c in fmt)


def time_in_file_names(source: str) -> list[tuple[int, str]]:
    """A `strftime` whose format has a character Windows forbids in a file name (`:` in the
    ISO form) and whose result reaches a file name: an f-string that ends in an extension or is
    handed to a path call or to `/`, with the stamp inline or through a variable."""
    tree = ast.parse(source)
    constants = _string_constants(tree)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    found: list[tuple[int, str]] = []

    def unsafe_call(c: ast.AST) -> bool:
        if not (
            isinstance(c, ast.Call)
            and isinstance(c.func, ast.Attribute)
            and c.func.attr == "strftime"
        ):
            return False
        fmt = c.args[0] if c.args else None
        if isinstance(fmt, ast.Name):
            return _unsafe_format(constants.get(fmt.id, ""))
        return (
            isinstance(fmt, ast.Constant)
            and isinstance(fmt.value, str)
            and _unsafe_format(fmt.value)
        )

    def name_like(js: ast.JoinedStr) -> bool:
        parent = parents.get(js)
        last = js.values[-1] if js.values else None
        if isinstance(last, ast.Constant) and re.search(r"\.[A-Za-z0-9]{1,8}$", str(last.value)):
            return True
        if isinstance(parent, ast.Call):
            func = parent.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            return name in _PATH_CALLS
        return (
            isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Div) and parent.right is js
        )

    for function in [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.Module)
    ]:
        tainted = {
            t.id
            for n in ast.walk(function)
            if isinstance(n, ast.Assign) and unsafe_call(n.value)
            for t in n.targets
            if isinstance(t, ast.Name)
        }
        for js in [n for n in ast.walk(function) if isinstance(n, ast.JoinedStr)]:
            used = any(
                (isinstance(sub, ast.Name) and sub.id in tainted) or unsafe_call(sub)
                for part in js.values
                if isinstance(part, ast.FormattedValue)
                for sub in ast.walk(part.value)
            )
            if used and name_like(js):
                found.append((js.lineno, f"line {js.lineno}"))
    return sorted(set(found))


def bare_robot_id_names(source: str) -> list[tuple[int, str]]:
    """An f-string that is a robot id and an extension and nothing else (`f"{robot_id}.json"`):
    for the id `nul` that is the reserved name `nul.json`."""
    lines = source.splitlines()
    found: list[tuple[int, str]] = []
    for n in ast.walk(ast.parse(source)):
        if (
            isinstance(n, ast.JoinedStr)
            and len(n.values) == 2
            and isinstance(n.values[0], ast.FormattedValue)
            and ast.unparse(n.values[0].value) in ("robot_id", "self._robot_id")
            and isinstance(n.values[1], ast.Constant)
            and re.fullmatch(r"\.[A-Za-z0-9.]{1,12}", str(n.values[1].value))
        ):
            found.append((n.lineno, lines[n.lineno - 1].strip()))
    return found


def _robot_id_pattern() -> str:
    tree = ast.parse((ROOT / "backend/core/config.py").read_text(encoding="utf-8"))
    return _string_constants(tree)["_ID_PATTERN"]


def reserved_ids_accepted(pattern: str) -> list[str]:
    return sorted(name.lower() for name in RESERVED_NAMES if re.fullmatch(pattern, name.lower()))


def row10_stamps() -> Counter[str]:
    return scan(PRODUCT, time_in_file_names, key="file")


def row10_robot_ids() -> Counter[str]:
    """The id pattern, when it admits a reserved name, and every bare `{robot_id}.<ext>` name."""
    found: Counter[str] = Counter()
    if reserved_ids_accepted(_robot_id_pattern()):
        found["backend/core/config.py::_ID_PATTERN"] += 1
        found.update(scan(("backend",), bare_robot_id_names))
    return found


STAMP_PINNED: Pin = {}
STAMP_FINDINGS: Pin = {}
ROBOT_ID_PINNED: Pin = {}
_ID_WHY = (
    "finding: `_ID_PATTERN` (`^[a-z][a-z0-9_-]{0,31}$`) accepts the reserved Windows names `aux`, "
    "`con`, `nul`, `prn`, `com1` to `com9`, `lpt1` to `lpt9` as a robot id"
)
_BARE_WHY = "finding: the file is named by the robot id and an extension alone; with a reserved id it cannot be created on Windows"
ROBOT_ID_FINDINGS: Pin = {
    "backend/core/config.py::_ID_PATTERN": (1, _ID_WHY),
    'backend/core/calibration.py::return Path(data_dir) / "state" / "motion-calibration" / f"{robot_id}.json"': (
        1,
        _BARE_WHY,
    ),
    'backend/core/end_effector.py::return directory / f"{robot_id}.json"': (1, _BARE_WHY),
    'backend/core/motion_records.py::return folder / f"{robot_id}.jsonl"': (1, _BARE_WHY),
}


def test_row10_no_stamp_with_a_forbidden_character_reaches_a_file_name() -> None:
    assert_pinned_or_finding(row10_stamps(), STAMP_PINNED, STAMP_FINDINGS)


def test_row10_every_file_name_stamp_format_is_safe() -> None:
    """The `_STAMP_FORMAT` constants (the ones file names are built from) are free of `:`."""
    checked = 0
    for rel in [f for prefix in PRODUCT for f in _tracked(prefix, ".py")]:
        for name, value in _string_constants(
            ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        ).items():
            if name.endswith("_STAMP_FORMAT"):
                checked += 1
                assert not _unsafe_format(value), (rel, name, value)
    assert checked >= 5, checked


def test_row10_robot_id_names_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(row10_robot_ids(), ROBOT_ID_PINNED, ROBOT_ID_FINDINGS)


@pytest.mark.xfail(
    bool(ROBOT_ID_FINDINGS), strict=True, reason="findings: see ROBOT_ID_FINDINGS (T7.12)"
)
def test_row10_has_no_findings() -> None:
    assert_no_findings(row10_robot_ids(), ROBOT_ID_PINNED)


def test_row10_a_robot_id_is_never_a_forbidden_character_or_a_trailing_dot() -> None:
    pattern = _robot_id_pattern()
    for char in _FORBIDDEN_NAME_CHARS | {" ", "."}:
        assert re.fullmatch(pattern, f"a{char}") is None, char
        assert re.fullmatch(pattern, f"a{char}b") is None, char


def test_row10_checker_finds_a_stamp_with_colons_in_a_file_name() -> None:
    source = (
        "def f(d, moment):\n"
        "    stamp = moment.strftime('%Y-%m-%dT%H:%M:%SZ')\n"
        "    return d / f'rec-{stamp}.csv'\n"
    )
    assert time_in_file_names(source)
    inline = "def f(d, m):\n    return d.with_name(f\"x-{m.strftime('%H:%M')}\")\n"
    assert time_in_file_names(inline)
    constant = (
        "_F = '%Y-%m-%dT%H:%M:%SZ'\n"
        "def f(d, m):\n    s = m.strftime(_F)\n    return open(f'{s}.json', 'rb')\n"
    )
    assert time_in_file_names(constant)


def test_row10_checker_allows_a_safe_stamp_and_a_text_use() -> None:
    safe = "def f(d, m):\n    return d / f'rec-{m.strftime(\"%Y%m%dT%H%M%SZ\")}.csv'\n"
    assert not time_in_file_names(safe)
    text = "def f(m):\n    s = m.strftime('%Y-%m-%dT%H:%M:%SZ')\n    return f'written on {s}'\n"
    assert not time_in_file_names(text)


def test_row10_checker_finds_a_bare_robot_id_name() -> None:
    assert bare_robot_id_names("def f(d, robot_id):\n    return d / f'{robot_id}.json'\n")
    assert not bare_robot_id_names("def f(d, robot_id):\n    return d / f'{robot_id}-x.json'\n")
    assert not bare_robot_id_names("def f(d, robot_id):\n    return d / f'rec-{robot_id}.csv'\n")


def test_row10_the_reserved_names_are_rejected_by_a_safe_pattern() -> None:
    assert reserved_ids_accepted(r"^[a-z][a-z0-9_-]{0,31}$") == sorted(
        n.lower() for n in RESERVED_NAMES
    )
    assert (
        reserved_ids_accepted(r"^(?!(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$)[a-z][a-z0-9_-]{0,31}$")
        == []
    )


# -------------------------------------------------------------------------------------- row 11


def _tracked(prefix: str, suffix: str = "") -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", prefix], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(name for name in out.splitlines() if name.endswith(suffix))


def checkout_problems(entries: list[tuple[str, str]]) -> list[str]:
    """`entries` are `(git mode, path)`. Case twins, a path over 180 characters, a reserved name
    or a forbidden character in a component, a trailing dot or blank, and a symbolic link."""
    problems: list[str] = []
    twins: dict[str, str] = {}
    for mode, path in entries:
        if mode == "120000":
            problems.append(f"symbolic link: {path}")
        if len(path) > 180:
            problems.append(f"{len(path)} characters: {path}")
        folded = path.lower()
        if folded in twins and twins[folded] != path:
            problems.append(f"differs only in case: {path} and {twins[folded]}")
        twins.setdefault(folded, path)
        for part in path.split("/"):
            if part.split(".")[0].upper() in RESERVED_NAMES:
                problems.append(f"reserved name {part}: {path}")
            if set(part) & _FORBIDDEN_NAME_CHARS or any(ord(c) < 32 for c in part):
                problems.append(f"forbidden character in {part}: {path}")
            if part.endswith((".", " ")):
                problems.append(f"trailing dot or blank in {part!r}: {path}")
    # A folder and a file that differ only in case collide too.
    parents: dict[str, str] = {}
    for _, path in entries:
        head = ""
        for part in path.split("/")[:-1]:
            head = f"{head}/{part}" if head else part
            if parents.setdefault(head.lower(), head) != head:
                problems.append(f"folders differ only in case: {head} and {parents[head.lower()]}")
    return sorted(set(problems))


def _tracked_entries() -> list[tuple[str, str]]:
    out = subprocess.run(
        ["git", "ls-files", "-s"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    entries = []
    for line in out.splitlines():
        meta, path = line.split("\t", 1)
        entries.append((meta.split()[0], path))
    return entries


def test_row11_the_checkout_is_valid_on_windows() -> None:
    entries = _tracked_entries()
    assert len(entries) > 400
    assert checkout_problems(entries) == []


@pytest.mark.parametrize(
    ("entries", "text"),
    [
        ([("100644", "a/Readme.md"), ("100644", "a/README.md")], "differs only in case"),
        ([("100644", "a/B/x.py"), ("100644", "a/b/y.py")], "folders differ only in case"),
        ([("100644", "d/" + "x" * 200)], "characters"),
        ([("100644", "d/aux.py")], "reserved name"),
        ([("100644", "d/NUL")], "reserved name"),
        ([("100644", "d/com1.txt")], "reserved name"),
        ([("100644", "d/a:b.txt")], "forbidden character"),
        ([("100644", "d/a?.txt")], "forbidden character"),
        ([("100644", "d/a.")], "trailing dot"),
        ([("120000", "d/node_modules")], "symbolic link"),
    ],
)
def test_row11_checker_finds_each_problem(entries: list[tuple[str, str]], text: str) -> None:
    assert any(text in p for p in checkout_problems(entries)), checkout_problems(entries)


def test_row11_checker_allows_ordinary_names() -> None:
    assert not checkout_problems(
        [("100644", "backend/core/console.py"), ("100755", "scripts/a.sh")]
    )


# -------------------------------------------------------------------------------------- row 12


def non_ascii_strings(source: str) -> list[tuple[int, str]]:
    """A string literal with a character outside ASCII, in a module that does not make its output
    replace what the console cannot show (`reconfigure(..., errors="replace")`)."""
    if re.search(r"reconfigure\([^)]*errors\s*=\s*[\"']replace", source):
        return []
    lines = source.splitlines()
    return [
        (n.lineno, lines[n.lineno - 1].strip())
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and not n.value.isascii()
    ]


ASCII_PINNED: Pin = {}
ASCII_FINDINGS: Pin = {}


def test_row12_places_are_pinned_or_findings() -> None:
    found = scan(("backend/tools", "scripts"), non_ascii_strings)
    assert_pinned_or_finding(found, ASCII_PINNED, ASCII_FINDINGS)


def test_row12_has_no_findings() -> None:
    assert_no_findings(scan(("backend/tools", "scripts"), non_ascii_strings), ASCII_PINNED)


def test_row12_no_character_outside_ascii_anywhere_in_the_tools_source() -> None:
    """Stricter than the row: comments and docstrings too, so a copied sentence cannot slip in."""
    bad = {}
    for prefix in ("backend/tools", "scripts"):
        for rel in _tracked(prefix, ".py"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            marks = sorted({c for c in text if not c.isascii()})
            if marks:
                bad[rel] = marks
    assert bad == {}


def test_row12_checker_finds_a_non_ascii_text() -> None:
    assert non_ascii_strings("def f():\n    print('caf\u00e9 \u2014 done')\n")
    assert non_ascii_strings("x = '\\u2192'\ny = 'a\u2192b'\n")


def test_row12_checker_allows_ascii_and_a_replacing_console() -> None:
    assert not non_ascii_strings("print('plain text - done')\n")
    assert not non_ascii_strings(
        "import sys\nsys.stdout.reconfigure(errors='replace')\nprint('caf\u00e9')\n"
    )


# -------------------------------------------------------------------------------------- row 13

_BY_NAME = {"npm", "npx", "node", "git"}
_SUBPROCESS_CALLS = {"run", "Popen", "check_output", "check_call", "call"}


def programs_by_name(source: str) -> list[tuple[int, str]]:
    """A `subprocess` call that starts `npm`, `npx`, `node` or `git` by a literal name, or whose
    program is not a literal in a function that never calls `shutil.which` (the tools' runner
    does; a literal name given to the runner is fine, it resolves it)."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []
    for n, _plat, qual in walk_platform(tree):
        if not (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr in _SUBPROCESS_CALLS
            and ast.unparse(n.func.value) == "subprocess"
            and n.args
        ):
            continue
        argv = n.args[0]
        if isinstance(argv, ast.List) and argv.elts and isinstance(argv.elts[0], ast.Constant):
            if argv.elts[0].value in _BY_NAME:
                found.append((n.lineno, qual))
        elif not isinstance(argv, ast.List):
            function = _function_named(tree, qual)
            has_which = function is not None and any(
                isinstance(c, ast.Call) and ast.unparse(c.func) == "shutil.which"
                for c in ast.walk(function)
            )
            if not has_which:
                found.append((n.lineno, qual))
    return found


def _function_named(tree: ast.AST, qual: str) -> ast.AST | None:
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and qual.endswith(n.name):
            return n
    return None


PROGRAM_PINNED: Pin = {
    "backend/tools/start.py::_ChildProcess.__call__": (
        1,
        "the program is always `sys.executable` (see `_child_argv`), a full path, never `npm` or `node`",
    ),
}
PROGRAM_PINNED["backend/core/sim_process.py::SimProcess.start"] = (
    1,
    "the program is `self._command()`, which starts with `sys.executable` (a full path)",
)
PROGRAM_PINNED["scripts/run_tests.py::main"] = (
    1,
    "both commands start with `sys.executable` (a full path), never a program by name",
)
PROGRAM_FINDINGS: Pin = {
    "backend/core/diagnostics.py::_git_commit": (
        1,
        (
            "`subprocess.run([\"git\", ...])` by bare name, outside the tools' runner (the row's scope is "
            "tools/ and scripts/; it is swept here because the rule names `git`); `git.exe` is found by "
            "CreateProcess, so I would rule it allowed and pin it"
        ),
    ),
}


def test_row13_places_are_pinned_or_findings() -> None:
    found = scan(("backend", "scripts"), programs_by_name)
    assert_pinned_or_finding(found, PROGRAM_PINNED, PROGRAM_FINDINGS)


@pytest.mark.xfail(
    bool(PROGRAM_FINDINGS), strict=True, reason="findings: see PROGRAM_FINDINGS (T7.12)"
)
def test_row13_has_no_findings() -> None:
    assert_no_findings(scan(("backend", "scripts"), programs_by_name), PROGRAM_PINNED)


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\ndef f():\n    subprocess.run(['npm', 'ci'])\n",
        "import subprocess\ndef f():\n    subprocess.Popen(['git', 'status'])\n",
        "import subprocess\ndef f():\n    subprocess.check_output(['node', '-v'])\n",
        "import subprocess\ndef f(argv):\n    subprocess.run(argv)\n",
    ],
)
def test_row13_checker_finds_each_form(source: str) -> None:
    assert programs_by_name(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess, shutil\ndef f(argv):\n    p = shutil.which(argv[0])\n    subprocess.run([p, '-v'])\n",
        "import subprocess, shutil\ndef f(argv):\n    p = shutil.which(argv[0])\n    subprocess.run(argv)\n",
        "import subprocess, sys\ndef f():\n    subprocess.run([sys.executable, '-m', 'x'])\n",
        "def f(run):\n    run(['git', 'status'])\n",
    ],
)
def test_row13_checker_allows_a_resolved_program(source: str) -> None:
    assert not programs_by_name(source), source


# -------------------------------------------------------------------------------------- row 14


def text_write_without_newline(source: str) -> list[tuple[int, str]]:
    """A text-mode write (`open(..., "w"/"a"/"x")`, `Path.open`, `write_text`) with no `newline=`."""
    lines = source.splitlines()
    found: list[tuple[int, str]] = []
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        func = n.func
        stated = any(k.arg == "newline" for k in n.keywords)
        bad = False
        if isinstance(func, ast.Attribute) and func.attr == "write_text":
            bad = not stated
        elif (isinstance(func, ast.Name) and func.id == "open") or (
            isinstance(func, ast.Attribute)
            and func.attr == "open"
            and ast.unparse(func.value) not in {"webbrowser", "opener", "os", "io"}
        ):
            position = 1 if isinstance(func, ast.Name) else 0
            mode = next((k.value for k in n.keywords if k.arg == "mode"), None)
            if mode is None and len(n.args) > position:
                mode = n.args[position]
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                writes = any(c in mode.value for c in "wax+")
                bad = writes and "b" not in mode.value and not stated
        if bad:
            found.append((n.lineno, lines[n.lineno - 1].strip()))
    return found


NEWLINE_PINNED: Pin = {}
NEWLINE_FINDINGS: Pin = {}


def test_row14_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(
        scan(("backend",), text_write_without_newline), NEWLINE_PINNED, NEWLINE_FINDINGS
    )


def test_row14_has_no_findings() -> None:
    assert_no_findings(scan(("backend",), text_write_without_newline), NEWLINE_PINNED)


def test_row14_the_known_writers_state_their_line_ending() -> None:
    """Without this an empty scan would pass: the three text writers of the product are seen."""
    expected = {
        "backend/core/recording.py": 'csv_path.open("x", encoding="utf-8", newline="\\n")',
        "backend/tools/_common.py": '(log_dir / "tools.log").open("a", encoding="utf-8", newline="\\n")',
        "backend/tools/characterise.py": 'newline="\\n")',
    }
    for rel, text in expected.items():
        assert text in (ROOT / rel).read_text(encoding="utf-8"), rel


@pytest.mark.parametrize(
    "line",
    [
        "open('a.csv', 'w', encoding='utf-8')",
        "open('a.csv', mode='a', encoding='utf-8')",
        "Path('a').open('x', encoding='utf-8')",
        "Path('a').write_text('x', encoding='utf-8')",
        "open('a.csv', 'w+', encoding='utf-8')",
    ],
)
def test_row14_checker_finds_each_form(line: str) -> None:
    assert text_write_without_newline(f"def f():\n    {line}\n"), line


@pytest.mark.parametrize(
    "line",
    [
        "open('a.csv', 'w', encoding='utf-8', newline='\\n')",
        "Path('a').write_text('x', encoding='utf-8', newline='\\n')",
        "open('a.bin', 'wb')",
        "open('a.csv', 'r', encoding='utf-8')",
        "Path('a').open('r', encoding='utf-8')",
        "Path('a').open('ab')",
    ],
)
def test_row14_checker_allows_a_stated_ending_binary_and_reads(line: str) -> None:
    assert not text_write_without_newline(f"def f():\n    {line}\n"), line


# -------------------------------------------------------------------------------------- row 15


def wrapper_problems(files: dict[str, bytes]) -> list[str]:
    """`files` maps `scripts/<name>` to its bytes: the pairs, CRLF and ASCII of every `.bat`."""
    problems: list[str] = []
    names = set(files)
    for name in sorted(names):
        stem, _, ext = name.rpartition(".")
        if ext in ("bat", "sh"):
            twin = f"{stem}.{'sh' if ext == 'bat' else 'bat'}"
            if twin not in names:
                problems.append(f"{name} has no twin {twin}")
        if ext == "bat":
            data = files[name]
            if re.search(rb"(?<!\r)\n", data):
                problems.append(f"{name} has a line that does not end in CRLF")
            if not data.isascii():
                problems.append(f"{name} has a character outside ASCII")
            if data and not data.endswith(b"\r\n"):
                problems.append(f"{name} does not end with CRLF")
    return problems


def test_row15_every_wrapper_has_its_twin_and_every_bat_is_crlf_ascii() -> None:
    files = {rel: (ROOT / rel).read_bytes() for rel in _tracked("scripts")}
    bats = [name for name in files if name.endswith(".bat")]
    assert len(bats) >= 12
    assert len(bats) == len([n for n in files if n.endswith(".sh")])
    assert wrapper_problems(files) == []


def test_row15_gitattributes_keeps_bat_files_crlf() -> None:
    text = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert re.search(r"^\*\.bat\s+text\s+eol=crlf\s*$", text, re.MULTILINE)


def test_row15_checker_finds_each_problem() -> None:
    assert any("no twin" in p for p in wrapper_problems({"scripts/a.bat": b"x\r\n"}))
    assert any("no twin" in p for p in wrapper_problems({"scripts/a.sh": b"x\n"}))
    both = {"scripts/a.sh": b"x\n"}
    assert any("CRLF" in p for p in wrapper_problems({**both, "scripts/a.bat": b"x\r\ny\n"}))
    assert any("CRLF" in p for p in wrapper_problems({**both, "scripts/a.bat": b"x\n"}))
    assert any(
        "ASCII" in p for p in wrapper_problems({**both, "scripts/a.bat": "caf\u00e9\r\n".encode()})
    )


def test_row15_checker_allows_a_good_pair_and_other_scripts() -> None:
    files = {
        "scripts/a.sh": b"x\n",
        "scripts/a.bat": b"@echo off\r\nx\r\n",
        "scripts/p.py": b"x = 1\n",
    }
    assert wrapper_problems(files) == []


# -------------------------------------------------------------------------------------- row 16


def _same_file_opened_twice(source: str) -> list[tuple[int, str]]:
    """A `with open(P)`/`P.open()`/`NamedTemporaryFile` body that opens the same `P` again."""
    tree = ast.parse(source)
    found: list[tuple[int, str]] = []

    def opened(call: ast.AST) -> str | None:
        if not isinstance(call, ast.Call):
            return None
        func = call.func
        if isinstance(func, ast.Name) and func.id == "open" and call.args:
            return ast.unparse(call.args[0])
        if isinstance(func, ast.Attribute) and func.attr == "open" and not call.args[:0]:
            return ast.unparse(func.value)
        return None

    for n, _plat, qual in walk_platform(tree):
        if not isinstance(n, ast.With):
            continue
        held = {p for item in n.items if (p := opened(item.context_expr)) is not None}
        for inner in (c for stmt in n.body for c in ast.walk(stmt)):
            target = opened(inner)
            if target in held:
                found.append((inner.lineno, qual))  # type: ignore[attr-defined]
    return found


def _temp_and_dir_fsync(n: ast.AST, plat: str | None) -> bool:
    if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("NamedTemporaryFile"):
        delete = next((k.value for k in n.keywords if k.arg == "delete"), None)
        return not (isinstance(delete, ast.Constant) and delete.value is False)
    if isinstance(n, ast.Call) and ast.unparse(n.func) == "os.fsync" and plat != "posix":
        arg = n.args[0] if n.args else None
        return not (isinstance(arg, ast.Call) and ast.unparse(arg.func).endswith(".fileno"))
    return False


def temp_and_fsync(source: str) -> list[tuple[int, str]]:
    return platform_hits(source, _temp_and_dir_fsync) + _same_file_opened_twice(source)


TEMP_PINNED: Pin = {}
TEMP_FINDINGS: Pin = {}


def test_row16_places_are_pinned_or_findings() -> None:
    assert_pinned_or_finding(scan(PRODUCT, temp_and_fsync), TEMP_PINNED, TEMP_FINDINGS)


def test_row16_has_no_findings() -> None:
    assert_no_findings(scan(PRODUCT, temp_and_fsync), TEMP_PINNED)


def test_row16_the_directory_fsync_is_guarded() -> None:
    """`storage._fsync_directory` hands a directory to `os.fsync` after `if os.name == "nt": return`."""
    tree = ast.parse((ROOT / "backend/core/storage.py").read_text(encoding="utf-8"))
    syncs = [
        (qual, plat)
        for n, plat, qual in walk_platform(tree)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == "os.fsync"
    ]
    assert ("_fsync_directory", "posix") in syncs, syncs


@pytest.mark.parametrize(
    "source",
    [
        "import tempfile\nf = tempfile.NamedTemporaryFile()\n",
        "import tempfile\nf = tempfile.NamedTemporaryFile('w', delete=True)\n",
        "import os\ndef f(d):\n    fd = os.open(d, os.O_RDONLY)\n    os.fsync(fd)\n",
        "import os, sys\nif sys.platform == 'win32':\n    os.fsync(3)\n",
        "def f(p):\n    with open(p, 'w') as h:\n        data = open(p).read()\n",
        "def f(p):\n    with p.open('w') as h:\n        data = p.open().read()\n",
    ],
)
def test_row16_checker_finds_each_form(source: str) -> None:
    assert temp_and_fsync(source), source


@pytest.mark.parametrize(
    "source",
    [
        "import tempfile\nf = tempfile.NamedTemporaryFile(delete=False)\n",
        "import os\ndef f(h):\n    os.fsync(h.fileno())\n",
        "import os\ndef f(d):\n    if os.name == 'nt':\n        return\n    os.fsync(os.open(d, os.O_RDONLY))\n",
        "def f(p, q):\n    with open(p, 'w') as h:\n        data = open(q).read()\n",
    ],
)
def test_row16_checker_allows_the_safe_forms(source: str) -> None:
    assert not temp_and_fsync(source), source
