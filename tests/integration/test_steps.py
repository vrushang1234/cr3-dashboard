"""T5.10 criterion 7 (M5 section 7.1): Cartesian steps in the base frame, through the core.

Every axis, both directions and the sizes 1, 5, 10 mm and 1, 5 deg are covered across the
parametrised cases (three steps each, so that the suite stays short). The tool-frame steps are in
`test_steps_tool.py`. The orientation convention is verified first (three varied poses, as
`motion.md` 15 asks), because rotation steps need it.
"""

from __future__ import annotations

import pytest

from tests.conftest import CoreFactory
from tests.motionutil import set_speed
from tests.stepsutil import ROTATION, TRANSLATION, check_step, run_step, verified_rig

FRAME = "base"


@pytest.mark.parametrize("axis", ["x", "y", "z", "rx", "ry", "rz"])
def test_base_frame_steps_end_displaced_by_the_step_on_a_straight_line(
    core_factory: CoreFactory, axis: str
) -> None:
    rig = verified_rig(core_factory)
    set_speed(rig, 1.0)
    for direction, size in (TRANSLATION | ROTATION)[axis]:
        run = run_step(rig, frame=FRAME, axis=axis, direction=direction, step=size)
        check_step(run, FRAME, axis, direction, size)
