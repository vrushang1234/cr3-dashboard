"""F15 (BOARD.md rulings 93 and 104(e)) does not hide a real external motion.

While a disable of ours is pending and the controller's mode still reads "running" with the
settle window of ruling 59 open, or the arm at rest, the state shown is `enabled_unclaimed`, not
`external_control`. The reviewer's gap: a REAL motion from elsewhere that begins inside that
window. Ruling 68: inside the window nothing is attributed to anyone else, but when it ends with
the arm still moving by measurement the fault is `not_settled` and Stop is latched; so the motion
is reported once the window closes, and from then on the arm is never shown as idle
(`enabled_idle`, `enabled_unclaimed` or `disabled`) while it moves.

Made on the fake robot: a jog is released and ends; the operator's Disable is accepted and the
controller ignores it (it stays pending); at once the arm is made to drift on by itself (the
controller holds no new target and the follower keeps moving), and it ignores the reset and the
disable that follow, so it moves on well beyond the window.

Real time against the settle window: the serial pass.
"""

from __future__ import annotations

import time

import pytest

from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.motionrig import SETTLE_TIMEOUT_S, SLACK_S, SUPERVISOR_S, enabled_rig, ms

pytestmark = pytest.mark.serial  # a: the motion reported within REPORT_TOL_S of the window's end

DRIFT = [3.0, 0.0, 0.0, 0.0, 0.0, 0.0]
IDLE_STATES = frozenset(
    {RobotState.ENABLED_IDLE, RobotState.ENABLED_UNCLAIMED, RobotState.DISABLED}
)
REPORT_TOL_S = 2 * SUPERVISOR_S + SLACK_S
WATCH_BEYOND_S = 1.0


def test_a_real_motion_inside_the_window_of_a_pending_disable_is_reported_when_it_closes(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    faults.disable_ignored = True
    faults.reset_ignored = True
    try:
        motion_id, result = rig.jog(1, 1)
        assert result.accepted, result
        rig.wait_fake_moving(1, 3.0)
        time.sleep(0.3)
        rig.release(motion_id)
        rig.stop_heartbeats()
        end = rig.wait_motion_end(motion_id)
        assert end.data["end_reason"] == "released", end.data
        last_servoj_ns = rig.servojs()[-1].time_ns
        disabled = rig.submit(CommandKind.DISABLE)
        assert disabled.accepted, disabled
        rig.fake.set_joint_speeds(DRIFT)
        faults.follower_ignores_stop_hold = True  # the arm drifts on by itself
        window_end_ns = last_servoj_ns + round(SETTLE_TIMEOUT_S * 1e9)
        moving_ns: int | None = None
        report_ns: int | None = None
        shown_idle: list[tuple[float, str]] = []
        deadline_ns = window_end_ns + round((REPORT_TOL_S + WATCH_BEYOND_S) * 1e9)
        while time.perf_counter_ns() < deadline_ns:
            snap = rig.snap()
            now_ns = time.perf_counter_ns()
            if moving_ns is None and not snap.control.at_rest:
                moving_ns = now_ns
            if report_ns is None and (snap.control.stop.latched or snap.control.external_latched):
                report_ns = now_ns
            beyond = now_ns > window_end_ns + round(REPORT_TOL_S * 1e9)
            if beyond and snap.state in IDLE_STATES:
                shown_idle.append((ms(now_ns - window_end_ns), snap.state.value))
            time.sleep(0.005)
        assert moving_ns is not None, "precondition: the arm was seen moving"
        assert moving_ns < window_end_ns, "precondition: the motion began inside the window"
        assert rig.snap().control.operation is not None, "precondition: the disable is pending"
        assert any(abs(s) > 1.0 for s in rig.fake.snapshot().joint_speeds_deg_s), (
            "precondition: the arm still moves beyond the window"
        )
        assert report_ns is not None, "the real motion was never reported"
        assert report_ns <= window_end_ns + round(REPORT_TOL_S * 1e9), (
            f"reported {ms(report_ns - window_end_ns):.0f} ms after the window closed"
        )
        assert report_ns >= window_end_ns - round(SLACK_S * 1e9), (
            f"reported {ms(window_end_ns - report_ns):.0f} ms inside the window (ruling 68a)"
        )
        assert not shown_idle, f"shown idle while moving beyond the window: {shown_idle[:5]}"
        stop = rig.snap().control.stop
        assert stop.latched
        assert stop.cause == "not_settled", stop
    finally:
        faults.follower_ignores_stop_hold = False
        rig.fake.set_joint_speeds([0.0] * 6)
        rig.fake.press_estop()  # the physical E-stop is the safety device
