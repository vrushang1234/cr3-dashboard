"""T5.10 criterion 7 (M5 section 7.1): Cartesian steps in the tool frame, through the core.

The tool frame is the flange (tool index 0), and a second case uses a defined tool frame (tool 1,
the active one) so that "tool" means the active tool's axes. The motion is about the tool's own
axes and along them (`motion.md` 14.3).
"""

from __future__ import annotations

import pytest

from backend.sim.kinematics import Pose
from tests.conftest import CoreFactory
from tests.motionutil import set_speed
from tests.stepsutil import ROTATION, TRANSLATION, check_step, run_step, verified_rig

FRAME = "tool"


@pytest.mark.parametrize("axis", ["x", "y", "z", "rx", "ry", "rz"])
def test_tool_frame_steps_end_displaced_along_the_tools_own_axes(
    core_factory: CoreFactory, axis: str
) -> None:
    rig = verified_rig(core_factory)
    set_speed(rig, 1.0)
    for direction, size in (TRANSLATION | ROTATION)[axis]:
        run = run_step(rig, frame=FRAME, axis=axis, direction=direction, step=size)
        check_step(run, FRAME, axis, direction, size)


def test_a_tool_frame_step_with_a_defined_active_tool_moves_along_that_tools_axes(
    core_factory: CoreFactory,
) -> None:
    rig = verified_rig(core_factory)
    rig.fake.define_frame("tool", 1, Pose(10.0, -20.0, 80.0, 0.0, 0.0, 30.0))
    rig.fake.select_frames(user_index=0, tool_index=1)
    import time

    time.sleep(0.5)
    set_speed(rig, 1.0)
    for axis, direction, size in (("z", 1, 5.0), ("rz", -1, 5.0)):
        run = run_step(rig, frame=FRAME, axis=axis, direction=direction, step=size)
        check_step(run, FRAME, axis, direction, size)
