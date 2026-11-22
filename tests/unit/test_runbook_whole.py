"""T7.10: the robot-day runbook, read whole, against the product (M7 section 13.5).

`test_robot_day_structure.py` keeps the shape of the phases and `test_guides_phase4.py` checks the
Phase 4 section. This file checks the whole of `docs/robot-day.md`, rule by rule as M7 13.5
numbers them. The product's side of every comparison is read from the product (the allow-lists of
the dashboard client, the frontend's button labels, the tools' parsers, the preflight's check
ids, the constants of `backend/`), never typed into a test.

**What happens to a rule the present text does not meet.** M7 13.5 says: a strict expected
failure for each such rule, which is removed as the text meets it. The runbook now has every part
that rules 1, 3, 4 and 9 read (T7.15), and T7.16a corrected the matchers that proved wrong
against the real text (ruling 157): no rule is an expected failure any more. Every rule that the
text meets in part keeps its findings the way `test_guides_whole.py` does (`KNOWN`, compared as a
set: a new finding fails, a corrected one must leave the list), so that a second fault is not
hidden behind a first. Each rule's matcher is also run on a small planted document (a text in this
file) that does and does not meet it: that is how the matchers are shown to catch and to accept.
"""

from __future__ import annotations

import ast
import functools
import re
from pathlib import Path

from backend.robot import dashboard
from tests.unit import test_guides_phase4 as phase4
from tests.unit import test_guides_whole as guides
from tests.unit.test_robot_day_structure import CHECK, PHASE

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "robot-day.md"
TASK_FILE = ROOT / "docs" / "tasks" / "M7-hardening.md"


# -- reading --------------------------------------------------------------------------------------


def runbook_text() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def split_phases(text: str) -> dict[int, list[str]]:
    """The lines of each `## Phase N` section of a runbook text, in order (the logic of
    `test_robot_day_structure.phases`, for any text, so that a planted or a changed copy can be
    checked)."""
    found: dict[int, list[str]] = {}
    current: int | None = None
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else PHASE.match(line)
        if match:
            current = int(match.group(1))
            found[current] = []
        elif not in_fence and line.startswith("## "):
            current = None
        if current is not None:
            found[current].append(line)
    return found


def split_checks(lines: list[str]) -> dict[int, str]:
    """The text of each numbered check under `### Checks` of one phase."""
    out: dict[int, list[str]] = {}
    current: int | None = None
    in_checks = False
    for line in lines:
        match = CHECK.match(line)
        if line.startswith("### "):
            in_checks = line.strip() == "### Checks"
            current = None
        elif in_checks and match:
            current = int(match.group(1))
            out[current] = []
        if current is not None:
            out[current].append(line)
    return {n: "\n".join(text) for n, text in out.items()}


def check_set(lines: list[str]) -> set[int]:
    """The numbers of the checks of one phase: the `#### N.` headings under `### Checks`, or, in
    Phase 1, the first cell of each row of the table under it."""
    found = set(split_checks(lines))
    for row in table_rows("\n".join(part_of(lines, "Checks"))):
        if re.fullmatch(r"\d+", row[0].strip()):
            found.add(int(row[0]))
    return found


def part_of(lines: list[str], heading: str) -> list[str]:
    start = next((i for i, line in enumerate(lines) if line.strip() == f"### {heading}"), None)
    if start is None:
        return []
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")), len(lines))
    return lines[start:end]


def second_level(text: str, title: str) -> str:
    """The text of a `## TITLE` section that is not a phase (empty if it is not there)."""
    match = re.search(rf"^## {re.escape(title)}\b.*?(?=^## |\Z)", text, re.M | re.S)
    return match.group(0) if match else ""


def table_rows(text: str) -> list[list[str]]:
    """The cells of every row of every table in a text, header and rule rows left out."""
    rows = []
    for line in text.splitlines():
        if line.startswith("|") and not re.match(r"\|[\s:|-]+\|?$", line.strip()):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


def where_text(line_text: str) -> str:
    return re.sub(r"\s+", " ", line_text.replace("*", "")).strip()


# -- the findings, kept as in test_guides_whole ----------------------------------------------------

# What each rule finds on `main` today. See the module docstring.
WHY: dict[str, str] = {
    "2": "a hand on the arm named before a jog, a step or a go-to, and no 'comes off' before it "
    "(M7 13.5 rule 2)"
}
KNOWN: dict[str, frozenset[str]] = {
    "2": frozenset(),
}
EXCEPTION_WHY: dict[str, str] = {
    "template": "the product builds the text from fields in several places; the shared matcher "
    "cannot follow it, the product has the words (checked by hand against the source)"
}
EXCEPTIONS: dict[str, dict[str, str]] = {
    "7": {
        "Phase 2: Controlled by tab-": "template",
        "Phase 2: The dashboard server stopped unexpectedly (exit code ...). Restarting ": "template",  # noqa: E501
        "Phase 3: Plan ready: ... s at ... mm/s tool speed.": "template",
        "Phase 3: Saved. Takes effect when the dashboard is restarted.": "template",
        "Phase 3: Stop latched by the motion loop: loop_stalled (gap_s ..., limit_s 0.15": "template",  # noqa: E501
        "Phase 3: The dashboard server stopped unexpectedly (exit code ...). Restarting ": "template",  # noqa: E501
        "Phase 3: The robot has no joint solution for ... the move leaves its reach or n": "template",  # noqa: E501
        "Phase 3: Used: N of M records, the newest server run that has any (server run(s": "template",  # noqa: E501
    }
}


def settle(rule: str, found: set[str]) -> None:
    guides.settle_in(KNOWN, EXCEPTIONS, rule, found)


# -- the product's side: what can move something ---------------------------------------------------

# 13.1: "anything can move" means the check sends, or can cause, PowerOn, EnableRobot, DisableRobot,
# a jog, a step, a go-to, drag mode, a gripper Home, Open, Close or move, or the release of the
# E-stop. Of the product's allow-lists, the commands that do none of these.
NOT_MOVING = frozenset({"clearerror", "continue"})
MOVER_TESTIDS = re.compile(
    r"^(power-on|enable|disable|drag-toggle|gripper-home|gripper-open|gripper-close|goto-run)$"
)


@functools.cache
def mover_labels() -> dict[str, list[str]]:
    """data-testid -> the words on the button, for every control of the page that 13.1 says can
    move something: read from the JSX of `frontend/src` (the static text of the button, or the
    string literals of a conditional label)."""
    found: dict[str, list[str]] = {}
    for path in sorted((ROOT / "frontend" / "src").rglob("*.tsx")):
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(
            r"<(Button|PressButton|HoldButton)\b([^>]*?)>(.*?)</\1>", source, re.S
        ):
            testid = re.search(r'data-testid="([^"]+)"', match.group(2))
            if not testid or not MOVER_TESTIDS.match(testid.group(1)):
                continue
            body = match.group(3)
            literals = re.findall(r"'([^']{3,})'", body)
            static = re.findall(
                r"(?<![\w{$])([A-Z][A-Za-z -]+)(?![\w}])", re.sub(r"\{.*?\}", " ", body, flags=re.S)
            )
            found[testid.group(1)] = literals or static[-1:]
    return found


@functools.cache
def jog_label_pattern() -> re.Pattern[str]:
    """The label of a joint jog button ("J3 +", or "Jn +" for any joint, and the minus one) as the
    page builds it: the template is read from `JogPanel.tsx`, so a label that changes is followed.
    A check that names a jog only by that label ("press and hold **J3 +**") is one in which the
    arm moves."""
    source = (ROOT / "frontend" / "src" / "panels" / "jog" / "JogPanel.tsx").read_text(
        encoding="utf-8"
    )
    found = re.search(r"`(\w+)\$\{String\(joint\)\} \$\{direction < 0 \? '(.)' : '(.)'\}`", source)
    assert found, "the joint jog button's label template is gone from JogPanel.tsx"
    prefix, minus, plus = found.groups()
    return re.compile(rf"(?<!\w){prefix}(?:[1-6]|n) [{re.escape(minus)}{re.escape(plus)}](?!\w)")


def mover_commands() -> set[str]:
    """The command names (as the documents spell them) that move something: the allow-lists of the
    dashboard client without the two that do not, and the motion port's command."""
    names = (
        dashboard.POWER_COMMANDS | dashboard.DRAG_COMMANDS | {"setholdregs", "servoj"}
    ) - NOT_MOVING
    spelled = {text.split("(")[0] for text in phase4.BUILT}
    spelled |= {"EnableRobot", "ServoJ"}
    return {s for s in spelled if s.lower() in names}


def mover_patterns() -> list[re.Pattern[str]]:
    labels = sorted({w for words in mover_labels().values() for w in words}, key=len, reverse=True)
    pressed = "|".join(re.escape(label) for label in labels)
    commands = "|".join(re.escape(c) for c in sorted(mover_commands()))
    return [
        re.compile(rf"\*\*(?:{pressed})\*\*"),
        re.compile(
            rf"\b(?:press|click|pressing|clicking|Press|Click)\b[^.\n]{{0,30}}\b(?:{pressed})\b"
        ),
        re.compile(rf"\b(?:{commands})\("),
        re.compile(
            r"\bjog(?:s|ging)?\b|\bstep buttons?\b|\bCartesian steps?\b|\bgo-?to\b"
            r"|\bGo to a point\b"
        ),
        jog_label_pattern(),
        re.compile(r"\bGripper Home\b|\bhoming\b|\bdrag mode on\b"),
    ]


def names_a_mover(check_text: str) -> bool:
    """The check names a control or command that can move something. A check whose heading says
    "(read-only)" and that has no "Robot changes" step names such controls only to say what is
    shown or what to do afterwards: it is not one in which anything can move."""
    # "What the review reads" says what the reviewer looks at in an upload; it moves nothing.
    kept = re.sub(
        r"^- \*\*What the review reads:\*\*.*?(?=^- |^#|\Z)", "", check_text, flags=re.M | re.S
    )
    flat = where_text(kept)
    heading = check_text.splitlines()[0] if check_text else ""
    if "read-only" in heading and "Robot changes" not in flat:
        return False
    return any(p.search(flat) for p in mover_patterns())


# -- rule 1: the "Where everyone is" line ----------------------------------------------------------

PLACES = (
    "on the E-stop",
    "on the arm at the forearm or wrist",
    "away from the arm and the gripper",
    "at the keyboard",
)
WHERE = re.compile(
    r"^\*\*Where everyone is:\*\* operator: (?P<hand1>[^,;]+) on the mouse, (?P<hand2>[^;]+); "
    r"second person: (?P<second>[^;]+); (?P<who>[^;]+) is inside the arm's reach: "
    r"(?P<inside>[^.]+)\.\s*$"
)


def where_line(check_text: str) -> str | None:
    lines = check_text.splitlines()
    for index, line in enumerate(lines[:4]):
        if line.startswith("#### "):
            # "directly under its heading": the next non-blank line
            for following in lines[index + 1 :]:
                if following.strip():
                    return (
                        following.strip()
                        if following.startswith("**Where everyone is:**")
                        else None
                    )
    return None


def findings_rule_1(phase_lines: dict[int, list[str]]) -> set[str]:
    """Every check of Phases 2 to 4 that names something that can move has the line, directly under
    its heading, in the fixed form, with its places from the fixed list. The line is run together
    over its wrapped lines first: the paragraph, up to the first blank line, and no further."""
    problems = set()
    for phase in (2, 3, 4):
        for number, text in split_checks(phase_lines.get(phase, [])).items():
            if not names_a_mover(text):
                continue
            head = text.splitlines()
            flat = ""
            for index, line in enumerate(head[1:], start=1):
                if line.strip():
                    if line.startswith("**Where everyone is:**"):
                        # the line's own paragraph: up to the first blank line, nothing after it
                        paragraph = []
                        for following in head[index:]:
                            if not following.strip() or following.startswith("- "):
                                break
                            paragraph.append(following.strip())
                        flat = " ".join(paragraph)
                    break
            match = WHERE.match(flat)
            if not match:
                problems.add(f"Phase {phase} check {number}: no line in the fixed form")
            elif not any(place in match.group("hand2") for place in PLACES):
                problems.add(f"Phase {phase} check {number}: a place that is not on the list")
    return problems


# -- rule 2: no hand on the arm in a check with a motion, unless it comes off first ----------------

HAND_ON_ARM = re.compile(
    r"\b(?:hand|hands)\b[^.\n]{0,20}\bon the arm\b|\bon the arm at the forearm or wrist\b"
    r"|\bkeep (?:a|your|the) hand on the arm\b",
    re.I,
)
HAND_COMES_OFF = re.compile(
    r"\bcomes? off\b|\btakes? (?:the|your|that|their) hand off\b"
    r"|\btake (?:the|your|that|their) hand off\b"
    r"|\bhand (?:off|comes off)\b|\bhands? off the arm\b",
    re.I,
)
MOTION_WORD = re.compile(
    r"\bjog(?:s|ging)?\b|\bstep buttons?\b|\bCartesian steps?\b|\bgo-?to\b|\bGo to a point\b"
    r"|\bHold to run\b"
)  # "Go to a point" is the title of the page's section (`GotoSection.tsx`); "Go to the tab" is not


def findings_rule_2(phase_lines: dict[int, list[str]]) -> set[str]:
    """A check that names a jog, a step or a go-to and puts a hand "on the arm" needs a sentence
    with "comes off" or "takes the hand off" before the first of the motion words that follows the
    hand's first mention."""
    problems = set()
    for phase in (2, 3, 4):
        for number, text in split_checks(phase_lines.get(phase, [])).items():
            flat = where_text(text)
            hand = HAND_ON_ARM.search(flat)
            if not hand:
                continue
            motion = MOTION_WORD.search(flat, hand.end())
            if not motion:
                continue
            if not HAND_COMES_OFF.search(flat[hand.end() : motion.start()]):
                problems.add(f"Phase {phase} check {number}")
    return problems


# -- rule 3: every "Write down" has a row in the results sheet -------------------------------------


def sheet_rows(phase_lines: list[str]) -> set[int]:
    """The check numbers named by the rows of the table of `### The results sheet`: the first
    cell of a row is a check number (`7`, `P3.7` or `3.7`)."""
    rows = table_rows("\n".join(part_of(phase_lines, "The results sheet")))
    numbers = set()
    for row in rows:
        found = re.fullmatch(r"(?:P?\d\.)?(\d+)", row[0].replace("*", "").strip()) if row else None
        if found:
            numbers.add(int(found.group(1)))
    return numbers


def findings_rule_3(phase_lines: dict[int, list[str]]) -> set[str]:
    problems = set()
    for phase in (2, 3, 4):
        checks = split_checks(phase_lines.get(phase, []))
        rows = sheet_rows(phase_lines.get(phase, []))
        for number, text in checks.items():
            if "Write down" in text and number not in rows:
                problems.add(f"Phase {phase} check {number}: no row in the results sheet")
        for number in sorted(rows - set(checks)):
            problems.add(f"Phase {phase} sheet: a row for check {number}, which does not exist")
    return problems


# -- rule 4: appendix B, in the runbook ------------------------------------------------------------

CHECK_REF = re.compile(r"\bP([0-4])\.(\d+)\b")
PREFLIGHT_REF = re.compile(r"\bC(\d\d)\b")


@functools.cache
def appendix_b() -> list[tuple[str, str, str]]:
    """(id, question, answered by) of every row of Appendix B of the M7 task file."""
    text = TASK_FILE.read_text(encoding="utf-8")
    section = re.search(r"^## Appendix B\..*?(?=^\*\*The 22 rows|\Z)", text, re.M | re.S)
    assert section, "Appendix B is gone from the M7 task file"
    rows = []
    for row in table_rows(section.group(0)):
        if re.fullmatch(r"B\d+", row[0]):
            rows.append((row[0], row[1], row[3]))
    return rows


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("`", "")).strip()


def preflight_ids() -> set[str]:
    """The ids of the preflight's checks, collected from its modules."""
    found: set[str] = set()
    for name in ("preflight", "preflight_checks", "preflight_report"):
        for node in ast.walk(guides.backend_trees()[ROOT / "backend" / "tools" / f"{name}.py"]):
            value = getattr(node, "value", None)
            if isinstance(value, str) and re.fullmatch(r"C\d\d", value):
                found.add(value)
    return found


def findings_rule_4(text: str, phase_lines: dict[int, list[str]]) -> set[str]:
    """Every row of Appendix B is a row of the runbook's questions table with the same answered-by
    cell; every check number named there exists (`Pn.m` in the phase's checks, `Cnn` among the
    preflight's checks)."""
    problems = set()
    section = second_level(text, "Questions only this robot can answer")
    rows = table_rows(section)
    header = next((r for r in rows if "Answered by" in r), None)
    answered_at = header.index("Answered by") if header else None
    by_question = {norm(row[1] if len(row) > 1 else row[0]): row for row in rows}
    checks = {n: check_set(lines) for n, lines in phase_lines.items()}
    for ident, question, answered in appendix_b():
        row = next((r for q, r in by_question.items() if norm(question)[:60] in q), None)
        if row is None:
            problems.add(f"{ident}: not in the questions table")
            continue
        cell = row[answered_at] if answered_at is not None and answered_at < len(row) else ""
        if not cell.strip():
            problems.add(f"{ident}: its answered-by cell is empty")
        elif norm(answered) and not (norm(answered) in norm(cell) or norm(cell) in norm(answered)):
            # (a dash in Appendix B, "no check", takes any words, but not none)
            problems.add(f"{ident}: its answered-by cell differs from Appendix B")
    for _, _, cell in [(r[0], r[1], " ".join(r)) for r in rows]:
        for phase, number in CHECK_REF.findall(cell):
            if int(number) not in checks.get(int(phase), set()):
                problems.add(f"the questions table names P{phase}.{number}, which does not exist")
        for number in PREFLIGHT_REF.findall(cell):
            if f"C{number}" not in preflight_ids():
                problems.add(f"the questions table names C{number}, which does not exist")
    return problems


def findings_appendix_b_references() -> set[str]:
    """The task file's own Appendix B names only checks that exist (as the runbook stands): its
    `Pn.m` in the phase checks, its `Cnn` among the preflight's checks."""
    problems = set()
    checks = {n: check_set(lines) for n, lines in split_phases(runbook_text()).items()}
    for ident, _, answered in appendix_b():
        for phase, number in CHECK_REF.findall(answered):
            if int(number) not in checks.get(int(phase), set()):
                problems.add(f"{ident}: P{phase}.{number}")
        for number in PREFLIGHT_REF.findall(answered):
            if f"C{number}" not in preflight_ids():
                problems.add(f"{ident}: C{number}")
    return problems


# -- rule 5: the commands tables, per phase --------------------------------------------------------


def commands_table(lines: list[str]) -> list[str]:
    rows = [
        line
        for line in part_of(lines, "Commands the robot receives in this phase")
        if line.startswith("|")
    ]
    return rows[2:]


def first_cell(row: str) -> str:
    return row.strip().strip("|").split("|")[0]


def names_in(rows: list[str]) -> set[str]:
    return {m for row in rows for m in re.findall(r"\b([A-Z][A-Za-z]+)\(", first_cell(row))}


def product_commands(phase: int) -> tuple[set[str], set[str]]:
    """(the commands a phase must name, the commands it may name), as the documents spell them.
    What the product can send is what the capabilities that the phase lock has granted allow: the
    dashboard's allow-list for `power` (Phase 2), plus the motion port's `ServoJ` and the
    kinematics queries for `jog` and `step` (Phase 3); Phase 4 is `test_guides_phase4`'s."""
    names = phase4.proper_names()
    power = {names[c] for c in dashboard.POWER_COMMANDS}
    kinematics = {names["positivesolution"], names["inversesolution"]}
    if phase == 2:
        return power, power
    if phase == 3:
        servoj = {names["servoj"]}
        return power | servoj | kinematics, power | servoj | kinematics
    raise AssertionError(phase)


def findings_rule_5(phase_lines: dict[int, list[str]]) -> set[str]:
    """Phases 2 and 3: the table names every command the product can send in that phase, and
    nothing that it cannot (the read-only queries are the row "the read-only queries of Phase 1",
    which must be there)."""
    problems = set()
    for phase in (2, 3):
        rows = commands_table(phase_lines.get(phase, []))
        named = names_in(rows)
        must, may = product_commands(phase)
        reads = {phase4.proper_names()[c].lower() for c in dashboard.READ_ONLY_COMMANDS}
        listed_reads = {n for n in named if n.lower() in reads}
        for name in sorted(must - named):
            problems.add(f"Phase {phase}: {name}() is missing from the table")
        for name in sorted(
            named - may - {phase4.proper_names()[c] for c in dashboard.READ_ONLY_COMMANDS}
        ):
            problems.add(
                f"Phase {phase}: the table names {name}(), which the product cannot send here"
            )
        if not any("read-only queries" in row for row in rows):
            problems.add(f"Phase {phase}: no row for the read-only queries")
        if phase == 2:
            extra = {names for names in named if names in {"StartDrag", "StopDrag", "ServoJ"}}
            for name in sorted(extra):
                problems.add(f"Phase 2: the table names {name}(), a command of a later phase")
        del listed_reads
    return problems


# -- rule 6: command lines, scripts and references, in all five phases -----------------------------


def findings_rule_6_commands(text: str) -> set[str]:
    problems = set()
    for tool, argv in guides.command_lines(text):
        if guides.parse_fails(tool, argv):
            problems.add(f"{tool} {' '.join(argv)}")
    return problems


def findings_rule_6_scripts(text: str) -> set[str]:
    problems = set()
    for script in sorted(set(re.findall(r"scripts[\\/]([A-Za-z0-9_]+)\.(?:bat|sh)", text))):
        for suffix in ("bat", "sh"):
            if not (ROOT / "scripts" / f"{script}.{suffix}").is_file():
                problems.add(f"scripts/{script}.{suffix}")
    for module in sorted(set(re.findall(r"backend\.tools\.(\w+)", text))):
        if not (ROOT / "backend" / "tools" / f"{module}.py").is_file():
            problems.add(f"backend/tools/{module}.py")
    for target in sorted(set(re.findall(r"`(docs/[A-Za-z0-9_./-]+\.md)`", text))):
        if not (ROOT / target).is_file():
            problems.add(target)
    return problems


def prepare_steps(lines: list[str]) -> set[int]:
    return {
        int(m.group(1)) for line in part_of(lines, "Prepare") if (m := re.match(r"(\d+)\. ", line))
    }


def findings_rule_6_references(text: str) -> set[str]:
    """Every "check N", "Prepare step N" and "Phase M, check N" resolves, a bare one in the phase it
    stands in; every "section N" of a guide resolves in that guide."""
    problems = set()
    phase_lines = split_phases(text)
    checks = {n: check_set(lines) for n, lines in phase_lines.items()}
    steps = {n: prepare_steps(lines) for n, lines in phase_lines.items()}
    for phase, lines in phase_lines.items():
        flat = guides.plain(guides.unfenced("\n".join(lines)))
        for found in re.finditer(
            r"(?:(Phase (\d)),? )?(Prepare steps?|checks?) (\d+)((?:(?:,| and| to) (?:and )?\d+)*)",
            flat,
        ):
            target = int(found.group(2)) if found.group(2) else phase
            wanted = {int(found.group(4))} | {int(n) for n in re.findall(r"\d+", found.group(5))}
            pool = steps if found.group(3).startswith("Prepare") else checks
            missing = sorted(n for n in wanted if n not in pool.get(target, set()))
            if missing and target in phase_lines:
                problems.add(f"Phase {phase}: {found.group(0)[:60]}: {missing}")
        for found in re.finditer(
            r"(operator|setup|troubleshooting)(?: guide)?,? sections? (\d+)", flat, re.I
        ):
            name = {
                "operator": "operator-guide.md",
                "setup": "setup-guide.md",
                "troubleshooting": "troubleshooting.md",
            }[found.group(1).lower()]
            if int(found.group(2)) not in guides.numbered_sections(name):
                problems.add(f"Phase {phase}: {found.group(0)}")
        for found in re.finditer(r"docs/([a-z-]+\.md),? sections? (\d+)", flat):
            name = found.group(1)
            if name in guides.GUIDES and int(found.group(2)) not in guides.numbered_sections(name):
                problems.add(f"Phase {phase}: {found.group(0)}")
    return problems


# -- rule 7: quoted page text, in all five phases --------------------------------------------------


def findings_rule_7(phase_lines: dict[int, list[str]]) -> set[str]:
    problems = set()
    for phase, lines in phase_lines.items():
        for label in guides.labels_in("\n".join(lines)):
            if guides.is_heading_text(label):
                continue
            if len(label) >= 4 and not phase4.occurs(label):
                problems.add(f"Phase {phase}: {label[:70]}")
    return problems


# -- rule 8: the forbidden sentences ---------------------------------------------------------------


def findings_rule_8(text: str) -> set[str]:
    return {
        f"{rule}: {sentence[:90]}" for rule, sentence in guides.forbidden_in(guides.unfenced(text))
    }


# -- rule 9: the numbers of the two tables ---------------------------------------------------------


# The numbers with a unit that the two tables write and that are not a named constant of the
# product, each with why (the same form as `guides.PROSE_NUMBERS`, which is the guides' own).
RUNBOOK_PROSE_NUMBERS: dict[tuple[str, str], str] = {
    ("720", "px"): "the height of the smallest supported window, 1280 by 720 (rulings 131(c), "
    "133(a), 149(a); M7 12.3): the width is a named constant, the height has none yet",
}


def findings_rule_9(text: str) -> set[str]:
    """The numbers with a unit in "Before the first day" and "The order of the days" that are
    product constants equal them: a number whose unit is one the product has constants for and that
    is not a constant is a finding, unless it is an estimate in hours or minutes of the day's
    length (units `h` and `min`, which no constant has)."""
    typed, plain_values = guides.product_numbers()
    problems = set()
    for title in ("Before the first day", "The order of the days"):
        section = second_level(text, title)
        for match in guides.NUMBER_WITH_UNIT.finditer(section):
            number, unit = match.group(1), match.group(2)
            family, factor = guides.UNITS[unit]
            value = round(float(number) * factor, 9)
            if (family, value) in typed or (family == "count" and value in plain_values):
                continue
            if (number, unit) in guides.PROSE_NUMBERS or (number, unit) in RUNBOOK_PROSE_NUMBERS:
                continue
            problems.add(f"{title}: {number} {unit}")
    return problems


# =================================================================================================
# the tests
# =================================================================================================

PHASES = split_phases(runbook_text())

PLANTED_GOOD = """\
## Phase 3: jog
### Checks
#### 1. A jog
**Where everyone is:** operator: right hand on the mouse, left hand on the E-stop; second person:
not needed; nobody is inside the arm's reach: nobody.
- **Do:** press **Enable**, then hold J1 +. Write down the speed.
### The results sheet
| Check | What | Unit | Pass | Value | Result | File |
|---|---|---|---|---|---|---|
| 1 | the speed | deg/s | | | | |
"""
PLANTED_BAD = """\
## Phase 3: jog
### Checks
#### 1. A jog
- **Do:** put a hand on the arm at the forearm or wrist, then press a jog button.
  Write down the speed.
#### 2. A look
- **Do:** read the page.
### The results sheet
Write down the speed of check 1 and the idle value.
"""


def test_the_collectors_see_the_product() -> None:
    assert {"Power On", "Enable", "Disable"} <= {w for ws in mover_labels().values() for w in ws}
    assert "Turn drag mode on" in {w for ws in mover_labels().values() for w in ws}
    assert {"EnableRobot", "DisableRobot", "PowerOn", "StartDrag", "ServoJ"} <= mover_commands()
    assert not {"ClearError", "Continue"} & mover_commands()
    assert {"C03", "C05", "C10"} <= preflight_ids()
    assert len(appendix_b()) == 59
    assert set(PHASES) == {0, 1, 2, 3, 4}


def test_rule_1_the_matcher_accepts_a_line_in_the_fixed_form_and_finds_a_missing_one() -> None:
    assert not findings_rule_1(split_phases(PLANTED_GOOD))
    assert findings_rule_1(split_phases(PLANTED_BAD)) == {
        "Phase 3 check 1: no line in the fixed form"
    }


def test_rule_1_every_check_in_which_anything_can_move_has_a_where_everyone_is_line() -> None:
    assert not findings_rule_1(PHASES)


def _one_check(body: str) -> dict[int, list[str]]:
    return split_phases("## Phase 3: x\n### Checks\n#### 1. A check\n" + body)


LINE = (
    "**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second "
    "person: not\nneeded; who is inside the arm's reach: nobody.\n"
)


def test_rule_1_the_line_is_its_own_paragraph_and_nothing_after_it_counts() -> None:
    """Whatever follows the blank line (a bullet, its indented continuation, a paragraph) is not
    part of the line; a line with its own text added after the full stop is not in the form."""
    body = (
        LINE
        + "\n- **Do:** press **Enable**.\n  Write this down - and that.\n\nA closing paragraph.\n"
    )
    assert not findings_rule_1(_one_check(body))
    wrong = LINE.replace("nobody.", "nobody. And more words.") + "\n- **Do:** press **Enable**.\n"
    assert findings_rule_1(_one_check(wrong)) == {"Phase 3 check 1: no line in the fixed form"}
    # a line not directly under the heading is not "directly under" it
    late = "- **Do:** press **Enable**.\n\n" + LINE
    assert findings_rule_1(_one_check(late)) == {"Phase 3 check 1: no line in the fixed form"}


def test_rule_1_a_jog_named_only_by_its_button_label_moves_and_a_review_note_does_not() -> None:
    assert jog_label_pattern().search("press and hold J3 + for 5 seconds")
    assert jog_label_pattern().search("press and hold Jn \u2212 for 5 seconds")
    assert not jog_label_pattern().search("J3 - at 0.5: no usable record")
    assert names_a_mover("#### 1. A\n- **Do:** press and hold **J3 +** for 5 seconds.\n")
    assert findings_rule_1(_one_check("- **Do:** press and hold **J3 +** for 5 seconds.\n")) == {
        "Phase 3 check 1: no line in the fixed form"
    }
    read_only = (
        "#### 1. A\n- **Do:** press **Save diagnostics**.\n"
        "- **What the review reads:** the lag and stop distance of every jog.\n"
    )
    assert not names_a_mover(read_only)
    assert names_a_mover(read_only.replace("press **Save diagnostics**", "jog J1"))


def test_rule_1_the_runbook_has_checks_that_name_something_that_moves() -> None:
    """If the matcher saw none, the xfail above would be for nothing."""
    flagged = {
        (p, n)
        for p in (2, 3, 4)
        for n, text in split_checks(PHASES[p]).items()
        if names_a_mover(text)
    }
    assert len(flagged) >= 30, len(flagged)
    assert any(p == 2 for p, _ in flagged)
    # the checks whose motion is named only by a jog button's label (T7.16a)
    assert {(3, 6), (3, 8), (3, 15)} <= flagged
    # and the one that only says what the review reads
    assert (3, 24) not in flagged


def test_rule_2_the_matcher_finds_a_hand_on_the_arm_before_a_jog_and_accepts_one_that_comes_off() -> (  # noqa: E501
    None
):
    bad = split_phases(
        "## Phase 3: x\n### Checks\n#### 1. A\n- **Do:** put a hand on the arm, then jog J1.\n"
    )
    good = split_phases(
        "## Phase 3: x\n### Checks\n#### 1. A\n"
        "- **Do:** put a hand on the arm. The hand comes off the arm. Then jog J1.\n"
    )
    assert findings_rule_2(bad) == {"Phase 3 check 1"}
    assert not findings_rule_2(good)


def test_rule_2_go_to_a_tab_is_not_a_motion_and_go_to_a_point_is() -> None:
    tab = split_phases(
        "## Phase 4: x\n### Checks\n#### 1. A\n"
        "- **Do:** hand on the arm, turn drag mode on again. Go to the second browser tab.\n"
    )
    point = split_phases(
        "## Phase 4: x\n### Checks\n#### 1. A\n"
        "- **Do:** put a hand on the arm, then use Go to a point.\n"
    )
    assert not findings_rule_2(tab)
    assert findings_rule_2(point) == {"Phase 4 check 1"}


def test_rule_2_no_check_puts_a_hand_on_the_arm_before_a_motion_without_taking_it_off() -> None:
    settle("2", findings_rule_2(PHASES))


def test_rule_3_the_matcher_finds_a_write_down_without_a_row_and_a_row_without_a_check() -> None:
    assert not findings_rule_3(split_phases(PLANTED_GOOD))
    assert findings_rule_3(split_phases(PLANTED_BAD)) == {
        "Phase 3 check 1: no row in the results sheet"
    }
    extra = PLANTED_GOOD + "| 7 | nothing | | | | | |\n"
    assert findings_rule_3(split_phases(extra)) == {
        "Phase 3 sheet: a row for check 7, which does not exist"
    }


def test_rule_3_every_write_down_has_a_row_in_the_results_sheet_and_every_row_a_check() -> None:
    assert not findings_rule_3(PHASES)


def test_rule_3_the_runbook_has_write_down_items_in_its_checks() -> None:
    assert sum("Write down" in t for p in (2, 3, 4) for t in split_checks(PHASES[p]).values()) >= 30


def test_rule_4_every_check_appendix_b_names_exists_as_the_runbook_stands() -> None:
    """Appendix B of the task file against the runbook's checks and the preflight's check ids.
    (The runbook's own questions table comes with T7.15: the next test.)"""
    settle("4a", findings_appendix_b_references())


def test_rule_4_the_matcher_finds_a_row_that_is_missing_or_differs() -> None:
    rows = appendix_b()
    table = (
        "\n".join(f"| {i} | {q} | {a} |" for i, q, a in rows if i != "B2")
        + f"\n| B3 | {rows[2][1]} | something else |\n"
    )
    text = (
        "## Questions only this robot can answer\n\n| # | Question | Answered by |\n|---|---|---|\n"
        + table
    )
    found = findings_rule_4(text, PHASES)
    assert "B2: not in the questions table" in found
    assert "B3: its answered-by cell differs from Appendix B" in found
    whole = "\n".join(f"| {i} | {q} | {a} |" for i, q, a in rows)
    text = (
        "## Questions only this robot can answer\n\n| # | Question | Answered by |\n|---|---|---|\n"
        + whole
    )
    assert findings_rule_4(text, PHASES) == set()
    # an empty "answered by" cell matches nothing; an empty last column (the answer) is fine
    empty = (
        "## Questions only this robot can answer\n\n| # | Question | Answered by | Answer |\n"
        "|---|---|---|---|\n"
        + "\n".join(f"| {i} | {q} | {'' if i == 'B5' else a} | |" for i, q, a in rows)
    )
    assert findings_rule_4(empty, PHASES) == {"B5: its answered-by cell is empty"}
    filled = empty.replace("|  | |", f"| {rows[4][2]} | |")
    assert findings_rule_4(filled, PHASES) == set()


def test_rule_4_every_row_of_appendix_b_is_in_the_runbooks_questions_table() -> None:
    assert not findings_rule_4(runbook_text(), PHASES)


def test_rule_5_the_matcher_finds_a_missing_and_a_foreign_command() -> None:
    names = phase4.proper_names()
    rows = "\n".join(
        f"| `{names[c]}()` | x |" for c in sorted(dashboard.POWER_COMMANDS) if c != "resetrobot"
    )
    text = (
        "## Phase 2: x\n### Commands the robot receives in this phase\n\n"
        "| Command | When |\n|---|---|\n"
        + rows
        + "\n| `StartDrag()` | x |\n| the read-only queries of Phase 1 | x |\n"
    )
    found = findings_rule_5({2: text.splitlines()})
    assert "Phase 2: ResetRobot() is missing from the table" in found
    assert any("StartDrag" in f for f in found)


def test_rule_5_the_commands_tables_of_phases_2_and_3_match_what_the_product_can_send() -> None:
    settle("5", findings_rule_5(PHASES))


def test_rule_6_every_command_line_of_the_runbook_parses_with_the_tools_own_parser() -> None:
    settle("6a", findings_rule_6_commands(runbook_text()))


def test_rule_6_every_script_it_names_exists_with_its_twin() -> None:
    settle("6b", findings_rule_6_scripts(runbook_text()))


def test_rule_6_every_cross_reference_resolves_in_all_five_phases() -> None:
    settle("6c", findings_rule_6_references(runbook_text()))


def test_rule_6_the_collectors_see_command_lines_and_references() -> None:
    lines = guides.command_lines(runbook_text())
    assert len(lines) >= 30, len(lines)
    assert {t for t, _ in lines} >= {"phase", "update", "doctor", "check_path"}
    text = guides.plain(runbook_text())
    assert len(re.findall(r"checks? \d+", text)) >= 100


def test_rule_7_every_quoted_page_text_exists_in_the_product_in_all_five_phases() -> None:
    assert sum(len(guides.labels_in("\n".join(lines))) for lines in PHASES.values()) >= 150
    settle("7", findings_rule_7(PHASES))


def test_rule_8_the_runbook_says_no_forbidden_sentence() -> None:
    settle("8", findings_rule_8(runbook_text()))


def test_rule_8_the_matcher_finds_a_planted_sentence() -> None:
    assert findings_rule_8("Put a hand under the arm to feel it.")
    assert not findings_rule_8("Never put a hand under the arm.")


def test_rule_9_the_matcher_finds_a_number_that_is_not_a_constant() -> None:
    text = "## Before the first day\n\n| 1 | the window is 1280 px wide and 999 px high |\n"
    found = findings_rule_9(text)
    assert found == {"Before the first day: 999 px"}


def test_rule_9_a_named_prose_number_is_allowed_and_must_still_be_written_and_not_a_constant() -> (
    None
):
    text = "## Before the first day\n\n| 1 | a window of 1280 by 720 px, not 721 px |\n"
    assert findings_rule_9(text) == {"Before the first day: 721 px"}
    typed, _ = guides.product_numbers()
    written = {
        (m.group(1), m.group(2))
        for title in ("Before the first day", "The order of the days")
        for m in guides.NUMBER_WITH_UNIT.finditer(second_level(runbook_text(), title))
    }
    for number, unit in RUNBOOK_PROSE_NUMBERS:
        family, factor = guides.UNITS[unit]
        assert (number, unit) in written, f"{number} {unit} is no longer written"
        assert (family, round(float(number) * factor, 9)) not in typed, (
            f"{number} {unit} is a product constant now"
        )
    assert all(reason.strip() for reason in RUNBOOK_PROSE_NUMBERS.values())


def test_rule_9_the_two_tables_exist_and_their_numbers_are_the_products_constants() -> None:
    text = runbook_text()
    assert second_level(text, "Before the first day"), "no section 'Before the first day'"
    assert second_level(text, "The order of the days"), "no section 'The order of the days'"
    assert not findings_rule_9(text)
