"""T7.16f: the keys of the page's word tables equal the server's own lists (ui.md 7.1, F7).

M6 section 13.2 asked for this file and ruling 152(h) found it missing: the frontend's tests
compare the tables with copies of the lists kept in the frontend's test files, so a name the server
adds and no copy mentions goes unnoticed. Here the page's side is read from the TypeScript sources
as text (`frontend/src/panels/*/text.ts`), and the server's side is imported from, or read with
`ast` out of, the server's own Python modules. Nothing the server sends is typed into this file,
except `TOOL_CHANGED`, with its reason.

Both directions fail: a key the server can send that the page has no words for, and a key of the
page that the server never sends. `KNOWN` names an exception (it must be a real finding, with its
ruling); a `KNOWN` entry that no longer occurs fails too, so a corrected page removes its entry.

Notices: the page has no table keyed by a notice code. A notice reaches the page with its text
written by the server, so there are no keys to compare; `test_no_table_is_keyed_by_a_notice_code`
keeps it so, and the day a notice table exists it must be added here.

Cost: about 0.5 s (the frontend's four text modules and three backend modules are read once).
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path
from typing import get_args

import pytest

from backend.api import models
from backend.core import external, state_machine
from backend.core.drag import DRAG_STOP_CAUSES
from backend.core.end_effector import COMMS_REASONS, HOME_FAILURE_REASONS
from backend.robot.dh_ag145 import GRASP_NAMES
from backend.safety.stop import PHASES
from backend.session.tokens import VOID_REASONS
from tests.unit.test_guides_whole import collected_notice_codes

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
BACKEND = ROOT / "backend"

TEXT_FILES = (
    "panels/control/text.ts",
    "panels/jog/text.ts",
    "panels/gripper/text.ts",
    "panels/points/text.ts",
)

# The void reason that the core gives a plan beside the nine of `VOID_REASONS` (ruling 92, A14);
# `test_tool_changed_is_a_reason_the_server_gives` finds it in the core's source.
TOOL_CHANGED = "tool_changed"

# -- the page's side -------------------------------------------------------------------------------


def read_sources() -> dict[str, str]:
    return {f: (SRC / f).read_text(encoding="utf-8") for f in TEXT_FILES}


def table_body(source: str, table: str) -> str | None:
    """The text between the braces of `const TABLE ... = {` and its closing `}` at column 0."""
    match = re.search(
        rf"^(?:export )?const {re.escape(table)}\b[^=\n]*=\s*\{{(.*?)^\}}", source, re.M | re.S
    )
    return match.group(1) if match else None


def page_keys(table: str, sources: dict[str, str] | None = None) -> set[str]:
    """The keys of one table of the page: the lines of its body that open a key at two spaces."""
    for text in (sources if sources is not None else read_sources()).values():
        body = table_body(text, table)
        if body is not None:
            return set(re.findall(r"^  ([A-Za-z_][A-Za-z0-9_]*):", body, re.M))
    raise AssertionError(f"no table {table} in the page's text modules")


def all_page_tables() -> set[str]:
    return {
        name
        for text in read_sources().values()
        for name in re.findall(r"^(?:export )?const ([A-Z][A-Z_]*_(?:WORDS|NAMES))\b", text, re.M)
    }


# -- the server's side -----------------------------------------------------------------------------


@functools.cache
def tree(relative: str) -> ast.Module:
    return ast.parse((BACKEND / relative).read_text(encoding="utf-8"))


def constant(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def module_table(relative: str, name: str) -> ast.AST:
    for node in tree(relative).body:
        target = (
            node.targets[0]
            if isinstance(node, ast.Assign)
            else node.target
            if isinstance(node, ast.AnnAssign)
            else None
        )
        if isinstance(target, ast.Name) and target.id == name and node.value is not None:
            value = node.value
            if isinstance(value, ast.Call) and value.args:  # MappingProxyType({...})
                value = value.args[0]
            return value
    raise AssertionError(f"{name} not found in backend/{relative}")


def dict_keys(relative: str, name: str) -> set[str]:
    value = module_table(relative, name)
    assert isinstance(value, ast.Dict)
    return {k for k in (constant(key) for key in value.keys) if k is not None}


def dict_values(relative: str, name: str) -> set[str]:
    value = module_table(relative, name)
    assert isinstance(value, ast.Dict)
    return {v for v in (constant(val) for val in value.values) if v is not None}


def call_name(node: ast.Call) -> str:
    return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")


def argument(node: ast.Call, index: int, keyword: str | None = None) -> ast.AST | None:
    if len(node.args) > index:
        return node.args[index]
    for kw in node.keywords:
        if kw.arg == keyword:
            return kw.value
    return None


def keyword_is(node: ast.Call, keyword: str, value: object) -> bool:
    return any(
        kw.arg == keyword and isinstance(kw.value, ast.Constant) and kw.value.value is value
        for kw in node.keywords
    )


@functools.cache
def fault_collection() -> tuple[frozenset[str], frozenset[str]]:
    """(every fault a motion can name, the ones of them that set a Stop latch), read from the
    motion loop (`_fault` and `_refuse` calls, `_GATE_LATCH_CAUSE`, a refusal's returned tuple) and
    from the core (`_latch_locked(<cause>, ..., fault=True)`, `_abort_stream_locked`, the motion
    rows it writes, and the tables of the causes of a stream the core ended and of a halt that
    failed)."""
    faults: set[str] = set()
    latching: set[str] = set()
    for node in ast.walk(tree("control/loop.py")):
        if isinstance(node, ast.Call):
            name = call_name(node)
            if name == "_fault" and (c := constant(argument(node, 1, "name"))):
                faults.add(c)
                if not keyword_is(node, "latch", False):
                    latching.add(c)
            elif name == "_refuse" and (c := constant(argument(node, 3, "fault"))):
                faults.add(c)
                if keyword_is(node, "latch", True):
                    latching.add(c)
        elif (
            isinstance(node, ast.Tuple)
            and len(node.elts) >= 2
            and constant(node.elts[0]) == "fault"
        ):
            if c := constant(node.elts[1]):
                faults.add(c)
        elif isinstance(node, ast.Assign):  # `stream.fault = "aborted"`
            target = node.targets[0]
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "fault"
                and constant(node.value)
            ):
                faults.add(str(constant(node.value)))
    # `_fault(stream, cause or failure, ...)`: a gate failure with no latch cause is named by itself
    gate_table = module_table("control/loop.py", "_GATE_LATCH_CAUSE")
    assert isinstance(gate_table, ast.Dict)
    for key, value in zip(gate_table.keys, gate_table.values, strict=True):
        cause = constant(value)
        if cause is None:
            faults.add(str(constant(key)))
        else:
            faults.add(cause)
            latching.add(cause)
    for node in ast.walk(tree("core/robot_core.py")):
        if isinstance(node, ast.Call):
            name = call_name(node)
            if name == "_latch_locked" and keyword_is(node, "fault", True):
                if c := constant(argument(node, 0, "cause")):
                    faults.add(c)
                    latching.add(c)
            elif name == "_abort_stream_locked" and (c := constant(argument(node, 0))):
                faults.add(c)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=False):
                if constant(key) == "fault" and (c := constant(value)):
                    faults.add(c)
    for table in ("_STREAM_END_WORDS", "_STOP_FAULT_WORDS"):
        keys = dict_keys("core/robot_core.py", table)
        faults |= keys
        latching |= keys
    return frozenset(faults), frozenset(latching)


@functools.cache
def external_reasons() -> frozenset[str]:
    """The reasons of `EXTERNAL_CONTROL`: the latched-only set of the state machine, the reasons
    `external.py` names, and the derived reasons `state_machine` returns beside the state."""
    reasons = set(getattr(state_machine, "_LATCHED_ONLY_REASONS"))  # noqa: B009
    for name in (
        "DISABLED_ELSEWHERE",
        "SPEED_RATIO_CHANGED",
        "DRAG_STARTED_ELSEWHERE",
        "MOVED_ELSEWHERE",
    ):
        reasons.add(getattr(external, name))
    reasons.add(getattr(state_machine, "_DRAG_STARTED_ELSEWHERE"))  # noqa: B009
    for node in ast.walk(tree("core/state_machine.py")):
        if (
            isinstance(node, ast.Tuple)
            and len(node.elts) == 2
            and isinstance(node.elts[0], ast.Attribute)
            and node.elts[0].attr == "EXTERNAL_CONTROL"
            and (c := constant(node.elts[1]))
        ):
            reasons.add(c)
    return frozenset(reasons)


OPERATION_COMMANDS = (
    "POWER_ON",
    "ENABLE",
    "DISABLE",
    "AUTO_DISABLE",
    "CLEAR_ERROR",
    "CLEAR_STOP",
    "DRAG_START",
    "DRAG_STOP",
)


@functools.cache
def operation_codes() -> frozenset[str]:
    """The codes the core names when an operation (power on, enable, disable, clear errors, clear
    Stop, drag start and stop) is refused or fails: the codes the guards of those commands return
    (`state_machine._GUARDS`, read from the guards' source), the refusal of the state table, and
    the keys of the table of operation failures."""
    codes = set(dict_keys("core/robot_core.py", "_FAILURE_WORDS")) | {"state_refused"}
    guards = getattr(state_machine, "_GUARDS")  # noqa: B009
    functions = {
        node.name: node
        for node in tree("core/state_machine.py").body
        if isinstance(node, ast.FunctionDef)
    }
    for kind, chain in guards.items():
        if kind.name not in OPERATION_COMMANDS:
            continue
        for guard in chain:
            for node in ast.walk(functions[guard.__name__]):
                if isinstance(node, ast.Return) and (c := constant(node.value)):
                    codes.add(c)
    return frozenset(codes)


def end_reasons() -> set[str]:
    annotation = models.MotionEventData.model_fields["end_reason"].annotation
    return {r for arm in get_args(annotation) for r in get_args(arm)}


# -- the comparisons -----------------------------------------------------------------------------

# table -> the server's list of what its keys must equal (a function, so nothing is read at import)
TABLES = {
    "STOP_PHASE_WORDS": lambda: set(PHASES),
    "MOTION_FAULT_WORDS": lambda: set(fault_collection()[0]),
    "STOP_CAUSE_WORDS": lambda: {"operator"} | set(fault_collection()[1]) | set(DRAG_STOP_CAUSES),
    "EXTERNAL_REASON_WORDS": lambda: set(external_reasons()),
    "END_REASON_WORDS": end_reasons,
    "VOID_REASON_WORDS": lambda: set(VOID_REASONS) | {TOOL_CHANGED},
    "GRIPPER_COMMS_WORDS": lambda: set(COMMS_REASONS),
    "HOME_FAILED_WORDS": lambda: set(HOME_FAILURE_REASONS),
    "GRASP_WORDS": lambda: set(GRASP_NAMES),
}

# What is known to differ, per table and direction: {(table, "page lacks" | "server never sends"):
# {key: ruling}}. Empty unless there is a real finding.
KNOWN: dict[tuple[str, str], dict[str, str]] = {}


def differences(table: str, page: set[str], server: set[str]) -> tuple[set[str], set[str]]:
    """(what is wrong in "page lacks", what is wrong in "server never sends"): a difference that
    is not in `KNOWN`, and a `KNOWN` entry that is no longer a difference."""
    known_lacks = set(KNOWN.get((table, "page lacks"), {}))
    known_extra = set(KNOWN.get((table, "server never sends"), {}))
    return (server - page) ^ known_lacks, (page - server) ^ known_extra


@pytest.mark.parametrize("table", sorted(TABLES))
def test_the_keys_of_the_page_table_equal_the_servers_list(table: str) -> None:
    server = TABLES[table]()
    assert server, f"the server's list for {table} is empty: the collector reads nothing"
    lacks, extra = differences(table, page_keys(table), server)
    assert not lacks, f"{table}: the server can send, or a KNOWN entry is stale: {sorted(lacks)}"
    assert not extra, f"{table}: the page has, or a KNOWN entry is stale: {sorted(extra)}"


def test_code_words_cover_the_codes_the_core_names_and_name_only_codes_the_server_sends() -> None:
    page = page_keys("CODE_WORDS")
    server_codes = set(get_args(models.ErrorCode)) | dict_keys(
        "core/robot_core.py", "_FAILURE_WORDS"
    )
    named = set(operation_codes())
    assert named, "the collector of operation codes found nothing"
    assert named <= server_codes, sorted(named - server_codes)
    lacks, _ = differences("CODE_WORDS", page, named)
    assert not lacks, f"CODE_WORDS: the core names, or a KNOWN entry is stale: {sorted(lacks)}"
    extra_unsent = page - server_codes
    assert not extra_unsent, f"CODE_WORDS: the server never sends {sorted(extra_unsent)}"


# -- the collectors and the comparison are themselves proven ---------------------------------------


def test_the_collectors_read_the_server_and_the_page() -> None:
    faults, latching = fault_collection()
    assert {
        "tracking_error",
        "stalled",
        "stop_overrun",
        "not_settled",
        "orientation_check",
    } <= faults
    assert {"halt_failed", "internal", "alarm"} <= latching
    assert {"disabled_elsewhere", "moved_elsewhere", "drag_started_elsewhere"} <= external_reasons()
    assert {
        "busy",
        "timeout",
        "not_latched",
        "confirmation_void",
        "state_refused",
    } <= operation_codes()
    assert len(page_keys("MOTION_FAULT_WORDS")) >= 20
    assert len(page_keys("CODE_WORDS")) >= 20
    assert set(TABLES) <= all_page_tables()


def test_a_key_added_to_or_removed_from_a_table_is_found() -> None:
    texts = read_sources()
    server = TABLES["HOME_FAILED_WORDS"]()
    assert differences("HOME_FAILED_WORDS", page_keys("HOME_FAILED_WORDS", texts), server) == (
        set(),
        set(),
    )
    added = {
        f: t.replace("  direction_not_open:", "  invented_key: 'x',\n  direction_not_open:", 1)
        for f, t in texts.items()
    }
    assert differences("HOME_FAILED_WORDS", page_keys("HOME_FAILED_WORDS", added), server) == (
        set(),
        {"invented_key"},
    )
    removed = {f: t.replace("  no_end:", "  _gone:", 1) for f, t in texts.items()}
    lacks, extra = differences("HOME_FAILED_WORDS", page_keys("HOME_FAILED_WORDS", removed), server)
    assert (lacks, extra) == ({"no_end"}, {"_gone"})


def test_tool_changed_is_a_reason_the_server_gives() -> None:
    assert TOOL_CHANGED not in VOID_REASONS
    assert any(
        isinstance(node, ast.Assign) and constant(node.value) == TOOL_CHANGED
        for node in ast.walk(tree("core/robot_core.py"))
    )


def test_no_table_is_keyed_by_a_notice_code() -> None:
    notices = collected_notice_codes() - set(get_args(models.ErrorCode))
    assert len(notices) >= 15
    keyed = {
        (table, key) for table in all_page_tables() for key in page_keys(table) if key in notices
    }
    assert not keyed, f"a table is keyed by a notice code; compare it with the server here: {keyed}"
