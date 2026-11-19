"""The robot-day runbook keeps its shape (a section was once inserted into the wrong phase).

Inside one phase no third-level heading occurs twice, Phases 0 to 2 never have a tool send
`ResetRobot()` (the `reset_check` tool belongs to Phase 3), and Phases 3 and 4 have the parts a
phase that moves the robot must have, with their checks numbered from 1 without a gap. In
Phase 4 every check says what to do, what must be seen and what to do if not (T6.18 D3).
Cost: a few milliseconds (one file read per test).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

RUNBOOK = Path(__file__).resolve().parents[2] / "docs" / "robot-day.md"
PHASE = re.compile(r"^## Phase (\d)\b")


def phases() -> dict[int, list[str]]:
    """The lines of each `## Phase N` section, in order."""
    found: dict[int, list[str]] = {}
    current: int | None = None
    in_fence = False
    for line in RUNBOOK.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else PHASE.match(line)
        if match:
            current = int(match.group(1))
            found[current] = []
        elif not in_fence and line.startswith("## "):
            current = None  # a later section that is not a phase
        if current is not None:
            found[current].append(line)
    return found


def test_the_runbook_has_its_phases_in_order() -> None:
    assert list(phases()) == [0, 1, 2, 3, 4]


def test_no_third_level_heading_occurs_twice_inside_one_phase() -> None:
    for number, lines in phases().items():
        headings = Counter(
            line for line in lines if line.startswith("### ") and not line.startswith("#### ")
        )
        repeated = {heading: n for heading, n in headings.items() if n > 1}
        assert not repeated, f"Phase {number}: {repeated}"


def test_phases_0_to_2_do_not_name_reset_check_or_a_tool_sending_resetrobot() -> None:
    text_by_phase = {n: lines for n, lines in phases().items() if n <= 2}
    assert set(text_by_phase) == {0, 1, 2}
    for number, lines in text_by_phase.items():
        for index, line in enumerate(lines, start=1):
            lowered = line.lower()
            where = f"Phase {number}, line {index}: {line.strip()[:100]}"
            assert "reset_check" not in lowered, where
            assert "reset check" not in lowered, where
            # `ResetRobot()` and a tool on one line: the preflight, the phase tool, the steps tool
            # or `reset_check` sending it. (The server's own Stop sequence may send it in Phase 2.)
            if "resetrobot" in lowered:
                assert not re.search(r"\b(tool|preflight|doctor|script)\b", lowered), where


# -- Phases 3 and 4: the parts, the numbering, the shape of a check (T6.18 D3) ------------------

PARTS = (
    "Rules for the whole phase",
    "Commands the robot receives in this phase",
    "Prepare",
    "Run",
    "Checks",
    "The results sheet",
    "Marking Phase {n} as passed",
)
CHECK = re.compile(r"^#### (\d+)\. ")
# what a check's author writes for "what to do": `**Do:**`, `**Do**, in this order:`, or the
# line that says what the step changes
DO = re.compile(r"\*\*(Do\b|Robot changes|The arm moves|The jaws move)")
SEE = re.compile(r"\*\*You must see")
IF_NOT = re.compile(r"\*\*If (not|the arm does anything else)")


def third_level(lines: list[str]) -> list[str]:
    return [line[4:].strip() for line in lines if line.startswith("### ")]


def checks_of(number: int) -> dict[int, str]:
    """The text of each numbered check of a phase."""
    out: dict[int, list[str]] = {}
    current: int | None = None
    in_checks = False
    for line in phases()[number]:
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


@pytest.mark.parametrize("number", [3, 4])
def test_a_motion_phase_has_the_parts_of_a_phase_in_order(number: int) -> None:
    wanted = [part.format(n=number) for part in PARTS]
    found = [h for h in third_level(phases()[number]) if h in wanted]
    assert found == wanted, found


@pytest.mark.parametrize("number", [3, 4])
def test_the_checks_of_a_motion_phase_are_numbered_from_1_without_a_gap_or_a_repeat(
    number: int,
) -> None:
    numbers = [int(m.group(1)) for line in phases()[number] if (m := CHECK.match(line))]
    assert numbers, "no numbered check"
    assert numbers == list(range(1, len(numbers) + 1)), numbers


def test_every_check_of_phase_4_says_what_to_do_what_to_see_and_what_to_do_if_not() -> None:
    """The last check only saves diagnostics and says what the review reads; it has no "if not"
    (Phase 3's last-but-one check is the same). Every other check has all three."""
    checks = checks_of(4)
    last = max(checks)
    problems = []
    for n, text in checks.items():
        for name, pattern in (("what to do", DO), ("what must be seen", SEE)):
            if not pattern.search(text):
                problems.append(f"check {n}: no {name}")
        if n != last and not IF_NOT.search(text):
            problems.append(f"check {n}: no 'If not' and no 'If the arm does anything else'")
    assert not problems, problems


def test_the_section_that_belongs_to_phase_3_appears_once_and_only_in_phase_3() -> None:
    headings = [
        line
        for line in RUNBOOK.read_text(encoding="utf-8").splitlines()
        if line.startswith("### Before the first motion")
    ]
    assert len(headings) == 1, headings
    assert headings[0] in phases()[3]
    for number, lines in phases().items():
        if number != 3:
            assert headings[0] not in lines, f"it is inside Phase {number}"


def test_no_heading_of_one_phase_appears_inside_another() -> None:
    """A heading that names a phase ("Marking Phase 3 as passed") belongs to that phase; and a
    third-level heading that is not one of the common parts occurs in one phase only."""
    common = {part.format(n=n) for part in PARTS for n in range(5)}
    owners: dict[str, set[int]] = {}
    for number, lines in phases().items():
        for line in lines[1:]:
            if not line.startswith("#"):
                continue
            named = re.search(r"\bPhase (\d)\b", line)
            if named:
                assert int(named.group(1)) == number, f"in Phase {number}: {line}"
        for heading in third_level(lines):
            if heading not in common:
                owners.setdefault(heading, set()).add(number)
    shared = {h: sorted(n) for h, n in owners.items() if len(n) > 1}
    assert not shared, shared
