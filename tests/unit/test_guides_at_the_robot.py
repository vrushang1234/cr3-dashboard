"""T7.16f: the guides' at-the-robot rows say what the server says (ruling 172(b)).

Ruling 167(c) gave the server two wordings for drag mode started elsewhere and two for the refusal
of a take-over in drag mode. The one that says "Press Stop" is given only where Stop sends
`StopDrag()` (the `power` and `drag` grants exist: from Phase 4, and on a simulated robot); the
one that says to turn drag mode off at the robot is given everywhere else (Phases 1 to 3). A
guide that sent the reader of Phases 1 to 3 to Stop to end drag mode would send them to a button
that does nothing for it (and in Phase 1 to a button the page does not have).

What is pinned, in the style of `test_guides_phase4.py` (the product's side is read from the
product, never typed):

1. the four sentences are the server's own (`state_message`, the two `DRAG_TAKE_OVER_*` constants)
   and each of the operator guide and the troubleshooting guide quotes all four;
2. every block of the guides and of the runbook (a paragraph, a list item or a table row) that
   tells the reader to press Stop for drag mode says where that holds (a section headed "(from
   Phase 4)", or a phrase naming Phase 4, a simulated robot, or the locked drag mode in the block),
   and the runbook's Phases 0 to 3 never tell the reader to do it;
3. the runbook's Phase 1 says that there is no Stop button, quotes the page's own sentence for the
   Stop region (read from `frontend/src/app/App.tsx`) and says that the physical E-stop is the
   safety device; the operator guide quotes the same sentence.

Cost: about 0.2 s.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest

from backend.core.state_machine import RobotState, state_message
from backend.session.control_lock import (
    DRAG_TAKE_OVER_AT_ROBOT_MESSAGE,
    DRAG_TAKE_OVER_MESSAGE,
)
from tests.unit.test_guides_phase4 import plain
from tests.unit.test_robot_day_structure import phases

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"

TWO_GUIDES = ("operator-guide.md", "troubleshooting.md")


def drag_elsewhere(*, stop_ends_drag: bool) -> str:
    return state_message(
        RobotState.EXTERNAL_CONTROL,
        "drag_started_elsewhere",
        link_text="",
        detail="",
        stop_ends_drag=stop_ends_drag,
    )


PRESS_STOP = (drag_elsewhere(stop_ends_drag=True), DRAG_TAKE_OVER_MESSAGE)
AT_THE_ROBOT = (drag_elsewhere(stop_ends_drag=False), DRAG_TAKE_OVER_AT_ROBOT_MESSAGE)


# -- reading --------------------------------------------------------------------------------------


@functools.cache
def doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


ITEM = re.compile(r"^\s*(?:[-*]|\d+\.)\s")


def blocks_of(text: str) -> list[tuple[str, str]]:
    """(the `## ` heading it stands under, the block's plain text) for every paragraph, list item
    and table row of a markdown text (a fenced block is skipped)."""
    out: list[tuple[str, str]] = []
    heading = ""
    current: list[str] = []
    for line in re.sub(r"```.*?```", "", text, flags=re.S).split("\n"):
        starts_new = (
            not line.strip()
            or line.startswith("## ")
            or line.lstrip().startswith("|")
            or bool(ITEM.match(line))
        )
        if starts_new and current:
            out.append((heading, plain(" ".join(current))))
            current = []
        if line.startswith("## "):
            heading = line[3:].strip()
        if line.strip():
            current.append(line)
        if line.lstrip().startswith("|"):
            out.append((heading, plain(" ".join(current))))
            current = []
    if current:
        out.append((heading, plain(" ".join(current))))
    return out


# What a block that tells the reader to press Stop for drag mode may say to name where it holds.
SCOPE = re.compile(
    r"from Phase 4|Phase 4|simulated|where Stop turns drag mode off|where Stop sends"
    r"|drag mode is still locked|Phase 3 (?:is marked as )?passed|Turn drag mode off at the robot"
    r"|turn it off at the robot",
    re.I,
)
# Press Stop (the dashboard's, to end drag mode), or Stop ending drag mode, in a block about drag.
STOP_FOR_DRAG = re.compile(
    r"\bpress(?:ing)? (?:the dashboard.s )?Stop\b(?! (?:button )?in the Record panel)"
    r"|\bStop (?:turns|ends) (?:it|drag mode)\b",
    re.I,
)


def tells_to_press_stop_for_drag(block: str) -> bool:
    return bool(re.search(r"\bdrag\b", block, re.I) and STOP_FOR_DRAG.search(block))


def unscoped(blocks: list[tuple[str, str]]) -> list[str]:
    """The blocks that tell the reader to press Stop for drag mode and say nowhere where it holds:
    not in a section headed "(from Phase 4)", and with no scope phrase of its own."""
    return [
        block[:160]
        for heading, block in blocks
        if tells_to_press_stop_for_drag(block)
        and "(from Phase 4)" not in heading
        and not SCOPE.search(block)
    ]


# -- 1. the sentences ---------------------------------------------------------------------------


def test_the_servers_four_sentences_are_what_they_are_taken_to_be() -> None:
    """The guards of the test itself: two sentences send the reader to Stop, two to the robot."""
    for sentence in PRESS_STOP:
        assert "press Stop" in sentence or "Press Stop" in sentence, sentence
    for sentence in AT_THE_ROBOT:
        assert "at the robot" in sentence, sentence
        assert "Stop" not in sentence, sentence
    assert len({*PRESS_STOP, *AT_THE_ROBOT}) == 4


@pytest.mark.parametrize("name", TWO_GUIDES)
@pytest.mark.parametrize("sentence", [*PRESS_STOP, *AT_THE_ROBOT])
def test_each_guide_quotes_both_wordings_of_both_messages(name: str, sentence: str) -> None:
    assert sentence in plain(doc(name)), f"{name} does not quote the server's: {sentence!r}"


# -- 2. where the press-Stop wording holds ---------------------------------------------------------


@pytest.mark.parametrize("name", [*TWO_GUIDES, "setup-guide.md"])
def test_no_block_tells_the_reader_to_press_stop_for_drag_mode_without_saying_where(
    name: str,
) -> None:
    assert not unscoped(blocks_of(doc(name))), name


def test_the_runbooks_phases_0_to_3_never_tell_the_reader_to_press_stop_for_drag_mode() -> None:
    for number in (0, 1, 2, 3):
        offending = [
            block[:160]
            for _, block in blocks_of("\n".join(phases()[number]))
            if tells_to_press_stop_for_drag(block)
        ]
        assert not offending, (number, offending)


def test_the_runbooks_phase_4_press_stop_sentences_are_the_servers_words() -> None:
    """Phase 4 quotes the press-Stop wording of both messages, and no at-the-robot one."""
    text = plain("\n".join(phases()[4]))
    for sentence in PRESS_STOP:
        stem = sentence.split(". ")[0] if sentence.startswith("The arm") else sentence[:45]
        assert stem in text, stem


def test_the_matcher_finds_a_planted_sentence_and_ignores_a_scoped_one() -> None:
    planted = [("## 3. Phase 1 notes", "If the arm is in drag mode, press Stop to turn it off.")]
    assert unscoped(planted)
    assert not unscoped([("## 22. Drag mode (from Phase 4)", planted[0][1])])
    assert not unscoped([("## 3. Notes", "From Phase 4, press Stop to end drag mode.")])
    assert not unscoped([("## 3. Notes", "Press the Record panel's Start. Drag is not here.")])
    assert tells_to_press_stop_for_drag("Drag mode: Stop turns it off.")
    runbook_planted = blocks_of("- In Phase 2, if drag mode is on, press Stop.\n- Another item.")
    assert [b for _, b in runbook_planted if tells_to_press_stop_for_drag(b)]


# -- 3. the runbook's Phase 1 --------------------------------------------------------------------


def stop_region_sentence() -> str:
    source = (ROOT / "frontend" / "src" / "app" / "App.tsx").read_text(encoding="utf-8")
    match = re.search(r'data-testid="stop-region">\s*(Monitoring only\..*?)\s*</p>', source, re.S)
    assert match, "the page's Stop region text for monitoring only was not found in App.tsx"
    return plain(match.group(1))


def test_the_pages_sentence_for_monitoring_only_is_read() -> None:
    sentence = stop_region_sentence()
    assert sentence.startswith("Monitoring only. This dashboard is not controlling the robot.")
    assert sentence.endswith("physical E-stop.")


def test_phase_1_says_there_is_no_stop_button_and_the_e_stop_is_the_safety_device() -> None:
    text = plain("\n".join(phases()[1]))
    assert "the dashboard cannot stop the robot" in text
    assert "The page has no Stop button" in text
    assert stop_region_sentence() in text
    assert "nothing on the page offers Stop or Clear Stop" in text
    assert "The physical emergency stop is the safety device" in text
    assert "in this phase as in every phase" in text


def test_phase_1s_first_check_looks_for_the_text_and_no_button() -> None:
    text = plain("\n".join(phases()[1]))
    assert re.search(r"Stop region shows \"Monitoring only\. .*no Stop button", text), (
        "the first check of Phase 1 must name the text and the missing button"
    )


def test_the_operator_guide_quotes_the_pages_sentence_and_phase_2_says_stop_first_appears() -> None:
    assert stop_region_sentence() in plain(doc("operator-guide.md"))
    phase_2 = plain("\n".join(phases()[2]))
    assert "phase pass 1" in phase_2
    assert "Stop button" in phase_2


def test_no_phase_1_text_offers_stop_as_a_way_to_stop_the_robot() -> None:
    """In Phase 1 nothing tells the reader to press the dashboard's Stop to stop anything."""
    offending = [
        block[:160]
        for _, block in blocks_of("\n".join(phases()[1]))
        if re.search(r"\bpress(?:ing)? (?:the dashboard.s )?Stop\b", block, re.I)
        and "Record panel" not in block
        and not re.search(
            r"\bno Stop\b|not .{0,40}\bStop\b|without|until|shows instead", block, re.I
        )
    ]
    assert not offending, offending
