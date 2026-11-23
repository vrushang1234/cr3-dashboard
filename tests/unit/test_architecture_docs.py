"""T7.10: the architecture documents in step with the product and with the rulings (M7 4.2, 3, 4.3).

The architect (T7.2) is bringing `docs/architecture/` in step with rulings 118 to 148 while this
file is written, so it was written from the task file (the table of M7 4.2, the acceptance of
T7.1 and T7.2, section 4.3) and run against the documents as they were on `main`. The product's
side of each comparison is read from the product: the event union of the API models, the control
operations, the fault attributes and the snapshot dataclass of the fake robot, the dataclass
fields of the core's facts, the constants of the monitors and the Stop sequence, the strings of
the tools. Nothing the product has is typed into a test.

Findings are kept as in `test_guides_whole.py`: the set a check finds is compared with `KNOWN`; a
finding that is not listed fails, an entry that is no longer found fails ("corrected: remove it").
Each check below says what it matches. A check whose document does not exist yet (`ui.md`,
`testing.md`) finds one thing, that the file is missing, and nothing else until it is there.

What a machine cannot say about these documents is left to the reviewers: whether a rule is
described correctly (only that the names the product has are named where the ruling says they must
be), and whether a sentence is clear.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import re
from collections.abc import Iterable
from pathlib import Path
from typing import get_args

from backend.api import models
from backend.core import external, procstat, robot_core, state_machine
from backend.core.end_effector import EndEffectorFacts
from backend.safety import monitors, stop
from backend.sim import records as sim_records
from backend.tools import check_path, preflight
from tests.unit import test_guides_whole as guides

ROOT = Path(__file__).resolve().parents[2]
ARCH = ROOT / "docs" / "architecture"
TASK_FILE = ROOT / "docs" / "tasks" / "M7-hardening.md"

# What each rule finds on `main` today (the documents of T7.1 and T7.2 are merged; what remains is
# listed in `KNOWN` with its reason). See the module docstring.
WHY: dict[str, str] = {
    "events": "api.md and the event union disagree",
    "fake": "the fake robot has it, fake-robot.md does not (or the other way round)",
    "core62": "ruling 118(a) is not in core.md 6.2",
    "core72": "rulings 121(a), 124(c) are not in core.md 7.2",
    "motion10": "rulings 125(a), 125(d) are not in motion.md 10",
    "stop": "a constant of the Stop sequence that core.md 4.4, 7.3 and motion.md 12 do not name",
    "job": "rulings 134(a), 134(d), 137(a) are not in gripper.md 4",
    "checkpath": "rulings 118(c), 119, 129(d): a refusal or limit of check_path that tools.md 12 "
    "does not give",
    "suspend": "ruling 147 is not in tools.md 10",
    "m7add": "M7 4.3, 12.1: preflight.py prints a line that preflight.md does not give",
    "testing_numbers": "a number of the task file's sections 5, 6, 8, 9 that testing.md lacks",
    "testing": "T7.2: testing.md",
    "ui": "T7.1: ui.md",
    "readme": "T7.1, T7.2: the README's index",
    "refs": "a section reference that does not resolve",
}
# Known today: T7.16g (BOARD.md ruling 179) gave the fake robot the record `feedback_samples()` and
# its control operation, and the fault `feedback_jitter_s`; fake-robot.md 2 and 6 name them when
# it is brought in step.
KNOWN: dict[str, frozenset[str]] = {
    "fake": frozenset({"control op feedback_samples", "fault feedback_jitter_s"})
}
EXCEPTION_WHY: dict[str, str] = {}
EXCEPTIONS: dict[str, dict[str, str]] = {}


def settle(rule: str, found: Iterable[str]) -> None:
    guides.settle_in(KNOWN, EXCEPTIONS, rule, found)


# -- reading --------------------------------------------------------------------------------------


@functools.cache
def adoc(name: str) -> str:
    return (ARCH / name).read_text(encoding="utf-8")


def have(name: str) -> bool:
    return (ARCH / name).is_file()


def arch_names() -> list[str]:
    return sorted(p.name for p in ARCH.glob("*.md"))


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("`", "").replace("*", "")).strip()


HEADING = re.compile(r"^(#{2,4}) (\d+(?:\.\d+)*)\.?\s", re.M)


@functools.cache
def section_numbers(name: str) -> frozenset[str]:
    """The numbers of the numbered headings of a document (`4`, `4.2`)."""
    return frozenset(m.group(2) for m in HEADING.finditer(adoc(name)))


def section_text(name: str, number: str) -> str:
    """The text of a numbered section (`7.2` runs to the next heading of the same or a higher
    level; `7` runs to the next `## `)."""
    text = adoc(name)
    level = 2 if "." not in number else 3
    pattern = rf"^#{{{level}}} {re.escape(number)}\.?\s.*?(?=^#{{2,{level}}} |\Z)"
    match = re.search(pattern, text, re.M | re.S)
    return match.group(0) if match else ""


def mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", text) is not None


# -- the product's side ----------------------------------------------------------------------------


def event_kinds() -> list[str]:
    """The `kind` of every member of the API's event union."""
    union = get_args(models.Event)[0]
    return sorted(get_args(member.model_fields["kind"].annotation)[0] for member in get_args(union))


def control_ops() -> set[str]:
    """Every operation the fake robot's control API handles: the strings `op` is compared with
    in `handle_request`."""
    path = ROOT / "backend" / "sim" / "control.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    handler = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "handle_request"
    )
    ops: set[str] = set()
    for node in ast.walk(handler):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "op"
        ):
            for comparator in node.comparators:
                ops |= {
                    c.value
                    for c in ast.walk(comparator)
                    if isinstance(c, ast.Constant) and isinstance(c.value, str)
                }
    return ops


def fault_names() -> set[str]:
    """The attributes `Faults.reset` gives their defaults."""
    tree = ast.parse((ROOT / "backend" / "sim" / "faults.py").read_text(encoding="utf-8"))
    reset = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "reset" and n.args.args[0].arg == "self"
    )
    return {
        t.attr
        for n in ast.walk(reset)
        if isinstance(n, ast.AnnAssign | ast.Assign)
        for t in ([n.target] if isinstance(n, ast.AnnAssign) else n.targets)
        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
    }


def snapshot_fields() -> set[str]:
    return {f.name for f in dataclasses.fields(sim_records.FakeRobotSnapshot)}


# -- api.md: nineteen event kinds -----------------------------------------------------------------

NUMBER_WORDS = {
    17: "seventeen",
    18: "eighteen",
    19: "nineteen",
    20: "twenty",
    21: "twenty-one",
    22: "twenty-two",
}


def findings_event_kinds() -> set[str]:
    """api.md says the number of event kinds the union has, in words, and names every kind in its
    table; it does not say another number."""
    text = flat(adoc("api.md"))
    kinds = event_kinds()
    problems = set()
    word = NUMBER_WORDS[len(kinds)]
    if not re.search(rf"\ball {word}\b|\b{word} event kinds|\b{word} rows", text):
        problems.add(f"api.md does not say that there are {word} event kinds")
    for other, other_word in NUMBER_WORDS.items():
        said = rf"\b{other_word} (event kinds|rows|kinds|members)\b|\ball {other_word}\b"
        if other != len(kinds) and re.search(said, text):
            problems.add(f"api.md says {other_word} event kinds; the product has {word}")
    table = adoc("api.md")
    for kind in kinds:
        if not re.search(rf"^\| `{kind}` \|", table, re.M):
            problems.add(f"api.md: no table row for the event kind `{kind}`")
    return problems


# -- fake-robot.md: every control, fault and snapshot field ----------------------------------------


def findings_fake_robot() -> set[str]:
    text = adoc("fake-robot.md")
    problems = set()
    for op in sorted(control_ops()):
        if not mentions(text, op):
            problems.add(f"control op {op}")
    for fault in sorted(fault_names()):
        if not mentions(text, fault):
            problems.add(f"fault {fault}")
    for field in sorted(snapshot_fields()):
        if not mentions(text, field):
            problems.add(f"snapshot field {field}")
    # and the other way round: an attribute or an operation the document tables that is not there
    section6 = section_text("fake-robot.md", "6")
    tabled = set(re.findall(r"^\| `([a-z_0-9]+)` \|", section6, re.M))
    for name in sorted(tabled - fault_names() - {"reset"}):
        problems.add(f"section 6 tables `{name}`, which is not a fault of the fake robot")
    return problems


# -- core.md, motion.md, gripper.md: what the rulings added ---------------------------------------


def findings_core_external() -> set[str]:
    """Ruling 118(a): while drag mode is ours the detector keeps the previous values it compares
    (the fields of its `PreviousFacts` record), and core.md 6.2's paragraph "Drag mode of ours" says
    so: it says they are kept, and names each (`robot_mode` as "mode")."""
    # the paragraph "Drag mode of ours" and the paragraph(s) of the section that cite ruling 118(a)
    # (the document says it in the paragraph that follows)
    paragraphs = section_text("core.md", "6.2").split("\n\n")
    text = flat(
        " ".join(p for p in paragraphs if p.startswith("**Drag mode of ours") or "118(a)" in p)
    )
    problems = set()
    if not re.search(r"\b(previous|kept|keeps|comparison)\b", text):
        problems.add("core.md 6.2: 'Drag mode of ours' does not say the previous values are kept")
    for f in dataclasses.fields(external.PreviousFacts):
        if not mentions(text, f.name) and not mentions(text, f.name.removeprefix("robot_")):
            problems.add(f"core.md 6.2: 'Drag mode of ours' does not name `{f.name}`")
    return problems


def findings_drag_settle() -> set[str]:
    """Rulings 121(a), 124(c): core.md 7.2 (the state derivation) names the input that opens the
    settle window after drag mode: the settle field of the state machine's inputs."""
    section = section_text("core.md", "7.2")
    fields = [
        f.name
        for f in dataclasses.fields(state_machine.StateInputs)
        if "drag" in f.name and "settle" in f.name
    ]
    return {f"core.md 7.2: no `{name}`" for name in fields if not mentions(section, name)}


def findings_stall_rule() -> set[str]:
    """Rulings 125(a), 125(d): motion.md 10 describes the stall rule with the tracking lag in
    its window, and names the monitors' stall constants."""
    section = section_text("motion.md", "10")
    problems = {
        f"motion.md 10: no `{name}`"
        for name in vars(monitors)
        if name.startswith("STALL_") and name.isupper() and not mentions(section, name)
    }
    if not re.search(r"\blag\b", flat(section), re.I):
        problems.add("motion.md 10: the stall window does not mention the lag")
    return problems


def findings_stop_sequence() -> set[str]:
    """Rulings 127, 135(a), 137(b), 137(d), 137(e): core.md 4.4 and 7.3 and motion.md 12 name the
    public timing constants of the Stop sequence and of the Stop channel: the `STOP_*` constants
    of the core and of the Stop module."""
    names = {
        n
        for module in (robot_core, stop)
        for n in vars(module)
        if n.startswith("STOP_") and n.isupper()
    }
    text = (
        section_text("core.md", "4.4")
        + section_text("core.md", "7.3")
        + section_text("motion.md", "12")
    )
    return {
        f"`{n}` is in none of core.md 4.4, 7.3, motion.md 12"
        for n in sorted(names)
        if not mentions(text, n)
    }


def findings_register_job() -> set[str]:
    """Rulings 134(a), 134(d), 137(a): gripper.md 4 says what a register job is tagged with: the
    numbers of `EndEffectorFacts` (the dashboard connection, the Stop latch, the stream)."""
    section = section_text("gripper.md", "4")
    words = flat(section).lower()
    return {
        f"gripper.md 4: no `{f.name}` (EndEffectorFacts)"
        for f in dataclasses.fields(EndEffectorFacts)
        if (f.name.endswith("_number") or f.name == "dashboard_connection")
        and not mentions(section, f.name)
        and f.name.replace("_", " ")
        .replace("stop latch", "latch")
        .replace("dashboard connection", "connection number")
        not in words
    }


# -- tools.md 12 and 10: the refusals of check_path, the words of suspend_server ------------------


def literal_pieces(tool: str, minimum: int = 25) -> set[str]:
    """The pieces of text a tool prints: its string constants, f-string pieces included, of at
    least `minimum` characters, that are not docstrings or `--help` texts."""
    tree = guides.backend_trees()[ROOT / "backend" / "tools" / f"{tool}.py"]
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.FunctionDef | ast.ClassDef) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr):
                skip.add(id(first.value))
        if isinstance(node, ast.Call):
            skip |= {
                id(k.value)
                for k in node.keywords
                if k.arg in {"help", "description", "epilog", "usage", "prog"}
            }
    pieces = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):  # an f-string: its text with the fields as `{}`
            skip |= {id(v) for v in node.values}
            text = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
            if len(text.replace("{}", "")) >= minimum:
                pieces.add(text.strip())
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = node.value.strip()
            if (
                len(text) >= minimum
                and not text.startswith(("python", "scripts"))
                and "\n" not in text
            ):
                pieces.add(text)
    return pieces


def piece_in(text: str, piece: str) -> bool:
    haystack = flat(text)
    parts = [p.strip(" .,;:") for p in re.split(r"\{[^}]*\}", flat(piece))]
    return all(p in haystack for p in parts if len(p) >= 12)


def refusals(tool: str) -> set[str]:
    """The message of every `PathRefused(...)` of a tool, an f-string with its fields as `{}`."""
    tree = guides.backend_trees()[ROOT / "backend" / "tools" / f"{tool}.py"]
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "PathRefused"
            and node.args
        ):
            arg = node.args[0]
            if isinstance(arg, ast.Constant):
                found.add(str(arg.value))
            elif isinstance(arg, ast.JoinedStr):
                found.add(
                    "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in arg.values)
                )
    return found


def states_value(section: str, name: str) -> bool:
    """The section gives the limit `name` of `check_path` as a number with its unit ("0.25 s",
    "20.0 mm", "20 mm"): the document states a limit by its value and its words, not by the name of
    the constant."""
    value = float(getattr(check_path, name))
    unit = name.rsplit("_", 1)[1].lower()
    forms = {repr(value), f"{value:g}"}
    text = flat(section)
    return any(
        re.search(rf"(?<![\d.]){re.escape(form)}(?![\d.]) ?{unit}\b", text) for form in forms
    )


def findings_check_path_refusals() -> set[str]:
    """Rulings 118(c), 119, 129(d): tools.md 12 names every refusal of `check_path` (every
    `PathRefused` of the tool; the pieces of a message around its fields, twelve characters or
    more, must stand in the section), and each of the tool's public limits."""
    section = section_text("tools.md", "12")
    problems = {
        f"tools.md 12: {p[:40]}" for p in sorted(refusals("check_path")) if not piece_in(section, p)
    }
    tree = guides.backend_trees()[ROOT / "backend" / "tools" / "check_path.py"]
    for node in tree.body:
        if isinstance(node, ast.AnnAssign | ast.Assign):
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if (
                isinstance(target, ast.Name)
                and target.id.isupper()
                and not target.id.startswith("_")
                and re.search(r"_(S|MM|DEG)$", target.id)
                and not mentions(section, target.id)
                and not states_value(section, target.id)
            ):
                problems.add(f"tools.md 12: no `{target.id}`")
    return problems


def findings_suspend_server() -> set[str]:
    """Ruling 147: tools.md 10 gives the words `suspend_server` prints at Ctrl+C."""
    section = section_text("tools.md", "10")
    return {
        f"tools.md 10: {p[:40]}"
        for p in sorted(literal_pieces("suspend_server", 20))
        if not piece_in(section, p)
    }


# -- M7 4.3 ---------------------------------------------------------------------------------------


def findings_m7_additions() -> set[str]:
    """`preflight.md` gains the refusal and the exit code of section 12.1; `session.md` 3 names
    the preflight among the holders of the robot lock; `core.md` 12 gains `server/process.json`
    once the product writes it (T7.6; checked only when the product has the name)."""
    problems = set()
    text = flat(adoc("preflight.md"))
    if not re.search(
        rf"\b(exit code|exits?) {preflight.EXIT_ROBOT_HELD}\b|\| {preflight.EXIT_ROBOT_HELD} \|",
        text,
    ):
        problems.add(
            f"preflight.md: no exit code {preflight.EXIT_ROBOT_HELD} for a held robot lock"
        )
    tree = guides.backend_trees()[ROOT / "backend" / "tools" / "preflight.py"]
    take = next(
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_take_robot_lock"
    )
    # the common message of a running server is given where the document points for it
    given = adoc("preflight.md") + section_text("session.md", "3") + section_text("tools.md", "1")
    for node in ast.walk(take):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and len(node.value) > 30
            and "\n" not in node.value
        ):
            piece = node.value
            if piece[0].isupper() and not piece_in(given, piece):
                problems.add(f"preflight.md: {piece[:40]}")
    if not re.search(r"preflight", section_text("session.md", "3"), re.I):
        problems.add("session.md 3: the preflight is not named among the holders of the robot lock")
    problems |= findings_process_json()
    return problems


def findings_process_json() -> set[str]:
    """`core.md` 12 gives the member `server/process.json` and what the product's `procstat` does:
    the sampling interval, the ring's capacity (as a number with its unit), `format_version`, and
    the name of the thread. The product's side is read from `backend/core/procstat.py`."""
    section = flat(section_text("core.md", "12"))
    problems = set()
    if "server/process.json" not in section:
        return {"core.md 12: no `server/process.json`"}
    member = section.split("server/process.json", 2)[-1]
    interval = f"{procstat.INTERVAL_S:g} s"
    if interval not in member:
        problems.add(f"core.md 12: the sampling interval ({interval}) of server/process.json")
    if f"{procstat.CAPACITY:,}" not in member and str(procstat.CAPACITY) not in member:
        problems.add(f"core.md 12: the ring of {procstat.CAPACITY} samples of server/process.json")
    if f"format_version {procstat.FORMAT_VERSION}" not in member.replace("`", ""):
        problems.add("core.md 12: the format_version of server/process.json")
    if "cr3-procstat" not in member:
        problems.add("core.md 12: the thread cr3-procstat")
    return problems


# -- T7.1 and T7.2: the documents that are to exist -----------------------------------------------


def outline_of_testing_md() -> list[str]:
    """The nine sections of `testing.md`, from the outline of M7 4.1."""
    text = TASK_FILE.read_text(encoding="utf-8")
    block = re.search(
        r"\*\*4\.1 `docs/architecture/testing\.md`\*\*.*?^\| Section.*?\n\|---.*?\n(.*?)\n\n",
        text,
        re.S | re.M,
    )
    assert block, "the outline of testing.md is gone from the M7 task file"
    return [row.split("|")[1].strip() for row in block.group(1).splitlines()]


def findings_testing_md() -> set[str]:
    if not have("testing.md"):
        return {"docs/architecture/testing.md does not exist"}
    sections = outline_of_testing_md()
    headings = re.findall(r"^## (\d+)\. (.*)$", adoc("testing.md"), re.M)
    problems = set()
    for row in sections:
        number, title = re.match(r"(\d+)\. (.*)", row).groups()  # type: ignore[union-attr]
        if not any(n == number and norm_title(title) in norm_title(t) for n, t in headings):
            problems.add(f"testing.md: no section {number}. {title}")
    return problems


def task_sections(numbers: Iterable[int]) -> str:
    """The text of the numbered `## N.` sections of the M7 task file."""
    text = TASK_FILE.read_text(encoding="utf-8")
    parts = re.split(r"^## (?=\d+\. |Appendix )", text, flags=re.M)
    wanted = {str(n) for n in numbers}
    return "\n".join(part for part in parts if part.split(".", 1)[0] in wanted)


def numbers_with_units(text: str) -> set[tuple[str, str]]:
    """Every number with a unit of `text`, in the form the guides' number check uses
    (`NUMBER_WITH_UNIT`); an inline code mark is dropped so that "`30 s`" is seen."""
    text = text.replace("`", "").replace(",", "")
    return {(m.group(1), m.group(2)) for m in guides.NUMBER_WITH_UNIT.finditer(text)}


def findings_testing_numbers() -> set[str]:
    """M7 4 acceptance (1): `testing.md` has every number of sections 6, 8 and 9 of the task file
    (and 5, the break catalogue's, as the architect's script covered): each number with a unit of
    those sections occurs in `testing.md`, as written or as the same quantity in another unit."""
    if not have("testing.md"):
        return set()
    have_pairs = numbers_with_units(adoc("testing.md"))
    have_values = {
        (guides.UNITS[u][0], round(float(n) * guides.UNITS[u][1], 9)) for n, u in have_pairs
    }
    problems = set()
    for number, unit in sorted(numbers_with_units(task_sections((5, 6, 8, 9)))):
        family, factor = guides.UNITS[unit]
        if (number, unit) not in have_pairs and (family, round(float(number) * factor, 9)) not in (
            have_values
        ):
            problems.add(f"testing.md: the number {number} {unit} of the task file is not there")
    return problems


def norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def page_sources() -> list[Path]:
    """The `.tsx` files of the built page: the gallery (`frontend/src/gallery/`) is a development
    page that the server does not serve (ui.md 1.1), so its test ids are not the page's."""
    src = ROOT / "frontend" / "src"
    return [p for p in sorted(src.rglob("*.tsx")) if "gallery" not in p.relative_to(src).parts]


def all_testids() -> tuple[set[str], list[re.Pattern[str]]]:
    """Every `data-testid` of the page, on any element (the literals, the templates as patterns):
    a table row may name the element around a control."""
    literal: set[str] = set()
    patterns: list[re.Pattern[str]] = []
    for path in page_sources():
        text = path.read_text(encoding="utf-8")
        literal |= set(re.findall(r'data-testid="([^"]+)"', text))
        # a field list that gives each field its test id: `{ id: 'payload-mass', label: ... }`
        literal |= set(re.findall(r"\bid: '([a-z0-9-]+)', label", text))
        for template in re.findall(r"data-testid=\{`([^`]+)`\}", text):
            patterns.append(template_pattern(template))
    return literal, patterns


def template_pattern(template: str) -> re.Pattern[str]:
    return re.compile(re.sub(r"\\\$\\\{[^}]*\\\}", "[a-z0-9-]+", re.escape(template)) + "$")


def interactive_testids() -> tuple[set[str], set[str]]:
    """(the literal `data-testid`s, the templates) of the interactive elements of the page."""
    literal: set[str] = set()
    templates: set[str] = set()
    pattern = re.compile(
        r"<(button|input|select|textarea|a|Button|PressButton|HoldButton|Select|NumberField|"
        r"TextField|Toggle|Slider|Checkbox|PositionSlider)\b([^>]*?)>",
        re.S,
    )
    for path in page_sources():
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            found = re.search(r'data-testid=(?:"([^"]+)"|\{`([^`]+)`\})', match.group(2))
            if found and found.group(1):
                literal.add(found.group(1))
            elif found:
                templates.add(found.group(2))
    return literal, templates


def findings_ui_md() -> set[str]:
    if not have("ui.md"):
        return {"docs/architecture/ui.md does not exist"}
    text = adoc("ui.md")
    problems = set()
    section5 = section_text("ui.md", "5")
    # the ids of the first column only (the other columns name the elements that show a refusal, a
    # dialog, a status); a placeholder such as `jog-jN-minus` is lower-cased to meet its template
    table_ids: set[str] = set()
    for row in re.findall(r"^\|[^\n]*$", section5, re.M):
        first = row.split("|")[1]
        table_ids |= {i.lower() for i in re.findall(r"`([A-Za-z0-9][A-Za-z0-9-]+)`", first)}
    literal, templates = interactive_testids()
    patterns = [template_pattern(t) for t in templates]
    every_literal, every_pattern = all_testids()
    for ident in sorted(literal - table_ids):
        problems.add(f"ui.md 5: no row for the control `{ident}`")
    for pattern in patterns:
        if not any(pattern.match(i) for i in table_ids):
            problems.add(f"ui.md 5: no row for the controls of the template {pattern.pattern}")
    for ident in sorted(table_ids - literal):
        if (
            not any(p.match(ident) for p in patterns)
            and ident not in every_literal
            and not any(p.match(ident) for p in every_pattern)
            and "-" in ident
            and re.match(r"[a-z]+-[a-z0-9-]+$", ident)
        ):
            problems.add(f"ui.md 5: a row for `{ident}`, which is no test id of the page")
    section7 = section_text("ui.md", "7")
    for table in sorted({t for (t, _) in guides.ts_tables()} | {"codeWords"}):
        if table not in section7:
            problems.add(f"ui.md 7: the word table {table} is not named")
    for number in ruling_list():
        if not re.search(rf"\bruling[s]? [^.\n]*\b{number}\b", text):
            problems.add(f"ui.md: ruling {number} is not cited")
    return problems


def ruling_list() -> list[int]:
    """The rulings named in the paragraph of M7 section 3 ("rulings 9, 14 to 16, ... and 138")."""
    text = TASK_FILE.read_text(encoding="utf-8")
    block = re.search(r"by the rulings (.*?)\. T7\.1 gathers", re.sub(r"\s+", " ", text))
    assert block, "the list of rulings of M7 section 3 is gone"
    numbers: list[int] = []
    for first, last in re.findall(r"(\d+)(?:\([a-z]\))?(?: to (\d+))?", block.group(1)):
        numbers += range(int(first), int(last or first) + 1)
    return sorted(set(numbers))


def findings_readme() -> set[str]:
    """The index of the README names every document of the directory, and no document that is not
    there; the "(no file yet)" row is gone once `ui.md` and `testing.md` exist."""
    text = adoc("README.md")
    index = text.split("## 1. Index", 1)[1].split("\n## ", 1)[0]
    problems = set()
    for name in arch_names():
        if name != "README.md" and f"`{name}`" not in index:
            problems.add(f"README.md: the index does not name {name}")
    for name in re.findall(r"`([a-z-]+\.md)`", index):
        if not have(name) and name not in ("tasks",):
            problems.add(f"README.md: the index names {name}, which is not there")
    if "(no file yet)" in index:
        problems.add('README.md: the index still has the row "(no file yet)"')
    for name in ("ui.md", "testing.md"):
        if f"`{name}`" not in index:
            problems.add(f"README.md: no index row for {name}")
    return problems


# -- cross-references between the architecture documents ------------------------------------------

DOC_NAME = re.compile(
    r"(?<![\w/-])`?((?:core|api|motion|tools|session|gripper|protocol|preflight|fake-robot|testing|ui|README)\.md)`?"
)
REF = re.compile(r"(?:[Ss]ections?|§) ?(\d+(?:\.\d+)?)(?:(?:,| and| to) (\d+(?:\.\d+)?))?")


def findings_cross_references() -> set[str]:
    """A "section N" or "N.M" that follows a document's name (`core.md` 7.3, `motion.md` section
    12) must be a numbered heading of that document; a bare "section N" is a heading of the
    document it stands in. A reference to `PLAN.md`, to a task file or to a ruling is not
    followed."""
    problems = set()
    for name in arch_names():
        text = flat(adoc(name))
        for match in re.finditer(
            r"(?<![\w/-])((?:core|api|motion|tools|session|gripper|protocol|preflight|fake-robot|testing|ui)\.md) (?:section |sections |§ ?)?(\d+(?:\.\d+)?)",  # noqa: E501
            text,
        ):
            target, number = match.group(1), match.group(2)
            if have(target) and number not in section_numbers(target):
                problems.add(f"{name}: {target} {number}")
        for match in REF.finditer(text):
            before = text[max(0, match.start() - 60) : match.start()]
            if re.search(r"\bM\d\s*$", before):  # "M6 section 13.2": a milestone's task file
                continue
            if re.search(
                r"PLAN\.md|M\d[\w-]*\.md|task file|BOARD|ruling|decision|T\d\.\d|the guide|protocol\.md|DobotStudio",  # noqa: E501
                before[-40:],
            ):
                continue
            named = [d for d in DOC_NAME.findall(before) if d != name]
            if named or re.search(
                r"(core|api|motion|tools|session|gripper|protocol|preflight)\.md", before[-45:]
            ):
                continue
            for group in match.groups():
                if group and group not in section_numbers(name):
                    problems.add(
                        f"{name}: section {group} ...{text[match.start() - 25 : match.end()]}"
                    )
    return problems


# =================================================================================================
# the tests
# =================================================================================================


def test_the_collectors_see_the_product() -> None:
    assert len(event_kinds()) == 19, event_kinds()
    assert {"set_joints", "press_estop", "set_fault", "snapshot", "reset_gripper"} <= control_ops()
    assert {"tcp_mode", "reply_delay_s", "servoj_reply", "feedback_silent"} <= fault_names()
    assert len(fault_names()) >= 60
    assert len(snapshot_fields()) >= 30
    assert {f.name for f in dataclasses.fields(EndEffectorFacts)} >= {"stop_latch_number"}
    assert any(
        "server/process.json" in p.read_text(encoding="utf-8")
        for p in (ROOT / "backend").rglob("*.py")
        if "sim" not in p.parts
    ), "the product no longer writes server/process.json"
    assert len(outline_of_testing_md()) == 9
    assert {9, 14, 15, 16, 120, 138} <= set(ruling_list())
    assert len(arch_names()) >= 9
    literal, templates = interactive_testids()
    assert len(literal) >= 40
    assert templates


def test_api_md_says_how_many_event_kinds_the_union_has_and_has_a_row_for_each() -> None:
    settle("events", findings_event_kinds())


def test_fake_robot_md_names_every_control_fault_and_snapshot_field_of_the_fake_robot() -> None:
    settle("fake", findings_fake_robot())


def test_core_md_6_2_names_the_values_the_external_detector_compares() -> None:
    settle("core62", findings_core_external())


def test_core_md_7_2_names_the_drag_settle_input() -> None:
    settle("core72", findings_drag_settle())


def test_motion_md_10_describes_the_stall_rule_with_the_lag_window() -> None:
    settle("motion10", findings_stall_rule())


def test_the_stop_sequence_constants_are_in_core_md_and_motion_md_12() -> None:
    settle("stop", findings_stop_sequence())


def test_gripper_md_4_names_the_numbers_a_register_job_carries() -> None:
    settle("job", findings_register_job())


def test_tools_md_12_names_every_refusal_of_check_path() -> None:
    settle("checkpath", findings_check_path_refusals())


def test_tools_md_10_gives_the_words_of_suspend_server() -> None:
    settle("suspend", findings_suspend_server())


def test_preflight_session_and_core_gain_what_m7_12_adds() -> None:
    settle("m7add", findings_m7_additions())


def test_testing_md_exists_with_its_nine_sections() -> None:
    settle("testing", findings_testing_md())


def test_testing_md_has_every_number_of_sections_5_6_8_and_9_of_the_task_file() -> None:
    settle("testing_numbers", findings_testing_numbers())


def test_ui_md_exists_and_agrees_with_the_page_and_its_word_tables_and_the_rulings() -> None:
    settle("ui", findings_ui_md())


def test_the_readme_index_names_every_document() -> None:
    settle("readme", findings_readme())


def test_every_section_reference_between_the_architecture_documents_resolves() -> None:
    settle("refs", findings_cross_references())


def test_the_guides_say_to_disable_before_logging_off() -> None:
    """Appendix A14 (M7 14.2 rule 1 has its row): Windows may not deliver log-off and shutdown to
    the server; the operator guide says to disable first."""
    text = guides.plain(guides.doc("operator-guide.md"))
    assert re.search(r"before you log off or shut Windows down, press Disable", text, re.I)
    assert re.search(r"Windows may (?:end|stop|kill)[^.]*dashboard[^.]*without", text)
