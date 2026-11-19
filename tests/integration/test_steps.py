"""T5.10 criterion 7 (M5 section 7.1): Cartesian steps in the base frame, through the core.

Every axis, both directions and the sizes 1, 5, 10 mm and 1, 5 deg are covered across the
parametrised cases (three steps each, so that the suite stays short). The tool-frame steps are in
`test_steps_tool.py`. The orientation convention is verified first (three varied poses, as
`motion.md` 15 asks), because rotation steps need it.
"""

from __future__ import annotations

import time

import pytest

from tests.conftest import CoreFactory
from tests.motionutil import (
    START,
    WIDE_LIMITS,
    enable_and_link,
    motion_rig,
    set_speed,
)
from tests.phase2 import snap
from tests.stepsutil import (
    ROTATION,
    TRANSLATION,
    check_step,
    make_plan,
    run_step,
    start_plan,
    verified_rig,
)
from tests.support import wait_until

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


def test_a_step_planned_beyond_a_soft_limit_run_after_the_arm_moved_inward_is_void_arm_moved(
    core_factory: CoreFactory,
) -> None:
    """Ruling 122(b) for a Cartesian step (the same `run_plan`): J1 stands 1 deg beyond its soft
    limit; a 10 mm step along y is planned (whichever direction turns J1 inward; the other is
    refused `joint_limit`); the arm is moved 0.05 deg inward; the run is refused as the arm
    having moved (`plan_void`, `arm_moved`), no `ServoJ` is sent, Stop is not latched. Ruling
    125(b): refused at admission, on `run_plan` itself; no motion is started and the plan is void
    with `arm_moved`, not `used`. Proven by breaking the product: with the core's admission
    skipping the limit rule this test fails."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[0][1] = START[0] + 5.0  # margin 3: soft limit START[0] + 2
    beyond = (START[0] + 3.0, *START[1:])
    rig = motion_rig(core_factory, enable=False, limits=limits)
    rig.fake.set_joints(beyond)
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    enable_and_link(rig)
    plans = [make_plan(rig, frame=FRAME, axis="y", direction=d, step=10.0) for d in (1, -1)]
    ready = [p for p in plans if p["status"] == "ready"]
    assert len(ready) == 1, plans
    plan = ready[0]
    rig.fake.set_joints((beyond[0] - 0.05, *beyond[1:]))
    wait_until(
        lambda: abs(snap(rig).feedback.packet.q_actual_deg[0] - (beyond[0] - 0.05)) < 1e-9,
        3.0,
        "the core sees the arm 0.05 deg inward",
    )
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    before = int(rig.fake.snapshot().servoj_total)
    result, motion_id = start_plan(rig, plan["plan_id"])
    assert not result.accepted, f"admitted by the core (ruling 125(b)): {result}"
    assert result.code == "plan_void", result
    assert result.data is not None
    assert result.data["reason"] == "arm_moved", result.data
    time.sleep(0.2)
    assert int(rig.fake.snapshot().servoj_total) == before, "a ServoJ reached the robot"
    rows = rig.core.diagnostics_view().motion_records
    records = [r for r in rows if r.get("motion_id") == motion_id]
    assert records == [], "a motion was started"
    assert snap(rig).control.stop.latched is False
    after = rig.core.plan(plan["plan_id"])
    assert after is not None
    assert (after["status"], after["void_reason"]) == ("void", "arm_moved"), after
