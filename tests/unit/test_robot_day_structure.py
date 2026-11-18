"""The robot-day runbook keeps its shape (a section was once inserted into the wrong phase).

Inside one phase no third-level heading occurs twice, and Phases 0 to 2 never have a tool send
`ResetRobot()` (the `reset_check` tool belongs to Phase 3).
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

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
    assert list(phases()) == [0, 1, 2, 3]  # Phase 4 is not written yet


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
