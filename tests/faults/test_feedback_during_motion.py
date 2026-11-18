"""`M5-phase3-motion.md` 10.1: feedback faults mid-jog and mid-step, through the real core.

`feedback_pause_s`, `feedback_delay_s`, `feedback_timestamp_frozen`, a silent stream and a dropped
feedback connection: the motion stops, Stop is latched with `stale_feedback` (or, for a lost link,
by ruling 60), no `ServoJ` arrives more than one tick after the link was declared down, while
freshness fails every target stays within the guard window of the last true position
(`motion.md` 7), the fake arm comes to rest, and the next motion works after recovery. The checks
are in `tests/faultcases.py`. Real time is measured, so the file runs in the serial pass.
"""

from __future__ import annotations

import pytest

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

pytestmark = pytest.mark.serial

MID_JOG = [
    FEEDBACK_SILENT,
    FEEDBACK_TIMESTAMP_FROZEN,
    FEEDBACK_DELAYED,
    FEEDBACK_PAUSED,
    FEEDBACK_DROPPED,
]
MID_STEP = [FEEDBACK_SILENT, FEEDBACK_TIMESTAMP_FROZEN, FEEDBACK_DROPPED]
STOPPING = [FEEDBACK_SILENT, FEEDBACK_DROPPED]


@pytest.mark.parametrize("case", MID_JOG, ids=str)
def test_a_feedback_fault_mid_jog(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_jog")


@pytest.mark.parametrize("case", MID_STEP, ids=str)
def test_a_feedback_fault_mid_step(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_step")


@pytest.mark.parametrize("case", STOPPING, ids=str)
def test_a_feedback_fault_during_the_planned_stop(
    core_factory: CoreFactory, case: FaultCase
) -> None:
    run_case(enabled_rig(core_factory), case, "stopping")
