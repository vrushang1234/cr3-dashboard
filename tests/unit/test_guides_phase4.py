"""T6.18 D3: the Phase 4 section of the runbook and the new sections of the guides tell the truth.

Written from `docs/tasks/M6-phase4-points-gripper.md` 13.1 and 14, `docs/architecture/tools.md` 12
and the rulings 117 to 125. Every test is about a fact a wrong document would break; none pins a
paragraph. The product's side of each comparison is read from the product (the dashboard client's
allow-lists and wire builders, the gripper driver's register tables, the backend's constants and
the frontend's word tables), never typed into a test.

What is allowed to differ between a quoted label and the source it must occur in (see `occurs`):
the apostrophe written as `&apos;` or a typographic one; a JSX line break inside the text (all
whitespace is collapsed on both sides); a string split over two source lines with `+`; a label
with `...` or `{...}` in it (it is cut there and each piece, of four characters or more, must
occur); a number in the label standing for a template or f-string field (`${n}`, `{n}`); and a
label that is what a string with fields in it gives (`f"Motion ended ({words})."`, JSX
`Delete the point <strong>{name}</strong>?`): the string's literal parts, twelve characters or
more in all, must follow each other in the label (see `from_a_template`); and the notice of an
unusable calibration, which the product builds from a template and a problem text kept in another
module, is cut at its `); ` and each side must occur, and the runbook's spelling of its
`setup_words` field (`payload ... kg at (...) mm and tool reach ... mm`) counts as a field.
Nothing else is loosened.

Cost: about 0.6 s for the file (it reads the four documents, the frontend sources and the backend
sources once, and runs `argparse` a few times).
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest

from backend.core.drag import DRAG_NOTICE_CODES, DRAG_STOP_CAUSES
from backend.core.end_effector import COMMS_REASONS, HOME_FAILURE_REASONS
from backend.robot import dashboard, dh_ag145, wire
from backend.session.control_lock import DRAG_TAKE_OVER_MESSAGE
from backend.tools import characterise, check_path
from tests.unit.test_robot_day_structure import CHECK, phases

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
SIX = (0.0,) * 6


# -- reading --------------------------------------------------------------------------------------


@functools.cache
def doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def plain(text: str) -> str:
    """Text with the markdown marks removed and every run of white space made one space."""
    return re.sub(r"\s+", " ", text.replace("*", "").replace("`", "")).strip()


def phase4_lines() -> list[str]:
    return phases()[4]


def phase4_text() -> str:
    return "\n".join(phase4_lines())


def part_of_phase4(heading: str) -> str:
    """The lines of one third-level part of Phase 4, up to the next third-level heading."""
    lines = phase4_lines()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"### {heading}")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("### ")), len(lines))
    return "\n".join(lines[start:end])


def numbered_section(name: str, number: int) -> str:
    """`## N. ...` of a guide, up to the next `## ` heading."""
    text = doc(name)
    match = re.search(rf"^## {number}\. .*?(?=^## |\Z)", text, re.M | re.S)
    assert match, f"{name} has no section {number}"
    return match.group(0)


def from_phase4_sections(name: str) -> str:
    """The sections of a guide whose heading says "(from Phase 4)"."""
    parts = re.findall(r"^## [^\n]*\(from Phase 4\)[^\n]*\n.*?(?=^## |\Z)", doc(name), re.M | re.S)
    assert parts, f"{name} has no section marked (from Phase 4)"
    return "\n".join(parts)


def setup_items() -> str:
    """The list items of the setup guide's section 4 that talk about Phase 4 or the gripper."""
    section = numbered_section("setup-guide.md", 4)
    items = re.split(r"^(?=\d+[a-z]?\d*\. )", section, flags=re.M)
    wanted = [i for i in items if re.search(r"Phase 4|gripper", i, re.I)]
    assert len(wanted) >= 3, "the setup guide's section 4 lost its Phase 4 items"
    return "\n".join(wanted)


def new_sections() -> dict[str, str]:
    """Where Phase 4 is described, by name."""
    return {
        "robot-day.md Phase 4": phase4_text(),
        "operator-guide.md (from Phase 4)": from_phase4_sections("operator-guide.md"),
        "troubleshooting.md section 10": numbered_section("troubleshooting.md", 10),
        "setup-guide.md section 4 (Phase 4 items)": setup_items(),
    }


# -- the commands table, against the product ------------------------------------------------------

BUILT = [
    wire.robot_mode_command(),
    wire.get_angle_command(),
    wire.get_pose_command(),
    wire.get_error_id_command(),
    wire.get_terminal485_command(),
    wire.power_on_command(),
    wire.disable_robot_command(),
    wire.clear_error_command(),
    wire.reset_robot_command(),
    wire.continue_command(),
    wire.start_drag_command(),
    wire.stop_drag_command(),
    wire.modbus_create_command(1),
    wire.modbus_close_command(0),
    wire.get_hold_regs_command(0, 512, 1),
    wire.set_hold_regs_command(0, 256, [1]),
    wire.positive_solution_command(SIX, 0, 0),
    wire.inverse_solution_command(SIX, 0, 0, SIX),
    wire.servoj_command(SIX),
]


def proper_names() -> dict[str, str]:
    """Lower-case name to the name as the wire builders spell it (and `EnableRobot`)."""
    names = {text.split("(")[0].lower(): text.split("(")[0] for text in BUILT}
    names["enablerobot"] = wire.enable_robot_command(1.0, 0.0, 0.0, 0.0).split("(")[0]
    return names


def table_rows() -> list[str]:
    rows = [
        line
        for line in part_of_phase4("Commands the robot receives in this phase").splitlines()
        if line.startswith("|")
    ]
    assert len(rows) > 4, rows
    return rows[2:]  # the header and the rule


def first_cell(row: str) -> str:
    return row.strip().strip("|").split("|")[0]


def table_names(rows: list[str]) -> set[str]:
    return {m for row in rows for m in re.findall(r"\b([A-Z][A-Za-z]+)\(", first_cell(row))}


def test_every_command_the_product_can_send_is_spelled_by_a_wire_builder() -> None:
    """The map from the product's lower-case allow-lists to the spelling in the documents."""
    known = set(proper_names())
    allowed = (
        dashboard.READ_ONLY_COMMANDS
        | dashboard.POWER_COMMANDS
        | dashboard.DRAG_COMMANDS
        | dashboard.MODBUS_COMMANDS
    )
    assert allowed <= known, f"a command no builder spells: {sorted(allowed - known)}"


def test_the_commands_table_names_every_command_that_phase_4_adds() -> None:
    """The new commands are the product's drag and Modbus allow-lists (Phases 0 to 3 allow-list
    the read-only and power ones); the go-to's kinematics queries are read-only ones that Phase 3
    already sent and the table lists them for a path check."""
    names = proper_names()
    added = {names[c] for c in dashboard.DRAG_COMMANDS | dashboard.MODBUS_COMMANDS}
    kinematics = {names["positivesolution"], names["inversesolution"]}
    listed = table_names(table_rows()[1:])  # the rows after "everything in the Phase 3 table"
    assert added | kinematics <= listed, sorted((added | kinematics) - listed)


def test_the_commands_table_names_nothing_the_product_does_not_know() -> None:
    names = set(proper_names().values())
    unknown = table_names(table_rows()) - names
    assert not unknown, sorted(unknown)


def test_the_first_modbus_command_is_spelled_as_the_wire_builder_builds_it() -> None:
    text = plain(part_of_phase4("Commands the robot receives in this phase"))
    assert wire.modbus_create_command(1) in text
    assert "ModbusClose(0)" in text
    assert "ModbusClose(4)" in text
    with pytest.raises(ValueError, match="index"):
        wire.modbus_close_command(5)  # the master indices are 0 to 4, as the table says


def ranges_in(text: str) -> set[str]:
    return set(re.findall(r"\d+ to \d+", text))


def test_the_table_names_exactly_the_registers_the_driver_may_write() -> None:
    rows = [r for r in table_rows() if "SetHoldRegs" in first_cell(r)]
    written: dict[int, str] = {}
    for row in rows:
        found = re.search(r"SetHoldRegs\(n,(\d+),1,\{([^}]*)\},U16\)", first_cell(row))
        assert found, row
        written[int(found.group(1))] = found.group(2)
    assert set(written) == set(dh_ag145.WRITABLE), written
    row_of = {int(re.search(r"SetHoldRegs\(n,(\d+)", first_cell(r)).group(1)): r for r in rows}  # type: ignore[union-attr]
    for register, allowed in dh_ag145.WRITABLE.items():
        if len(allowed) == 1:
            assert written[register] == str(allowed[0]), (register, written[register])
        else:
            assert f"{allowed[0]} to {allowed[-1]}" in row_of[register], (register, allowed)
    text = plain(part_of_phase4("Commands the robot receives in this phase"))
    assert "No other register is ever written" in text


def test_the_table_and_its_note_name_exactly_the_registers_the_driver_may_read() -> None:
    covered: set[int] = set()
    for row in table_rows():
        for found in re.finditer(r"GetHoldRegs\(n,(\d+),(\d+),U16\)", first_cell(row)):
            start, count = int(found.group(1)), int(found.group(2))
            covered |= set(range(start, start + count))
    assert covered == set(dh_ag145.READABLE), sorted(covered ^ set(dh_ag145.READABLE))
    text = plain(part_of_phase4("Commands the robot receives in this phase"))
    read = re.search(
        r"may read the registers (.*?) and may write only (.*?)\. It never writes", text
    )
    assert read, "the note after the table lost its list of readable and writable registers"
    readable = {int(n) for n in re.findall(r"\d+", read.group(1))}
    assert readable == set(dh_ag145.READABLE), sorted(readable)
    writable = {int(n) for n in re.findall(r"\d+", read.group(2))}
    assert set(dh_ag145.WRITABLE) <= writable
    never = re.search(r"It never writes (.*?), and none is ever written", text)
    assert never, "the list of registers that are never written is gone"
    listed = {int(n) for n in re.findall(r"\d+", never.group(1))} - {165}
    assert not listed & {257, 259}, "a register the driver writes is listed as never written"


# -- the tools, scripts and files the new text names ----------------------------------------------


def scanned_text() -> dict[str, str]:
    return {
        "robot-day.md Phase 4": phase4_text(),
        "operator-guide.md (from Phase 4)": from_phase4_sections("operator-guide.md"),
        "troubleshooting.md section 10": numbered_section("troubleshooting.md", 10),
        "setup-guide.md section 4 (Phase 4 items)": setup_items(),
    }


def test_every_script_and_tool_the_new_text_names_exists_with_its_twin() -> None:
    problems = []
    for where, text in scanned_text().items():
        for name in re.findall(r"scripts\\([A-Za-z0-9_]+)\.bat", text):
            for suffix in ("bat", "sh"):
                if not (ROOT / "scripts" / f"{name}.{suffix}").is_file():
                    problems.append(f"{where}: scripts/{name}.{suffix}")
        for name in re.findall(r"backend\.tools\.(\w+)", text):
            if not (ROOT / "backend" / "tools" / f"{name}.py").is_file():
                problems.append(f"{where}: backend/tools/{name}.py")
        for target in re.findall(r"`(docs/[A-Za-z0-9_./-]+\.md)`", text):
            if not (ROOT / target).is_file():
                problems.append(f"{where}: {target}")
    assert not problems, problems


def headings_numbered(name: str) -> set[int]:
    return {int(n) for n in re.findall(r"^## (\d+)\. ", doc(name), re.M)}


def test_every_section_the_new_text_points_to_exists() -> None:
    problems = []
    runbook_checks = {
        n: {int(m.group(1)) for line in lines if (m := CHECK.match(line))}
        for n, lines in phases().items()
    }
    for where, text in scanned_text().items():
        flat = plain(text)
        for target, tail in re.findall(r"(docs/[a-z-]+\.md) ?,? ?\(?([^;)]{0,60})", flat):
            name = target.removeprefix("docs/")
            for first, second in re.findall(r"sections? (\d+)(?: to (\d+))?", tail[:40]):
                wanted = range(int(first), int(second or first) + 1)
                missing = [n for n in wanted if n not in headings_numbered(name)]
                if missing and (DOCS / name).is_file():
                    problems.append(f"{where}: {target} section {missing}")
            for phase, kind, number in re.findall(
                r"Phase (\d), (?:(Prepare step|check) )?(\d+)", tail
            ):
                if kind == "check" and int(number) not in runbook_checks.get(int(phase), set()):
                    problems.append(f"{where}: {target} Phase {phase}, check {number}")
        # a bare "section N" in the troubleshooting and operator guide is a section of that guide
        own = {"troubleshooting.md section 10": "troubleshooting.md"}.get(where)
        if own:
            for number in re.findall(r"(?<!docs/operator-guide\.md, )\bsection (\d+)\b", flat):
                if int(number) not in headings_numbered(own) | headings_numbered(
                    "operator-guide.md"
                ):
                    problems.append(f"{where}: section {number}")
    assert not problems, problems


def test_every_check_and_prepare_step_that_phase_4_points_to_exists() -> None:
    lines = phase4_lines()
    checks = {int(m.group(1)) for line in lines if (m := CHECK.match(line))}
    prepare = part_of_phase4("Prepare")
    steps = {int(n) for n in re.findall(r"^(\d+)\. ", prepare, re.M)}
    problems = []
    text = plain(phase4_text())
    for found in re.finditer(
        r"(Phase \d,? )?(Prepare step|checks?) (\d+)((?:,? (?:and|to) \d+)*)", text
    ):
        if found.group(1):
            continue  # a step or a check of another phase (Phase 3, check 22 ...)
        wanted = {int(found.group(3))} | {int(n) for n in re.findall(r"\d+", found.group(4))}
        pool = steps if found.group(2) == "Prepare step" else checks
        missing = sorted(n for n in wanted if n not in pool)
        if missing:
            problems.append(f"{found.group(0)}: {missing}")
    assert not problems, problems


def command_lines(text: str) -> list[tuple[str, list[str]]]:
    """(tool, argv) for every `scripts\\NAME.bat ...` or `python -m backend.tools.NAME ...` that
    stands alone in a code span or a fenced line, for the two tools with a parser."""
    spans: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif fenced:
            spans.append(line.strip())
        else:
            spans += re.findall(r"`([^`]+)`", line)
    found = []
    for span in spans:
        match = re.fullmatch(
            r"(?:scripts\\(\w+)\.bat|python -m backend\.tools\.(\w+))\s+(.*)", span.strip()
        )
        if not match or "..." in span:
            continue
        tool = match.group(1) or match.group(2)
        if tool in {"check_path", "characterise"} and match.group(3).strip() not in {
            "report",
            "apply",
        }:  # a bare subcommand named in a sentence is not a command line
            words = match.group(3).replace("[", " ").replace("]", " ").split()
            found.append((tool, ["1.0" if w == "X" else w for w in words]))
    return found


def test_every_check_path_and_characterise_command_line_parses_with_the_tools_own_parser() -> None:
    parsers = {"check_path": check_path._parser(), "characterise": characterise._parser()}
    seen: dict[str, int] = {"check_path": 0, "characterise": 0}
    problems = []
    for where, text in scanned_text().items():
        for tool, argv in command_lines(text):
            seen[tool] += 1
            try:
                parsers[tool].parse_args(argv)
            except SystemExit:
                problems.append(f"{where}: {tool} {' '.join(argv)}")
    assert seen["check_path"] >= 2, "the runbook shows both modes of check_path"
    assert seen["characterise"] >= 2, "the runbook shows characterise report and apply"
    assert not problems, problems


# -- codes, notices and reasons in the troubleshooting guide --------------------------------------


def ts_keys(path: str, constant: str) -> set[str]:
    source = (ROOT / "frontend" / "src" / path).read_text(encoding="utf-8")
    match = re.search(rf"export const {constant}\b[^=]*=\s*\{{(.*?)^\}};", source, re.M | re.S)
    assert match, f"{constant} not found in {path}"
    return set(re.findall(r"^  ([a-z_]+):", match.group(1), re.M))


def specified_codes() -> set[str]:
    """The tokens of the Code column of M6 section 2, outside parentheses, without the row of
    the go-to's end reasons (those are in `motion.md` 6 and Phase 3's documents)."""
    text = (ROOT / "docs" / "tasks" / "M6-phase4-points-gripper.md").read_text(encoding="utf-8")
    section = re.search(r"^## 2\. .*?(?=^## 3\.)", text, re.M | re.S)
    assert section
    codes: set[str] = set()
    for row in section.group(0).splitlines():
        cells = row.strip().strip("|").split("|")
        if not row.startswith("|") or len(cells) < 5 or "END_REASON_WORDS" in cells[4]:
            continue
        outside = re.sub(r"\([^)]*\)", "", cells[1])
        codes |= set(re.findall(r"`([a-z_]+)`", outside))
    codes -= {"Code", "end_reason"}
    return codes


def product_codes() -> dict[str, set[str]]:
    return {
        "DRAG_STOP_CAUSES": set(DRAG_STOP_CAUSES),
        "DRAG_NOTICE_CODES": set(DRAG_NOTICE_CODES),
        "COMMS_REASONS": set(COMMS_REASONS),
        "HOME_FAILURE_REASONS": set(HOME_FAILURE_REASONS),
        "GRIPPER_COMMS_WORDS": ts_keys("panels/gripper/text.ts", "GRIPPER_COMMS_WORDS"),
        "HOME_FAILED_WORDS": ts_keys("panels/gripper/text.ts", "HOME_FAILED_WORDS"),
        "VOID_REASON_WORDS": ts_keys("panels/points/text.ts", "VOID_REASON_WORDS"),
    }


def mentions(text: str, code: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])", text) is not None


def test_the_product_tables_and_the_specification_agree_on_the_codes_of_section_2() -> None:
    """If this fails, the guide's check below is judged against an out-of-date list."""
    specified = specified_codes()
    for name, codes in product_codes().items():
        assert codes <= specified, (
            f"{name} has codes M6 section 2 does not list: {codes - specified}"
        )


def test_troubleshooting_names_every_code_notice_and_reason_of_section_2() -> None:
    text = doc("troubleshooting.md")
    required = specified_codes()
    for codes in product_codes().values():
        required |= codes
    missing = sorted(code for code in required if not mentions(text, code))
    assert not missing, missing


# -- the words the page shows ---------------------------------------------------------------------

SHOWS = re.compile(
    r"\b(reads?|reading|says?|shows?|showing|notice|note|message|text|dialog|badge|card|hint|"
    r"status|wait for|until)\b[^\"]{0,60}$",
    re.I,
)
# `setup_words` of backend/core/calibration.py is a field of that notice; the runbook spells it out
SETUP_WORDS = re.compile(
    r"payload \.\.\. kg at \(\.\.\.\) mm and tool reach \.\.\. mm|payload \.\.\.(?= :)"
)
SENTINEL = "\x00"
PLACEHOLDER = re.compile(r"\$?\{[^{}]*\}")
EDGE = re.compile(r"[\"`<>]|(?<![A-Za-z])'|'(?![A-Za-z])")


@functools.cache
def source_corpus() -> tuple[str, tuple[tuple[str, ...], ...]]:
    """The product's text, and the templates in it: the strings with a field in them (an f-string,
    a `${...}` template, a JSX `{...}`), each as the literal parts around the fields."""
    parts = []
    for base, pattern in ((ROOT / "frontend" / "src", "*.ts*"), (ROOT / "backend", "*.py")):
        for path in sorted(base.rglob(pattern)):
            if "node_modules" not in path.parts:
                parts.append(path.read_text(encoding="utf-8"))
    text = "\n".join(parts)
    text = re.sub(r"[\"'`]\s*\+\s*[\"'`]", "", text)  # 'a ' + 'b'
    # adjacent Python literals, the second with or without a prefix (f"..." after "...")
    text = re.sub(r"[\"']\s*\n\s*[fFrRbBuU]{0,2}[\"']", "", text)
    for apostrophe in ("&apos;", "\u2019", "\\'"):
        text = text.replace(apostrophe, "'")
    text = re.sub(r"\s+", " ", text)
    inline = r"</?(?:strong|em|code|b|i|span|kbd|a)\b[^<>]{0,200}>"
    templated = re.sub(inline, "", PLACEHOLDER.sub(SENTINEL, text))
    templates = tuple(
        tuple(piece.strip() for piece in segment.split(SENTINEL))
        for segment in EDGE.split(templated)
        if SENTINEL in segment
    )
    return text, templates


def from_a_template(piece: str) -> bool:
    """The piece is what a string with fields in it gives: some run of the literal parts around
    the fields (the first one by its end, the last one by its beginning, since the context of a
    template in code has no clear edge), twelve characters or more in all, in order, with
    something in the place of each field."""
    for parts in source_corpus()[1]:
        for i in range(len(parts) - 1):
            for j in range(i + 1, min(i + 5, len(parts))):
                first = next(
                    (parts[i][k:] for k in range(len(parts[i])) if piece.startswith(parts[i][k:])),
                    "",
                )
                last = next(
                    (
                        parts[j][: len(parts[j]) - k]
                        for k in range(len(parts[j]))
                        if piece.endswith(parts[j][: len(parts[j]) - k])
                    ),
                    "",
                )
                chain = [first, *parts[i + 1 : j], last]
                if sum(len(c) for c in chain) < 12 or not first or not last:
                    continue
                pattern = ".{0,80}?".join(re.escape(c) for c in chain)
                if re.fullmatch(pattern, piece):
                    return True
    return False


def occurs(label: str) -> bool:
    """Is the quoted label in the product's text? See the module docstring for the allowances."""
    label = re.sub(r"\s+", " ", label.replace("\u2019", "'")).strip()
    label = SETUP_WORDS.sub("...", label)
    corpus = source_corpus()[0]
    for raw in re.split(r"\.\.\.|\u2026|\{[^}]*\}|\); ", label):
        piece = raw.strip(" ,;:")
        if len(piece) < 4:
            continue
        pattern = re.escape(piece)
        pattern = re.sub(r"\\?\d+", r"(?:\\d+|\\$\\{[^}]*\\}|\\{[^}]*\\})", pattern)
        if not re.search(pattern, corpus) and not from_a_template(piece):
            return False
    return True


def page_labels() -> list[str]:
    text = re.sub(r"\s+", " ", part_for_labels())
    labels = []
    last_end = 0
    for found in re.finditer(r'"([^"]*)"', text):
        before = text[last_end : found.start()]
        last_end = found.end()
        if SHOWS.search(before[-80:]):
            labels.append(found.group(1))
    return labels


def part_for_labels() -> str:
    """Phase 4 without its fenced blocks (commands and Command Prompt output are not the page)."""
    return re.sub(r"```.*?```", "", phase4_text(), flags=re.S).replace("*", "")


def test_the_phase_4_section_quotes_page_text_after_the_words_for_what_the_page_shows() -> None:
    assert len(page_labels()) >= 30, "the pattern lost most of the quoted labels"


def test_every_page_label_or_message_quoted_in_the_phase_4_section_exists_in_the_product() -> None:
    missing = sorted({label for label in page_labels() if not occurs(label)})
    assert not missing, missing


# -- the safety wording ---------------------------------------------------------------------------

SAFETY_WORD = re.compile(r"\b(safe|safely|safety)\b", re.I)
SOFTWARE_STOP = re.compile(r"\bStop\b|\bsoftware\b")
NEGATION = re.compile(r"\b(not|never|no|none|cannot|isn't|doesn't|don't|n't)\b|n't", re.I)


def sentences(text: str) -> list[str]:
    flat = plain(text)
    return re.split(r"(?<=[.!?:])\s+(?=[A-Z\"(])", flat)


@pytest.mark.parametrize("where", list(new_sections()))
def test_no_sentence_calls_the_software_stop_a_safety_function_safe_or_a_safety_device(
    where: str,
) -> None:
    """A sentence about the dashboard's Stop (the word "Stop" with a capital, or "software") that
    uses "safe", "safely" or "safety" must deny it ("are not safety functions", "does not make
    the arm safe"). The physical E-stop is the safety device (CLAUDE.md, hard rule 3)."""
    text = new_sections()[where]
    offending = [
        s
        for s in sentences(text)
        if SOFTWARE_STOP.search(s) and SAFETY_WORD.search(s) and not NEGATION.search(s)
    ]
    assert not offending, offending


def test_the_phase_4_rules_name_the_physical_e_stop_before_the_first_check() -> None:
    lines = phase4_lines()
    first_check = next(i for i, line in enumerate(lines) if line.startswith("#### "))
    before = plain("\n".join(lines[:first_check]))
    assert re.search(r"physical (emergency stop|E-stop)", before, re.I)
    rules = plain(part_of_phase4("Rules for the whole phase"))
    assert "physical E-stop" in rules
    assert re.search(r"physical (emergency stop|E-stop) is the safety device", plain(phase4_text()))


# -- the rulings ----------------------------------------------------------------------------------

AGAIN = re.compile(
    r"(restart|reconnect|connection to the robot)[^.]{0,160}(press it again|Connect gripper again)"
)


def test_connect_gripper_is_required_before_anything_is_sent_and_again_after_a_reconnect() -> None:
    """Ruling 117(a)."""
    for where in ("robot-day.md Phase 4", "operator-guide.md (from Phase 4)"):
        text = plain(new_sections()[where])
        assert re.search(
            r"(until you press Connect gripper|Nothing is sent to the gripper until you press "
            r"Connect gripper)",
            text,
            re.I,
        ), where
        assert AGAIN.search(text), f"{where}: no 'again' after a restart or a reconnect"
    phase4 = plain(phase4_text())
    assert re.search(r"no Modbus command", phase4)
    assert re.search(r"reconnect", phase4)


@pytest.mark.parametrize(
    "where",
    ["robot-day.md Phase 4", "operator-guide.md (from Phase 4)", "troubleshooting.md section 10"],
)
def test_take_over_is_refused_in_drag_mode_with_the_exact_words_of_ruling_117(where: str) -> None:
    assert (
        DRAG_TAKE_OVER_MESSAGE
        == "drag mode is on: end it in the tab that has control, or press Stop"
    )
    assert DRAG_TAKE_OVER_MESSAGE in plain(new_sections()[where]), where


def test_the_gripper_mass_is_settled_with_the_owner_before_the_phase_and_no_value_is_picked() -> (
    None
):
    """Ruling 117(e)."""
    prepare = plain(part_of_phase4("Prepare"))
    step = re.search(
        r"Settle the gripper's mass before anything else\.(.*?)(?= 5\. The motion)", prepare
    )
    assert step, "Prepare no longer has a step that settles the gripper's mass first"
    words = step.group(1)
    assert "1.3 kg" in words
    assert "1.2 kg" in words
    assert re.search(r"not decided", words)
    assert re.search(r"owner", words)
    assert re.search(r"do not pick one", words)
    # no document sets the mass to a value
    for where, text in new_sections().items():
        found = re.search(r"mass_kg\W{0,6}(?:to|=|:)\s*1\.\d", plain(text))
        assert not found, f"{where}: picks a mass: {found.group(0) if found else ''}"
    setup = plain(setup_items())
    assert re.search(r"open question for the owner", setup)
    assert re.search(r"neither this guide nor the dashboard picks one", setup)


def test_check_path_refusals_tell_the_operator_to_record_again_and_to_wait_three_seconds() -> None:
    """Ruling 119."""
    text = plain(phase4_text())
    assert re.search(r"record again", text, re.I)
    assert re.search(r"three seconds before (you start the move|and after|.{0,30}press Stop)", text)
    moving = re.search(r"The recording must start before the move and end after it.{0,400}", text)
    assert moving, "the runbook lost the refusal for an arm that was moving"
    assert re.search(r"three seconds", moving.group(0)), moving.group(0)
    row = next(
        line
        for line in numbered_section("troubleshooting.md", 10).splitlines()
        if "must start before the move and end after it" in line
    )
    assert re.search(r"\bRecord again\b", row)
    assert re.search(r"three seconds", row)
    # the message is the tool's own
    assert "The recording must start before the move and end after it" in (
        (ROOT / "backend" / "tools" / "check_path.py").read_text(encoding="utf-8")
    )


def test_stop_never_moves_the_gripper() -> None:
    """Ruling 117 and gripper.md 11."""
    for where in (
        "robot-day.md Phase 4",
        "operator-guide.md (from Phase 4)",
        "troubleshooting.md section 10",
    ):
        text = plain(new_sections()[where])
        assert re.search(
            r"(Stop[^.]{0,200}never move[^.]{0,20}the gripper"
            r"|Stop does not open or stop the gripper"
            r"|What Stop does to the gripper: nothing"
            r"|Stop[^.]{0,200}send no gripper command)",
            text,
        ), where


def test_the_stop_delay_is_1_3_seconds_and_the_reserved_connection_is_recommended() -> None:
    """Ruling 124(b)."""
    for where in ("robot-day.md Phase 4", "setup-guide.md section 4 (Phase 4 items)"):
        text = plain(new_sections()[where])
        assert re.search(r"1\.3 seconds", text), where
        assert "reserve_stop_connection" in text, where
        assert re.search(r"reserved Stop connection|second connection", text), where
    operator = plain(doc("operator-guide.md"))
    assert re.search(r"up to 1\.3 seconds behind one gripper exchange", operator)
    assert re.search(r"use the reserved Stop connection", operator)
    setup = plain(setup_items())
    assert re.search(r"set it to true when the preflight allows it", setup)
    runbook = plain(phase4_text())
    assert re.search(r"set reserve_stop_connection: true", runbook)
