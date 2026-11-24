"""`M5-phase3-motion.md` 10.1: feedback faults mid-jog and mid-step, through the real core.

`feedback_pause_s`, `feedback_delay_s`, `feedback_timestamp_frozen`, a silent stream and a dropped
feedback connection: the motion ends, Stop is latched with `stale_feedback` and the record's fault
says the same (rulings 60, 73 and 76), `ResetRobot()` arrives at the latch, no `ServoJ` arrives
more than one tick after the link was declared down, while freshness fails every target stays
within the guard window of the last true position (`motion.md` 7), the fake arm comes to rest, and
the next motion works after recovery.

A silent stream stays silent until the Stop sequence has reached its disable rung: freshness (F1,
100 ms) ends the stream and latches, no `ServoJ` arrives later than F1 plus one tick after the
silence began, the link goes down at 0.25 s, and since stale data is never at rest `DisableRobot()`
arrives 1.0 s after the latch (ruling 76); then feedback returns and the sequence ends at rest.
The checks are in `tests/faultcases.py`. Real time is measured, so the file runs in the serial
pass.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

import pytest

from tests.batchutil import Attach, Batches, chunked
from tests.conftest import CoreFactory
from tests.faultcases import (
    FEEDBACK_DELAYED,
    FEEDBACK_DROPPED,
    FEEDBACK_PAUSED,
    FEEDBACK_SILENT,
    FEEDBACK_TIMESTAMP_FROZEN,
    FaultCase,
    run_case,
)
from tests.motionrig import enabled_rig

pytestmark = pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event

MID_JOG = [
    FEEDBACK_SILENT,
    FEEDBACK_TIMESTAMP_FROZEN,
    FEEDBACK_DELAYED,
    FEEDBACK_PAUSED,
    FEEDBACK_DROPPED,
]
MID_STEP = [FEEDBACK_SILENT, FEEDBACK_TIMESTAMP_FROZEN, FEEDBACK_DROPPED]
STOPPING = [FEEDBACK_SILENT, FEEDBACK_DROPPED]


def _mid_jog_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_jog")


def _mid_step_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_step")


def _stopping_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "stopping")


# M7 6.3 method 1: the cases run four at a time, each on its own fake robot and core
# (`tests/batchutil.py`); each test reads its own case's outcome.
_PHASES: dict[str, tuple[Callable[..., None], list[FaultCase]]] = {
    "mid_jog": (_mid_jog_scene, MID_JOG),
    "mid_step": (_mid_step_scene, MID_STEP),
    "stopping": (_stopping_scene, STOPPING),
}
_KEYS = [(phase, str(c)) for phase, (_, cases) in _PHASES.items() for c in cases]


def _scene(key: Any) -> Callable[..., None]:
    scene, cases = _PHASES[key[0]]
    return functools.partial(scene, case=next(c for c in cases if str(c) == key[1]))


CASES = Batches(chunked(_KEYS), _scene)


@pytest.mark.parametrize("case", MID_JOG, ids=str)
def test_a_feedback_fault_mid_jog(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("mid_jog", str(case)), core_factory, attach=report_attachments)


@pytest.mark.parametrize("case", MID_STEP, ids=str)
def test_a_feedback_fault_mid_step(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("mid_step", str(case)), core_factory, attach=report_attachments)


@pytest.mark.parametrize("case", STOPPING, ids=str)
def test_a_feedback_fault_during_the_planned_stop(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("stopping", str(case)), core_factory, attach=report_attachments)
