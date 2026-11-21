"""T7.10: the three guides, read whole, against the product (M7 section 14.2).

`test_guides_phase4.py` checks the Phase 4 sections. This file checks the whole of
`docs/operator-guide.md`, `docs/setup-guide.md` and `docs/troubleshooting.md`, rule by rule as
the table of M7 14.2 numbers them. The product's side of every comparison is read from the
product (the word tables of `frontend/src`, `ErrorCode`, the state machine, the tools' own
argument parsers and exit codes, the configuration model, the constants of `backend/` and
`frontend/src`), never typed into a test. The only typed lists are the two that M7 14.2 itself
asks for: the prose numbers of rule 5 (each with its reason) and the stale phrases of rule 9.

**How a finding is kept** (the same form in all three T7.10 files). A rule that finds something
is not a failing test and not an `xfail` that would hide a second finding behind the first: the
set of what it finds is compared with `KNOWN`, the findings that were there when this file was
written. A finding that is not in `KNOWN` fails the test, naming it. A `KNOWN` entry that the rule
no longer finds also fails, because the document was corrected: remove the entry (T7.14 removes
them as it corrects the guides, and acceptance says no entry remains). `KNOWN` holds the key of
each finding and `WHY` says, per rule, why each is a finding; the report of T7.10 holds the file,
line and the sentence. `EXCEPTIONS` holds what a rule finds although the guide is right, because
the matcher of `test_guides_phase4` cannot follow a text the product builds from fields in
several places: each such entry was compared by hand with the product's source, and has its
reason in `EXCEPTION_WHY`. Cost: about 1.5 s for the file (it reads the guides, the frontend and
backend sources and runs `argparse` a few dozen times).

What a rule matches is documented at the rule. Where the task file's wording had to be read one
way, the docstring says so.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import importlib
import io
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, get_args

from pydantic import BaseModel

from backend.api import models
from backend.core.config import Config
from backend.core.drag import DRAG_NOTICE_CODES, DRAG_STOP_CAUSES
from backend.core.end_effector import COMMS_REASONS, HOME_FAILURE_REASONS
from backend.core.snapshot import _LINK_MESSAGES
from backend.core.state_machine import RobotState, state_message
from backend.session.tokens import VOID_REASONS
from tests.unit.test_guides_phase4 import (
    NEGATION,
    SAFETY_WORD,
    SHOWS,
    SOFTWARE_STOP,
    occurs,
    plain,
    sentences,
)
from tests.unit.test_robot_day_structure import CHECK, phases

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
GUIDES = ("operator-guide.md", "setup-guide.md", "troubleshooting.md")
TOOLS = (
    "setup",
    "update",
    "start",
    "doctor",
    "phase",
    "preflight",
    "characterise",
    "check_path",
    "check_speeds",
    "reset_check",
    "suspend_server",
)


# -- reading --------------------------------------------------------------------------------------


@functools.cache
def doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def unfenced(text: str) -> str:
    """The text without its fenced blocks (commands and console output are not prose)."""
    return re.sub(r"```.*?```", "", text, flags=re.S)


def line_of(name: str, needle: str) -> int:
    """The line of the first occurrence of `needle` in a document (0 when not found)."""
    index = doc(name).find(needle)
    return 0 if index < 0 else doc(name).count("\n", 0, index) + 1


def numbered_sections(name: str) -> dict[int, str]:
    """`## N. ...` of a guide, up to the next `## ` heading."""
    found = {}
    for match in re.finditer(r"^## (\d+)\. .*?(?=^## |\Z)", doc(name), re.M | re.S):
        found[int(re.match(r"## (\d+)", match.group(0)).group(1))] = match.group(0)  # type: ignore[union-attr]
    return found


def blocks(name: str) -> list[tuple[str, str]]:
    """(heading, text) of every `##` and `###` block of a document, each up to the next heading of
    either level."""
    parts = re.split(r"^(?=#{2,3} )", doc(name), flags=re.M)
    return [(p.splitlines()[0], p) for p in parts if p.startswith("#")]


# -- how findings are kept -------------------------------------------------------------------------

# rule number -> (why each entry is a finding, the keys). Written from the first run on `main`.
# What each rule finds on `main` today. See the module docstring.
WHY: dict[str, str] = {
    "1": "no row: neither the code in backticks nor the page's words for it, in troubleshooting.md",
    "2": "the top bar's sentence for the state is in neither the operator guide nor "
    "troubleshooting 2",
    "3a": "no guide block that names the tool states this exit code",
    "3b": "a sentence the tool prints that no guide has",
    "3c": "a doctor check without a row in troubleshooting section 5",
    "4": "a quoted page text that the product's source does not contain",
    "5": "a number with a unit that is neither a product constant nor a prose number",
    "6a": "a configuration key the model does not have",
    "6b": "a key of config.example.yaml that setup guide section 4 does not describe",
    "7a": "a command line the tool's own parser refuses",
    "7b": "a script, module or document that does not exist",
    "7c": "a cross-reference that does not resolve",
    "8": "a forbidden sentence",
    "9": "a stale phrase (M7 14.2 rule 9)",
}
KNOWN: dict[str, frozenset[str]] = {
    "1": frozenset(
        [
            "alarm_tables_missing (notice code published by the backend)",
            "already_recording (ErrorCode)",
            "bad_host (ErrorCode)",
            "bad_origin (ErrorCode)",
            "build_mismatch (ErrorCode)",
            "clear_error (OPERATION_WORDS)",
            "clear_stop (OPERATION_WORDS)",
            "disable (OPERATION_WORDS)",
            "disabled_elsewhere (EXTERNAL_REASON_WORDS)",
            "disk_low (ErrorCode)",
            "drag_start (OPERATION_WORDS)",
            "drag_stop (OPERATION_WORDS)",
            "enable (OPERATION_WORDS)",
            "end_effector_confirmation_not_stored (notice code published by the backend)",
            "end_effector_confirmation_set_aside (notice code published by the backend)",
            "estop_required (STOP_PHASE_WORDS)",
            "event_invalid (notice code published by the backend)",
            "idle_disable (notice code published by the backend)",
            "ik_failure_raises_alarm (notice code published by the backend)",
            "kinematics_slow (notice code published by the backend)",
            "mode_brake_open_during_session (EXTERNAL_REASON_WORDS)",
            "mode_jog_during_session (EXTERNAL_REASON_WORDS)",
            "mode_recording_during_session (EXTERNAL_REASON_WORDS)",
            "moved_during_session (EXTERNAL_REASON_WORDS)",
            "moved_elsewhere (EXTERNAL_REASON_WORDS)",
            "not_recording (ErrorCode)",
            "orientation_convention (notice code published by the backend)",
            "payload_mismatch (notice code published by the backend)",
            "phase_lock_unreadable (notice code published by the backend)",
            "planned_stop (STOP_PHASE_WORDS)",
            "points_file_corrupt (notice code published by the backend)",
            "points_restored_from_backup (notice code published by the backend)",
            "power_on (OPERATION_WORDS)",
            "selftest_running (ErrorCode)",
            "shutting_down (ErrorCode)",
            "speed_ratio_changed (EXTERNAL_REASON_WORDS)",
            "token_invalid (ErrorCode)",
            "token_missing (ErrorCode)",
            "unknown_robot (ErrorCode)",
        ]
    ),
    "2": frozenset(["queue_move"]),
    "3a": frozenset(
        [
            "characterise: exit code 1",
            "characterise: exit code 4",
            "characterise: exit code 5",
            "doctor: exit code 1",
            "phase: exit code 5",
            "preflight: exit code 130",
            "preflight: exit code 3",
            "preflight: exit code 4",
            "preflight: exit code 5",
            "preflight: exit code 70",
            "reset_check: exit code 130",
            "reset_check: exit code 5",
            "setup: exit code 1",
            "update: exit code 1",
        ]
    ),
    "3b": frozenset(
        [
            "characterise: Fix config.yaml (or run scripts\\setup.bat), then try again.",
            "characterise: Give --config PATH or fix config.yaml, then run report again",
            "characterise: It cannot be applied: repeat the missing jogs, save diagnost",
            "characterise: The dashboard reads them the next time it is started. This t",
            "reset_check: GetErrorID() lists no error after the command.",
            "reset_check: This sends ResetRobot() to the robot once. Keep a hand at th",
            "setup: The old .venv could not be deleted. Close programs using it.",
            "start: Another dashboard on this PC is already connected to the rob",
            "start: Fix config.yaml, then start again.",
            "start: The server did not stop in time; ending it.",
            "update: Stop the dashboard before updating (close its window or pres",
            "update: This checkout runs a fixed version. Say which one to move to",
        ]
    ),
    "6b": frozenset(["config_version", "id", "port"]),
    "9": frozenset(
        [
            "tro 131(e): Check the jaws by eye, then set end_effector.open_at_10",
            "tro 131(e): Open: the register runs the other way; set open_at_1000",
        ]
    ),
}
EXCEPTION_WHY: dict[str, str] = {
    "template": "the product builds the text from fields in several places (an f-string or JSX); "
    "the shared matcher of test_guides_phase4 cannot follow it, the product has the "
    "words",
    "label": "the guide quotes the start of an example label the page builds from a client id",
    "connective": "two messages written as one cell, joined by the guide's own words",
    "continuation": "the second half of a two-line message: a continuation cell of the guide's "
    "table",
    "note": "the guide adds a parenthesis of its own to the tool's sentence; the tool has the "
    "words",
}
EXCEPTIONS: dict[str, dict[str, str]] = {
    "4": {
        "ope: 25 %: joints up to 4.5 deg/s, tool up to 62.5 mm/s": "template",
        "ope: Controlled by tab-": "label",
        "ope: Payload 1.3 kg at (0, 0, 60) mm will be set.": "template",
        "ope: Plan ready: 0.8 s at 12.5 mm/s tool speed.": "template",
        "ope: Tool reach in use: 200 mm. Motion calibration: provisional. ": "template",
        "tro: (... at its end).": "continuation",
        "tro: Feedback stopped: {n} ms between packets received and/or {n}": "template",
        "tro: J{n} + at {f}: needs a released joint jog with at least 1 s ": "template",
        "tro: RUNNING AGAIN after {n} s followed by Interrupted.": "connective",
        "tro: Something other than this dashboard is controlling the robot": "template",
        "tro: The 8-degree rule cannot be met at this cap: with the shorte": "template",
        "tro: The arm must be at rest, with no alarm, disabled or enabled ": "template",
        "tro: The recording covers {t} s; 10 s are needed.": "template",
        "tro: The recording has too few rows in its first or last 0.25 s t": "template",
        "tro: The recording must start before the move and end after it (t": "note",
        "tro: could not set aside the corrupt file points.json: ...": "template",
        "tro: joint_limits_deg[{n}]: [...] leaves no room to move inside t": "template",
        "tro: {file} covers only {t} s by the controller's clock: nothing ": "template",
        "tro: {file} line {n}: {column} is '{text}', not a number.": "template",
        "tro: {zip} has no robots/{id}/motion_records.jsonl.": "template",
    }
}


def settle_in(
    known: Mapping[str, Iterable[str]],
    exceptions: Mapping[str, Mapping[str, str]],
    rule: str,
    found: Iterable[str],
) -> None:
    """Fail on a finding that is in neither `known[rule]` nor `exceptions[rule]`, and on an entry
    of either that the rule no longer finds."""
    found = set(found)
    listed = set(known.get(rule, ())) | set(exceptions.get(rule, {}))
    new = sorted(found - listed)
    gone = sorted(listed - found)
    assert not new, f"rule {rule}: new finding(s), not in KNOWN: {new}"
    assert not gone, f"rule {rule}: corrected, remove from KNOWN: {gone}"


def settle(rule: str, found: Iterable[str]) -> None:
    settle_in(KNOWN, EXCEPTIONS, rule, found)


# -- the product's side ---------------------------------------------------------------------------

STR = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"")


@functools.cache
def ts_tables() -> dict[tuple[str, str], str | None]:
    """(table, key) -> the string literal the table gives for the key, for every `*_WORDS` table of
    `frontend/src` and for `CODE_WORDS` (what `codeWords` reads). A value that is another table's
    member (`MOTION_FAULT_WORDS.stalled`) is resolved."""
    found: dict[tuple[str, str], str | None] = {}
    for path in sorted((ROOT / "frontend" / "src").rglob("*.ts*")):
        if "node_modules" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(
            r"^(?:export )?const ([A-Z_]*WORDS)\b[^=\n]*=\s*\{(.*?)^\}", source, re.M | re.S
        ):
            for part in re.split(r"^  (?=[A-Za-z_]+:)", match.group(2), flags=re.M):
                key = re.match(r"([A-Za-z_]+):\s*(.*)", part, re.S)
                if key:
                    literal = STR.search(key.group(2))
                    found[(match.group(1), key.group(1))] = (
                        (literal.group(1) or literal.group(2)) if literal else None
                    )
    for (table, key), value in list(found.items()):
        if value is None:
            ref = re.search(
                rf"^  {key}: ([A-Z_]+)\.(\w+)", ts_source("panels/control/text.ts"), re.M
            )
            if ref:
                found[(table, key)] = found.get((ref.group(1), ref.group(2)))
    return found


@functools.cache
def ts_source(path: str) -> str:
    return (ROOT / "frontend" / "src" / path).read_text(encoding="utf-8")


@functools.cache
def backend_trees() -> dict[Path, ast.Module]:
    return {
        path: ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted((ROOT / "backend").rglob("*.py"))
        if "sim" not in path.relative_to(ROOT / "backend").parts
    }


def module_strings(tree: ast.Module) -> dict[str, str]:
    consts: dict[str, str] = {}
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            target, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        if target and isinstance(value, ast.Constant) and isinstance(value.value, str):
            consts[target] = value.value
    return consts


def collected_notice_codes() -> set[str]:
    """The `code` of every notice the backend publishes: a call with the kind "notice" (first
    argument or `kind=`), or a dict with `"kind": "notice"`, and the dict `{"code": ...}` in it
    (a name is resolved to the module constant it names)."""
    codes: set[str] = set()
    for tree in backend_trees().values():
        consts = module_strings(tree)
        for node in ast.walk(tree):
            is_notice = False
            if isinstance(node, ast.Call):
                is_notice = bool(
                    node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "notice"
                ) or any(
                    k.arg == "kind"
                    and isinstance(k.value, ast.Constant)
                    and k.value.value == "notice"
                    for k in node.keywords
                )
            elif isinstance(node, ast.Dict):
                is_notice = any(
                    isinstance(k, ast.Constant)
                    and k.value == "kind"
                    and isinstance(v, ast.Constant)
                    and v.value == "notice"
                    for k, v in zip(node.keys, node.values, strict=False)
                )
            if not is_notice:
                continue
            for inner in ast.walk(node):
                if isinstance(inner, ast.Dict):
                    for k, v in zip(inner.keys, inner.values, strict=False):
                        if isinstance(k, ast.Constant) and k.value == "code":
                            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                                codes.add(v.value)
                            elif isinstance(v, ast.Name) and v.id in consts:
                                codes.add(consts[v.id])
    return codes


def table_keys(path: str, name: str) -> set[str]:
    """The string keys of a module-level dict, or the string values of a module-level tuple."""
    tree = backend_trees()[ROOT / "backend" / path]
    for node in tree.body:
        target = value = None
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            target, value = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        if target == name and value is not None:
            if isinstance(value, ast.Call) and value.args:
                value = value.args[0]
            if isinstance(value, ast.Dict):
                return {k.value for k in value.keys if isinstance(k, ast.Constant)}
            return {n.value for n in ast.walk(value) if isinstance(n, ast.Constant)}
    raise AssertionError(f"{name} not found in backend/{path}")


def fault_names() -> set[str]:
    """The faults of a motion: the second argument of every `_fault(stream, "name", ...)` of the
    motion loop, the causes of `_GATE_LATCH_CAUSE`, and the keys of the core's two tables of causes
    of a stream it ended."""
    names = {
        v.value
        for node in ast.walk(backend_trees()[ROOT / "backend/control/loop.py"])
        if isinstance(node, ast.Dict)
        and node.keys
        and isinstance(node.keys[0], ast.Constant)
        and node.keys[0].value == "session"
        for v in node.values
        if isinstance(v, ast.Constant) and isinstance(v.value, str)
    }
    for node in ast.walk(backend_trees()[ROOT / "backend/control/loop.py"]):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_fault"
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
        ):
            names.add(node.args[1].value)
    names |= table_keys("core/robot_core.py", "_STREAM_END_WORDS")
    names |= table_keys("core/robot_core.py", "_STOP_FAULT_WORDS")
    return names


def product_items() -> dict[str, tuple[str, str | None]]:
    """Everything rule 1 asks for: key -> (where the product has it, the page's words for it, if
    the page has words for it)."""
    items: dict[str, tuple[str, str | None]] = {}

    def add(key: str, where: str, words: str | None = None) -> None:
        if key not in items or (items[key][1] is None and words):
            items[key] = (where, words)

    words_of: dict[str, str] = {}
    for (table, key), value in ts_tables().items():
        add(key, f"{table}", value)
        if value:
            words_of.setdefault(key, value)
    for code in get_args(models.ErrorCode):
        add(code, "ErrorCode", words_of.get(code))
    for reason in COMMS_REASONS:
        add(reason, "COMMS_REASONS", words_of.get(reason))
    for reason in HOME_FAILURE_REASONS:
        add(reason, "HOME_FAILURE_REASONS", words_of.get(reason))
    for cause in DRAG_STOP_CAUSES:
        add(cause, "DRAG_STOP_CAUSES", words_of.get(cause))
    for code in DRAG_NOTICE_CODES:
        add(code, "DRAG_NOTICE_CODES")
    for reason in VOID_REASONS:
        add(reason, "VOID_REASONS", words_of.get(reason))
    for reason in get_args(models.MotionEventData.model_fields["end_reason"].annotation)[0:1]:
        for end in get_args(reason):
            add(end, "end_reason", words_of.get(end))
    for fault in fault_names():
        add(fault, "motion fault", words_of.get(fault))
    for reason, message in _LINK_MESSAGES.items():
        if message:  # `not_needed` has no message: the operator never sees it
            add(reason, "link reason (core.md 4.2)", message)
    for code in collected_notice_codes():
        add(code, "notice code published by the backend")
    return items


# -- rule 1: every code, cause, reason and notice has a row in troubleshooting.md -----------------


def says(text: str, words: str) -> bool:
    """The page's words stand in the text; words with a field in them (`{host}`) by their pieces."""
    haystack = plain(text).lower()
    pieces = pieces_of(plain(words).lower()) or [plain(words).lower().rstrip(".")]
    return all(piece in haystack for piece in pieces)


def findings_1() -> set[str]:
    """A code is covered when it stands in backticks in `troubleshooting.md`, or when the page's
    words for it (the table's value) stand in it. The M7 table says "quoted"; the words are
    accepted wherever the guide writes them, because a fragment such as "the arm stalled" is
    written inside a sentence of the row."""
    text = doc("troubleshooting.md")
    return {
        f"{key} ({where})"
        for key, (where, words) in product_items().items()
        if f"`{key}`" not in text and not (words and says(text, words))
    }


def test_rule_1_the_product_tables_that_rule_1_reads_are_all_there() -> None:
    """If a collector found nothing, rule 1 would pass for nothing."""
    items = product_items()
    assert len(ts_tables()) >= 60, len(ts_tables())
    assert len(collected_notice_codes()) >= 20, collected_notice_codes()
    assert {"stop_in_progress", "tracking_error", "drag_ended_limit", "payload_mismatch"} <= set(
        items
    )
    assert len(fault_names()) >= 15, fault_names()
    assert len(items) >= 150, len(items)


def test_rule_1_every_code_cause_reason_and_notice_has_a_row_in_troubleshooting() -> None:
    settle("1", findings_1())


# -- rule 2: every state the top bar can show is explained ----------------------------------------


def pieces_of(message: str) -> list[str]:
    return [p.strip(" .,;:") for p in re.split(r"\{[^}]*\}", message) if len(p.strip(" .,;:")) >= 6]


def findings_2() -> set[str]:
    """The state's own sentence (`state_message`, its variable part cut out) must stand in the
    operator guide or in troubleshooting section 2. `DISCONNECTED` and `NOT_IN_TCP_MODE` show the
    link message of core.md 4.2 (`_LINK_MESSAGES`), which the guides keep in troubleshooting
    section 1: the task file says "section 2", read here as sections 1 and 2."""
    where = plain(doc("operator-guide.md") + numbered_sections("troubleshooting.md")[2])
    links = plain(numbered_sections("troubleshooting.md")[1])
    problems = set()
    for state in RobotState:
        if state in (RobotState.DISCONNECTED, RobotState.NOT_IN_TCP_MODE):
            reasons = (
                ("tcp_mode_closed",)
                if state is RobotState.NOT_IN_TCP_MODE
                else tuple(
                    r for r in _LINK_MESSAGES if r not in ("tcp_mode_closed", "tcp_mode_reply")
                )
            )
            texts = [_LINK_MESSAGES[r] for r in reasons if _LINK_MESSAGES[r]]
            ok = any(all(p in where or p in links for p in pieces_of(t)) for t in texts)
        else:
            message = state_message(state, None, link_text="", detail="{n}")
            if state is RobotState.EXTERNAL_CONTROL:
                message = state_message(state, "x", link_text="", detail="{n}")
            ok = all(p in where for p in pieces_of(message))
        if not ok:
            problems.add(state.value)
    return problems


def test_rule_2_every_state_the_top_bar_can_show_is_explained() -> None:
    assert len(RobotState) == 15
    settle("2", findings_2())


# -- rule 3: every tool's every exit code and refusal has a row -----------------------------------


@functools.cache
def common_exit_codes() -> dict[str, int]:
    tree = backend_trees()[ROOT / "backend/tools/_common.py"]
    return {
        n.targets[0].id: n.value.value  # type: ignore[union-attr]
        for n in tree.body
        if isinstance(n, ast.Assign)
        and isinstance(n.targets[0], ast.Name)
        and n.targets[0].id.startswith("EXIT_")
        and isinstance(n.value, ast.Constant)
    } | {
        n.target.id: n.value.value  # type: ignore[union-attr]
        for n in tree.body
        if isinstance(n, ast.AnnAssign)
        and isinstance(n.target, ast.Name)
        and n.target.id.startswith("EXIT_")
        and isinstance(n.value, ast.Constant)
    }


def exit_codes_of(tool: str) -> set[int]:
    """Every non-zero exit code a module of the tool returns: a `return EXIT_NAME` (named in
    `_common` or in the module) or a `return 130`-style number. An over-approximation (a helper's
    return is counted), which is the safe side for a document."""
    tree = backend_trees()[ROOT / f"backend/tools/{tool}.py"]
    local = common_exit_codes() | {
        k: v for k, v in module_ints(tree).items() if k.startswith("EXIT_")
    }
    codes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Return) and node.value is not None:
            for inner in ast.walk(node.value):  # `return None, EXIT_X` and `return A if c else B`
                if isinstance(inner, ast.Name) and inner.id in local:
                    codes.add(local[inner.id])
            if isinstance(node.value, ast.Constant) and type(node.value.value) is int:
                codes.add(node.value.value)  # `return 130`
    return codes - {0}


def module_ints(tree: ast.Module) -> dict[str, int]:
    found: dict[str, int] = {}
    for n in tree.body:
        target = value = None
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            target, value = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            target, value = n.target.id, n.value
        if target and isinstance(value, ast.Constant) and type(value.value) is int:
            found[target] = value.value
    return found


def mentions_tool(text: str, tool: str) -> bool:
    return re.search(rf"{tool}\.(?:bat|sh)\b|backend\.tools\.{tool}\b", text) is not None


def stated_codes(text: str) -> set[int]:
    """The exit codes a block of a guide states: `Exit codes: 0 ...; 1 ...` (to the end of the
    sentence), `exit code N`, `(code N)`, `Code N:`, `exits N`."""
    found: set[int] = set()
    for match in re.finditer(r"(?i)\bexit(?:s| codes?)\b:?([^\n]*?)(?:\.(?=\s|$)|\n)", text):
        found |= {int(n) for n in re.findall(r"(?<![\d.])\d{1,3}(?![\d.])", match.group(1))}
    found |= {int(n) for n in re.findall(r"(?i)\(?\bcode (\d{1,3})\b", text)}
    return found


def findings_3_exit_codes() -> set[str]:
    """For each tool and each non-zero code it can return: some `##` or `###` block of a guide
    that names the tool (its script or its module) also states the code."""
    problems = set()
    pool = [(n, h, t) for n in GUIDES for h, t in blocks(n)]
    # troubleshooting section 7 sends the reader to the runbook's Phase 0 for the preflight
    pool += [("robot-day.md", h, t) for h, t in blocks("robot-day.md")]
    for tool in TOOLS:
        for code in sorted(exit_codes_of(tool)):
            if not any(
                mentions_tool(t, tool) and code in stated_codes(t)
                for n, _, t in pool
                if n != "robot-day.md" or tool == "preflight"
            ):
                problems.add(f"{tool}: exit code {code}")
    return problems


@functools.cache
def tool_messages(tool: str) -> list[str]:
    """The complete sentences the tool can print: string constants that are not docstrings, not a
    piece of an f-string, start with a capital letter, hold a space and end with a full stop, a
    closing bracket or a question mark. (`doctor`'s lines are the D-rows of troubleshooting
    section 5 and are checked by their ids.)"""
    tree = backend_trees()[ROOT / f"backend/tools/{tool}.py"]
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip |= {id(v) for v in node.values}
        if isinstance(node, ast.Call):  # `--help` texts are not messages
            skip |= {
                id(k.value)
                for k in node.keywords
                if k.arg in {"help", "description", "epilog", "usage", "prog"}
            }
        if (
            isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
            and node.body
            and isinstance(node.body[0], ast.Expr)
        ):
            skip.add(id(node.body[0].value))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = node.value.strip()
            if (
                len(text) >= 20
                and text[0].isupper()
                and " " in text
                and "\n" not in text
                and text[-1] in ".)?"
            ):
                found.add(text)
    return sorted(found)


def in_guides(message: str) -> bool:
    haystack = plain("\n".join(doc(n) for n in GUIDES))
    return all(piece in haystack for piece in pieces_of(plain(message)))


def findings_3_messages() -> set[str]:
    problems = set()
    for tool in TOOLS:
        if tool in ("doctor", "preflight"):
            continue
        for message in tool_messages(tool):
            if not in_guides(message):
                problems.add(f"{tool}: {message[:60]}")
    return problems


def doctor_check_ids() -> set[str]:
    tree = backend_trees()[ROOT / "backend/tools/doctor.py"]
    return {
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and re.fullmatch(r"D\d\d", n.value)
    }


def findings_3_doctor() -> set[str]:
    text = numbered_sections("troubleshooting.md")[5]
    return {f"doctor: {i}" for i in sorted(doctor_check_ids()) if not re.search(rf"\b{i}\b", text)}


def test_rule_3_the_collectors_see_the_tools() -> None:
    assert exit_codes_of("start") >= {4, 5, 6, 7, 70}, exit_codes_of("start")
    assert exit_codes_of("preflight") >= {3, 4, 5}
    assert len(doctor_check_ids()) >= 14
    assert sum(len(tool_messages(t)) for t in TOOLS) >= 50


def test_rule_3_every_tools_every_exit_code_has_a_row() -> None:
    settle("3a", findings_3_exit_codes())


def test_rule_3_every_message_a_tool_prints_is_in_a_guide() -> None:
    settle("3b", findings_3_messages())


def test_rule_3_every_check_of_doctor_has_a_row_in_troubleshooting_section_5() -> None:
    settle("3c", findings_3_doctor())


# -- rule 4: every quoted page label or message exists in the product -----------------------------


def labels_in(text: str) -> list[str]:
    """What a guide quotes in double quotes after a word that says the page shows it (the pattern
    of `test_guides_phase4.page_labels`), outside fenced blocks."""
    flat = re.sub(r"\s+", " ", unfenced(text).replace("*", ""))
    labels = []
    last_end = 0
    for found in re.finditer(r'"([^"]*)"', flat):
        before = flat[last_end : found.start()]
        last_end = found.end()
        if SHOWS.search(before[-80:]):
            labels.append(found.group(1))
    return labels


def message_cells(name: str) -> list[str]:
    if name != "troubleshooting.md":  # the other guides' tables list symptoms, not the page's text
        return []
    """The first cell of every row of a table whose header cell is "Message" or "Sentence": the
    page's own sentence (split at ` / ` where a row gives two)."""
    cells: list[str] = []
    lines = doc(name).splitlines()
    for i, line in enumerate(lines):
        if re.match(r"\|\s*(Message|Sentence)\s*\|", line):
            for row in lines[i + 2 :]:
                if not row.startswith("|"):
                    break
                cells += [
                    c
                    for c in plain(row.strip().strip("|").split("|")[0]).split(" / ")
                    if c and not c.startswith("error:") and "arguments are required" not in c
                ]  # argparse writes those two, not the product
    return cells


@functools.cache
def heading_texts() -> frozenset[str]:
    """The headings of the guides and the runbook, without their numbers: a quoted heading is a
    pointer to a section ("see "Notices in the Log""), not text of the page."""
    out = set()
    for name in (*GUIDES, "robot-day.md"):
        for line in doc(name).splitlines():
            found = re.match(r"#{1,4} (?:\d+\. )?(.*?)(?: \(from Phase \d\))?\s*$", line)
            if found:
                out.add(found.group(1).strip().lower())
    return frozenset(out)


def is_heading_text(label: str) -> bool:
    """The label is a heading, or the start of one."""
    low = label.lower().rstrip(".")
    return any(heading.startswith(low) for heading in heading_texts())


def clean_cell(label: str) -> str:
    """A message cell without the guide's own note after it: `(code 6)`, `(line)`, `(drift)`."""
    return re.sub(r"\s*\((?:code \d+|line|drift)\)\s*$", "", label).strip()


def findings_4() -> set[str]:
    problems = set()
    for name in GUIDES:
        for label in labels_in(doc(name)) + [clean_cell(c) for c in message_cells(name)]:
            if is_heading_text(label) or re.match(r"(Exit )?[Cc]ode \d+\b", label):
                continue
            if len(label) >= 4 and not occurs(label):
                problems.add(f"{name[:3]}: {label[:60]}")
    return problems


def test_rule_4_the_pattern_finds_the_labels() -> None:
    assert sum(len(labels_in(doc(n))) for n in GUIDES) >= 100
    assert len(message_cells("troubleshooting.md")) >= 40


def test_rule_4_every_quoted_page_label_or_message_exists_in_the_product() -> None:
    settle("4", findings_4())


# -- rule 5: every number with a unit is a product constant or a prose number ---------------------

SUFFIXES = (
    ("_DEG_S", "angspeed", 1.0),
    ("_MM_S", "speed", 1.0),
    ("_SECONDS", "time", 1.0),
    ("_MINUTES", "time", 60.0),
    ("_S", "time", 1.0),
    ("_MS", "time", 1e-3),
    ("_NS", "time", 1e-9),
    ("_MIN", "time", 60.0),
    ("_DEG", "angle", 1.0),
    ("_MM", "length", 1.0),
    ("_PX", "px", 1.0),
    ("_PCT", "percent", 1.0),
    ("_PERCENT", "percent", 1.0),
    ("_KG", "mass", 1.0),
    ("_HZ", "hz", 1.0),
    ("_GB", "gb", 1.0),
    ("_MB", "mb", 1.0),
    ("_BYTES", "gb", 1 / 1024**3),
)
UNITS: dict[str, tuple[str, float]] = {
    "seconds": ("time", 1.0),
    "second": ("time", 1.0),
    "s": ("time", 1.0),
    "ms": ("time", 1e-3),
    "millisecond": ("time", 1e-3),
    "milliseconds": ("time", 1e-3),
    "minutes": ("time", 60.0),
    "minute": ("time", 60.0),
    "deg": ("angle", 1.0),
    "degrees": ("angle", 1.0),
    "deg/s": ("angspeed", 1.0),
    "mm/s": ("speed", 1.0),
    "mm": ("length", 1.0),
    "px": ("px", 1.0),
    "pixels": ("px", 1.0),
    "%": ("percent", 1.0),
    "kg": ("mass", 1.0),
    "Hz": ("hz", 1.0),
    "GB": ("gb", 1.0),
    "MB": ("mb", 1.0),
    "characters": ("count", 1.0),
    "points": ("count", 1.0),
    "rows": ("count", 1.0),
    "times": ("count", 1.0),
}
NUMBER_WITH_UNIT = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*("
    + "|".join(sorted((re.escape(u) for u in UNITS), key=len, reverse=True))
    + r")(?![\w/])"
)


def family_of(name: str) -> tuple[str, float] | None:
    upper = name.upper()
    for suffix, family, factor in SUFFIXES:
        if upper.endswith(suffix):
            return family, factor
    return None


def constant_value(node: ast.expr) -> float | None:
    try:
        value = eval(compile(ast.Expression(node), "const", "eval"), {"__builtins__": {}}, {})
    except Exception:  # noqa: BLE001 - not a constant expression
        return None
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


@functools.cache
def product_numbers() -> tuple[frozenset[tuple[str, float]], frozenset[float]]:
    """(family, value in the family's base unit) for every numeric constant whose name carries a
    unit (a module constant or class attribute of `backend/`, a configuration default, a
    `const NAME = n` of `frontend/src`), and every numeric constant's value whatever its name
    (the counts: 40 characters, 500 points)."""
    typed: set[tuple[str, float]] = set()
    plain_values: set[float] = set()

    def add(name: str, value: float) -> None:
        plain_values.add(round(value, 9))
        family = family_of(name)
        if family:
            typed.add((family[0], round(value * family[1], 9)))
        if re.search(r"FACTOR|FRACTION|RATIO", name.upper()):  # 1.20 is "120 %"
            typed.add(("percent", round(value * 100, 9)))

    for tree in backend_trees().values():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):  # `limit_ceilings_deg=((-360.0, 360.0), ...)`
                for keyword in node.keywords:
                    if keyword.arg and family_of(keyword.arg):
                        for inner in ast.walk(keyword.value):
                            value = constant_value(inner)
                            if value is not None:
                                add(keyword.arg, value)
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                value = constant_value(node.value)
                if isinstance(target, ast.Name) and value is not None:
                    add(target.id, value)
            elif (
                isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value
            ):
                value = constant_value(node.value)
                if value is None and isinstance(node.value, ast.Call):
                    for keyword in node.value.keywords:
                        if keyword.arg == "default":
                            value = constant_value(keyword.value)
                    if value is None and node.value.args:
                        value = constant_value(node.value.args[0])
                if value is not None:
                    add(node.target.id, value)
    for path in sorted((ROOT / "frontend" / "src").rglob("*.ts*")):
        if "node_modules" in path.parts:
            continue
        for match in re.finditer(
            r"const ([A-Za-z_0-9]+)(?::[^=]+)? = (-?[\d_.]+)(?: ?\* ?([\d_.]+))?;",
            path.read_text(encoding="utf-8"),
        ):
            value = float(match.group(2).replace("_", ""))
            if match.group(3):
                value *= float(match.group(3).replace("_", ""))
            add(match.group(1), value)
    for path in sorted((ROOT / "frontend" / "src").rglob("*.css")):
        for match in re.finditer(
            r"min-(?:width|height): (\d+)px", path.read_text(encoding="utf-8")
        ):
            add("css_min_px", float(match.group(1)))
    return frozenset(typed), frozenset(plain_values)


# The numbers the guides write that are not a named constant of the product, each with why.
PROSE_NUMBERS: dict[tuple[str, str], str] = {
    ("0.8", "s"): "an example in a quoted line of the page (a plan's duration), not a limit",
    ("12.5", "mm/s"): "25 % of the 50 mm/s... of the tool cap: arithmetic in a quoted example",
    ("62.5", "mm/s"): "25 % of the tool speed cap 250 mm/s: arithmetic in a quoted example",
    ("4.5", "deg/s"): "25 % of the joint speed cap 18 deg/s: arithmetic in a quoted example",
    (
        "14.9",
        "deg/s",
    ): "the slowest joint's speed at 100 % with the default 200 mm reach: derived by the motion model, not stored",  # noqa: E501
    ("300", "mm/s"): "1.2 times the default tool cap of 250 mm/s: arithmetic on two constants",
    (
        "1",
        "millisecond",
    ): "a figure measured in a test (ruling 124(f): 1 ms with the reserved Stop connection), not a constant",  # noqa: E501
    (
        "1.3",
        "seconds",
    ): "the Stop delay of ruling 124(b), measured at up to 1.17 s and rounded up: not a named constant (M7 14.2 rule 5 lists 1.3 s as one; there is none)",  # noqa: E501
    (
        "1.2",
        "kg",
    ): "the gripper's mass in the maker's manual, an open question for the owner (ruling 117(e)), not the product's value",  # noqa: E501
    ("6", "deg"): "twice the 3 deg margin: arithmetic on the margin constant",
    (
        "12",
        "seconds",
    ): "advice: the drift check needs 10 s, the guide asks for 12 s so that the recording has margin",  # noqa: E501
    ("20", "minutes"): "an estimate of how long the bench tests take on this PC",
}


def doc_numbers() -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for name in GUIDES:
        text = unfenced(doc(name))
        for match in NUMBER_WITH_UNIT.finditer(text):
            found.setdefault((match.group(1), match.group(2)), []).append(name)
        for match in re.finditer(r"(\d+) by (\d+) px", text):  # "1280 by 720 px"
            for number in match.groups():
                found.setdefault((number, "px"), []).append(name)
    return found


def findings_5() -> set[str]:
    typed, plain_values = product_numbers()
    problems = set()
    for (number, unit), where in doc_numbers().items():
        family, factor = UNITS[unit]
        value = round(float(number) * factor, 9)
        if (family, value) in typed or (family == "count" and value in plain_values):
            continue
        if (number, unit) not in PROSE_NUMBERS:
            problems.add(f"{number} {unit} ({where[0]})")
    return problems


def test_rule_5_the_prose_numbers_are_each_still_in_a_guide_and_still_not_a_constant() -> None:
    """A prose number that the guides no longer write, or that has become a product constant,
    leaves the list."""
    typed, _ = product_numbers()
    written = doc_numbers()
    stale = []
    for number, unit in PROSE_NUMBERS:
        family, factor = UNITS[unit]
        value = round(float(number) * factor, 9)
        if (number, unit) not in written:
            stale.append(f"{number} {unit}: no longer written")
        elif (family, value) in typed:
            stale.append(f"{number} {unit}: is a product constant now")
    assert not stale, stale
    assert all(reason.strip() for reason in PROSE_NUMBERS.values())


def test_rule_5_every_number_with_a_unit_is_a_product_constant_or_a_prose_number() -> None:
    typed, _ = product_numbers()
    assert len(typed) >= 80, len(typed)
    assert len(doc_numbers()) >= 60
    settle("5", findings_5())


# -- rule 6: configuration keys -------------------------------------------------------------------


def config_paths() -> tuple[set[str], set[str]]:
    """(the dotted paths, the leaf names) of the configuration model; a tuple of models is `[]`."""
    paths: set[str] = set()

    def walk(model: type[BaseModel], prefix: str) -> None:
        for name, field in model.model_fields.items():
            path = f"{prefix}{name}"
            paths.add(path)
            for arg in _models_in(field.annotation):
                walk(arg, f"{path}[]." if _is_sequence(field.annotation) else f"{path}.")

    walk(Config, "")
    return paths, {p.split(".")[-1].removesuffix("[]") for p in paths}


def _models_in(annotation: Any) -> list[type]:
    found = []
    stack = [annotation]
    while stack:
        current = stack.pop()
        if isinstance(current, type) and issubclass(current, BaseModel):
            found.append(current)
        stack.extend(get_args(current))
    return found


def _is_sequence(annotation: Any) -> bool:
    return any(
        getattr(a, "__origin__", None) is tuple or a is tuple
        for a in [annotation, *get_args(annotation)]
    )


KEY_WORD = re.compile(r"`([a-z][a-z0-9_]*(?:\[\])?(?:\.[a-z][a-z0-9_]*(?:\[\])?)*)`")
TOP_KEYS = ("config_version", "server", "limits", "recording", "robots", "simulator")
# Backticked words of the guides that look like keys and are not: file names, codes, commands.
NOT_KEYS = frozenset(
    {"config.yaml", "server.json", "phase.json", "git", "pip", "venv", "node", "npm"}
)


def findings_6_names() -> set[str]:
    """A dotted token that starts at a top key must be a path of the model; a bare token inside
    setup guide section 4 that is a key of a model nowhere is not a key (a bare token elsewhere is
    a code, a command or a word, which this rule cannot tell from a key)."""
    paths, leaves = config_paths()
    problems = set()
    section4 = numbered_sections("setup-guide.md")[4]
    for name in GUIDES:
        text = unfenced(doc(name))
        for match in KEY_WORD.finditer(text):
            token = match.group(1)
            if token in NOT_KEYS or token.endswith((".yaml", ".json", ".md", ".bat")):
                continue
            top = token.split(".")[0].removesuffix("[]")
            plain_paths = {p.replace("[]", "") for p in paths}
            if "." in token and top in TOP_KEYS and token.replace("[]", "") not in plain_paths:
                problems.add(f"{name}: {token}")
    for match in KEY_WORD.finditer(section4):
        token = match.group(1)
        unknown = "." not in token and token not in leaves
        keylike = "_" in token and not token.startswith(("scripts", "phase"))
        if unknown and keylike and token not in NOT_KEYS | config_literal_values():
            problems.add(f"setup-guide.md section 4: {token}")
    return problems


def config_literal_values() -> set[str]:
    """The values of every `Literal[...]` field of the model (`above_normal`, `dh_ag145`, ...)."""
    values: set[str] = set()
    stack: list[Any] = [Config]
    seen: set[Any] = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        if hasattr(current, "model_fields"):
            stack += [f.annotation for f in current.model_fields.values()]
        values |= {a for a in get_args(current) if isinstance(a, str)}
        stack += [a for a in get_args(current) if not isinstance(a, str)]
    return values


def example_keys() -> set[str]:
    """Every key of `config.example.yaml`, by its leaf name (a comment is not a key)."""
    keys = set()
    for line in (ROOT / "config.example.yaml").read_text(encoding="utf-8").splitlines():
        found = re.match(r"\s*(?:- )?([a-z_0-9]+):", line)
        if found and not line.lstrip().startswith("#"):
            keys.add(found.group(1))
    return keys


def findings_6_example() -> set[str]:
    """Every key of `config.example.yaml` is described in setup guide section 4: its name stands
    in the section, in backticks or in words (`id` and `name`: as "id" and "name")."""
    section = numbered_sections("setup-guide.md")[4]
    return {
        f"{key}"
        for key in sorted(example_keys())
        if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])", section)
    }


def test_rule_6_the_model_and_the_example_are_read() -> None:
    paths, leaves = config_paths()
    assert {"server.port", "robots[].payload.mass_kg", "robots[].reserve_stop_connection"} <= paths
    assert {"idle_disable_s", "reach_mm", "straight_line_motion"} <= leaves
    assert len(example_keys()) >= 20


def test_rule_6_every_configuration_key_the_guides_name_exists() -> None:
    settle("6a", findings_6_names())


def test_rule_6_every_key_of_config_example_yaml_is_described_in_setup_section_4() -> None:
    settle("6b", findings_6_example())


# -- rule 7: command lines, scripts and cross-references ------------------------------------------


@functools.cache
def parsers() -> dict[str, Any]:
    return {t: importlib.import_module(f"backend.tools.{t}")._parser() for t in TOOLS}


PLACEHOLDERS = {"N": "1", "X": "1.0", "FILE": "x.zip", "ID": "cr3", "PATH": "x", "SECONDS": "1"}


def command_spans(text: str) -> list[tuple[str, bool]]:
    """(the span, whether it is a fenced line) of every code span and every fenced line."""
    spans: list[tuple[str, bool]] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif fenced:
            spans.append((line.strip(), True))
        else:
            spans += [(s, False) for s in re.findall(r"`([^`]+)`", line)]
    return spans


def command_lines(text: str) -> list[tuple[str, list[str]]]:
    """(tool, argv) of every `scripts\\NAME.bat ARGS`, `scripts/NAME.sh ARGS` or
    `python -m backend.tools.NAME ARGS` that stands alone in a code span or a fenced line, with
    its brackets taken out and the placeholders of the documents given a value. A span with `...`
    in it is not a full command line. A bare script with no arguments is parsed as well."""
    found = []
    for span, fenced in command_spans(text):
        match = re.fullmatch(
            r"(?:scripts[\\/](\w+)\.(?:bat|sh)|(?:\.venv\\Scripts\\)?python -m backend\.tools\.(\w+))(?:\s+(.*))?",  # noqa: E501
            span.strip(),
        )
        if not match or "..." in span:
            continue
        tool = match.group(1) or match.group(2)
        if tool not in TOOLS:
            continue
        words = (match.group(3) or "").replace("[", " ").replace("]", " ").split()
        if not words and not fenced:
            continue  # a script named in a sentence is a name, not a command line
        if tool == "characterise" and words in ([], ["report"], ["apply"]):
            continue  # a subcommand named in a sentence is not a command line
        if any(w.startswith(("<", "{")) for w in words):
            words = [w for w in words if not w.startswith(("<", "{"))]
        found.append((tool, [PLACEHOLDERS.get(w, w) for w in words]))
    return found


def parse_fails(tool: str, argv: list[str]) -> bool:
    """The tool's parser refuses the line. A line that ends in an option that wants a value (a
    sentence naming `--to`) is tried once with a value."""

    def refused(words: list[str]) -> bool:
        with contextlib.redirect_stderr(io.StringIO()), contextlib.suppress(SystemExit):
            parsers()[tool].parse_args(words)
            return False
        return True

    return refused(argv) and not (argv and argv[-1].startswith("--") and not refused([*argv, "1"]))


def findings_7_commands() -> set[str]:
    problems = set()
    for name in GUIDES:
        for tool, argv in command_lines(doc(name)):
            if parse_fails(tool, argv):
                problems.add(f"{name}: {tool} {' '.join(argv)}")
    return problems


def findings_7_scripts() -> set[str]:
    """Every script and module a guide names exists, a script with its twin."""
    problems = set()
    for name in GUIDES:
        text = doc(name)
        for script in sorted(set(re.findall(r"scripts[\\/]([A-Za-z0-9_]+)\.(?:bat|sh)", text))):
            for suffix in ("bat", "sh"):
                if not (ROOT / "scripts" / f"{script}.{suffix}").is_file():
                    problems.add(f"{name}: scripts/{script}.{suffix}")
        for module in sorted(set(re.findall(r"backend\.tools\.(\w+)", text))):
            if not (ROOT / "backend" / "tools" / f"{module}.py").is_file():
                problems.add(f"{name}: backend/tools/{module}.py")
        for target in sorted(set(re.findall(r"`(docs/[A-Za-z0-9_./-]+\.md)`", text))):
            if not (ROOT / target).is_file():
                problems.add(f"{name}: {target}")
        for script in sorted(set(re.findall(r"(?<![\w\\/.])([a-z_0-9]+)\.bat\b", text))):
            if not (ROOT / "scripts" / f"{script}.bat").is_file() and script not in {
                "start",
                "test",
            }:
                problems.add(f"{name}: {script}.bat")
    return problems


def runbook_checks() -> dict[int, set[int]]:
    return {
        n: {int(m.group(1)) for line in lines if (m := CHECK.match(line))}
        for n, lines in phases().items()
    }


def runbook_prepare_steps() -> dict[int, set[int]]:
    out: dict[int, set[int]] = {}
    for number, lines in phases().items():
        steps: set[int] = set()
        inside = False
        for line in lines:
            if line.startswith("### "):
                inside = line.strip() == "### Prepare"
            elif inside and (m := re.match(r"(\d+)\. ", line)):
                steps.add(int(m.group(1)))
        out[number] = steps
    return out


DOC_OF = (
    (r"operator guide|operator-guide", "operator-guide.md"),
    (r"setup guide|setup-guide", "setup-guide.md"),
    (r"troubleshooting", "troubleshooting.md"),
)
SECTION_REF = re.compile(
    r"(?<![\w.])(?:sections?) (\d+)(?:(?:,| and| to) (\d+))?(?:(?:,| and| to) (\d+))?"
    r"(?!\.\d)"
)


def findings_7_references() -> set[str]:
    """Every "section N" resolves in the document it points to: the one named just before it
    (`docs/NAME.md`, "the operator guide", "troubleshooting") or the document it stands in. A
    reference to `PLAN.md`, the architecture documents or the task files is not followed here
    (`test_architecture_docs.py` and the reviewers read those). Every "Phase N, check M" and
    "Phase N, Prepare step M" resolves in the runbook."""
    problems = set()
    for name in GUIDES:
        text = plain(unfenced(doc(name)))
        for match in SECTION_REF.finditer(text):
            before = text[max(0, match.start() - 70) : match.start()]
            after = text[match.end() : match.end() + 40]
            target = name
            if re.search(
                r"PLAN\.md|architecture|\b(core|api|motion|tools|session|gripper|protocol|preflight|fake-robot|testing|ui)\.md|M\d[\w-]*\.md|task file",  # noqa: E501
                before[-45:],
            ):
                continue
            for pattern, other in DOC_OF:
                if re.search(pattern, before[-60:] + " " + after[:30], re.I) and other != name:
                    target = other
            sections = numbered_sections(target)
            for group in match.groups():
                if group and int(group) not in sections:
                    around = text[match.start() - 30 : match.end() + 20]
                    problems.add(f"{name}: section {group} of {target}: ...{around}")
        checks = runbook_checks()
        steps = runbook_prepare_steps()
        for phase, kind, number in re.findall(
            r"Phase (\d)(?:,| ,)? (check|Prepare step) (\d+)", text
        ):
            pool = checks if kind == "check" else steps
            if int(number) not in pool.get(int(phase), set()):
                problems.add(f"{name}: Phase {phase}, {kind} {number}")
        for phase, numbers in re.findall(r"Phase (\d),? checks ((?:\d+(?:, | and | to )?)+)", text):
            for number in re.findall(r"\d+", numbers):
                if int(number) not in checks.get(int(phase), set()):
                    problems.add(f"{name}: Phase {phase}, check {number}")
    return problems


def test_rule_7_the_collectors_see_command_lines_and_references() -> None:
    lines = [c for n in GUIDES for c in command_lines(doc(n))]
    assert len(lines) >= 20, len(lines)
    assert {tool for tool, _ in lines} >= {"phase", "doctor", "setup", "update"}
    assert len(parsers()) == len(TOOLS)
    assert sum(len(SECTION_REF.findall(plain(doc(n)))) for n in GUIDES) >= 30


def test_rule_7_every_command_line_parses_with_the_tools_own_parser() -> None:
    settle("7a", findings_7_commands())


def test_rule_7_every_script_named_exists_with_its_twin() -> None:
    settle("7b", findings_7_scripts())


def test_rule_7_every_cross_reference_resolves() -> None:
    settle("7c", findings_7_references())


# -- rule 8: the forbidden sentences --------------------------------------------------------------

DRAG_WORD = re.compile(r"\bdrag\b", re.I)
HELD_ARM = re.compile(
    r"\b(arm|robot)\b[^.]{0,30}\b(is|stays|remains|was|are)\b[^.]{0,12}\bheld\b"
    r"|\bheld (in place|in position|up|by the brakes)\b",
    re.I,
)
HAND_BETWEEN = re.compile(
    r"\bhand\b[^.]{0,50}\b(between the jaws|between the fingers|under the (object|arm|gripper))\b"
    r"|\b(between the jaws|between the fingers)\b[^.]{0,40}\bhand\b",
    re.I,
)
FORBIDDING = re.compile(
    r"\b(not|never|no one|nobody|nothing|without|keep (your|a) hand out|do not|don't|must not|"
    r"stay out|out of|nor|neither)\b",
    re.I,
)
STOP_ALWAYS = re.compile(r"\bStop always works\b|\bStop works every time\b", re.I)
DEAD_MAN = re.compile(r"dead[- ]?man", re.I)


def logical_lines(text: str) -> list[str]:
    """The text as the reader sees it: a wrapped paragraph or list item is one unit, a table row
    is one unit, a heading is one unit."""
    units: list[str] = []
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        starts = bool(re.match(r"(?:[-*|>#]|\d+[a-z]*\d*\. )", stripped))
        if not stripped:
            current = None
        elif current is None or starts:
            current = re.sub(r"^[>#*|-]+\s*", "", stripped)
            units.append(current)
        else:
            current += " " + stripped
            units[-1] = current
    return units


def forbidden_in(text: str) -> list[tuple[str, str]]:
    """(the rule, the sentence) of each forbidden sentence in a text. A sentence that denies what
    the rule forbids ("is not a safety function", "never put a hand between the jaws") is allowed:
    the rule is about saying it, not about forbidding it."""
    out = []
    pieces = [s for unit in logical_lines(text) for s in sentences(unit)]
    for sentence in pieces:
        denied = bool(NEGATION.search(sentence))
        if SOFTWARE_STOP.search(sentence) and SAFETY_WORD.search(sentence) and not denied:
            out.append(("software Stop as a safety function", sentence))
        if STOP_ALWAYS.search(sentence):
            out.append(("Stop always works", sentence))
        if DRAG_WORD.search(sentence) and HELD_ARM.search(sentence) and not denied:
            out.append(("the arm held in drag mode", sentence))
        if HAND_BETWEEN.search(sentence) and not FORBIDDING.search(sentence):
            out.append(("a hand between the jaws or under the object or the arm", sentence))
        if DEAD_MAN.search(sentence) and not denied:
            out.append(("dead-man", sentence))
    return out


def findings_8() -> set[str]:
    problems = set()
    for name in GUIDES:
        for rule, sentence in forbidden_in(unfenced(doc(name))):
            problems.add(f"{name[:3]} {rule[:20]}: {sentence[:40]}")
    for (table, key), value in ts_tables().items():
        for rule, _ in forbidden_in(value or ""):
            problems.add(f"{table}.{key}: {rule[:20]}")
    return problems


def test_rule_8_the_forbidden_sentences_are_found_when_planted() -> None:
    """The matcher itself, on sentences written for the purpose."""
    cases = {
        "The Stop button is a safety function.": "software Stop as a safety function",
        "Stop always works in every tab.": "Stop always works",
        "In drag mode the arm is held by the operator.": "the arm held in drag mode",
        "Put your hand between the jaws to check.": "a hand between the jaws or under the object or the arm",  # noqa: E501
        "Hold-to-run is a dead-man switch.": "dead-man",
    }
    for sentence, rule in cases.items():
        assert rule in [r for r, _ in forbidden_in(sentence)], sentence
    for sentence in (
        "The Stop button is not a safety function.",
        "Never put a hand between the jaws.",
        "Hold-to-run is not a dead-man switch.",
    ):
        assert not forbidden_in(sentence), sentence


def test_rule_8_no_guide_and_no_word_table_says_a_forbidden_sentence() -> None:
    assert len(ts_tables()) >= 60
    settle("8", findings_8())


# -- rule 9: the stale phrases --------------------------------------------------------------------

# (the phrase, the ruling that made it false, the pattern). M7 14.2 gives these; nothing else is
# stale here.
STALE = (
    (
        "a dialog that closes by itself",
        "136(d)",
        r"(?:dialog|confirmation)[^.]{0,80}\bcloses? (?:by itself|itself|on its own|automatically)",
    ),
    (
        "the jaws were not moved",
        "136(f)",
        r"jaws (?:were|have been|had been) not moved|did not move the jaws",
    ),
    (
        "flipping open_at_1000 as a remedy",
        "131(e)",
        r"(?=.*open_at_1000)(?=.*\b(?:set|change|flip|switch|toggle|other value|opposite)\b)",
    ),
    ("Stop always works", "131(e)", r"Stop always works"),
    ("a Stop delay of 1.1 s", "124(b)", r"\b1\.1 ?(?:s\b|seconds?)"),
    (
        "the gripper reconnects, or its master is re-created, by the dashboard",
        "117(a)",
        r"(?:gripper|Modbus master|master)[^.]{0,50}\b(?:reconnects|is re-?created|is created again|re-?creates)\b",  # noqa: E501
    ),
    ("hand-over of a Stop command between connections", "127(a)", r"\bhand-?over\b|handed over"),
    (
        "the arm held in drag mode",
        "131(e)",
        r"drag[^.]{0,80}\b(?:arm|robot)\b[^.]{0,30}\bheld\b|\bheld\b[^.]{0,30}\bin drag mode",
    ),
    (
        "CI as the gate",
        "70",
        r"\bCI\b[^.]{0,60}\b(?:gate|must pass|is green)\b|\bgate\b[^.]{0,40}\bCI\b|GitHub Actions",
    ),
)


def findings_9() -> set[str]:
    problems = set()
    for name in GUIDES:
        for unit in logical_lines(unfenced(doc(name))):
            for sentence in sentences(unit):
                for _, ruling, pattern in STALE:
                    if re.search(pattern, sentence, re.I) and not NEGATION.search(sentence):
                        problems.add(f"{name[:3]} {ruling}: {sentence[:55]}")
    return problems


def test_rule_9_the_patterns_find_the_phrases_when_planted() -> None:
    planted = {
        "The dialog closes by itself after a second.": 0,
        "The jaws were not moved.": 1,
        "Flip open_at_1000 and Home again.": 2,
        "Set open_at_1000 to the other value in config.yaml.": 2,
        "A Stop waits 1.1 seconds behind the exchange.": 4,
        "The gripper reconnects after a restart.": 5,
        "CI is the gate for every merge.": 8,
    }
    for sentence, index in planted.items():
        assert re.search(STALE[index][2], sentence, re.I), sentence


def test_rule_9_no_stale_phrase_occurs() -> None:
    settle("9", findings_9())


def test_every_exception_has_a_reason_that_is_written_down() -> None:
    for rule, entries in EXCEPTIONS.items():
        assert rule in WHY, rule
        for key, reason in entries.items():
            assert reason in EXCEPTION_WHY, (key, reason)
    assert all(text.strip() for text in (*WHY.values(), *EXCEPTION_WHY.values()))


def test_the_guides_are_all_present_and_not_empty() -> None:
    for name in GUIDES:
        assert len(doc(name).splitlines()) > 200, name
