"""Which freshness rule failed, repeated packets, and the end of a motion at shutdown (BOARD.md
rulings 90, 93 (F14, F15) and 104(e)), through the real core and server against the fake robot.

- F14: each freshness rule of `core.md` 4.3 failing during a jog (F1 `silent`: the stream falls
  silent; F2 `frozen_clock`: the controller's timestamp stops; F3 `backlog`: packets delivered
  late) gives `stale_feedback`, and the motion event, the Stop event's data and the motion record
  carry the rule and plausible `age_ms`, `lag_ms` and `controller_dt_ms`.
- Ruling 90: a fake robot that repeats the same packet (`feedback_repeat`) while the arm drifts
  on does not let the stream settle on the repeats: it ends with `stale_feedback`.
- F15 and ruling 104(e): a shutdown during a jog publishes no `external_control` state and logs
  no such warning; the states go to `enabled_unclaimed` and `disabled`. A real external motion
  after our disable is still reported.

Real time throughout: the serial pass.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory, ServerFactory
from tests.motionrig import (
    LIMITS_DEG,
    SETTLE_TIMEOUT_S,
    MotionRig,
    enabled_rig,
    stays,
)
from tests.support import wait_until

PERIOD_MS = 8.0  # the fake robot's packet period


def _silent(rig: MotionRig, on: bool) -> None:
    rig.fake.faults.feedback_silent = on


def _frozen(rig: MotionRig, on: bool) -> None:
    rig.fake.faults.feedback_timestamp_frozen = on


def _late(rig: MotionRig, on: bool) -> None:
    """F3 alone: the delay grows by 20 ms every 40 ms up to 120 ms, so no gap between packets
    reaches F1's 100 ms (a delay set at once would leave a 120 ms gap, and F1 fails first)."""
    if not on:
        rig.fake.faults.feedback_delay_s = 0.0
        return
    for k in range(1, 7):
        rig.fake.faults.feedback_delay_s = 0.02 * k
        time.sleep(0.04)


def _plausible_silent(info: dict[str, Any]) -> None:
    assert 100.0 < info["age_ms"] < 250.0, info  # F1 failed: older than 100 ms, not yet closed
    assert 0.0 <= info["lag_ms"] <= 50.0, info
    assert abs(info["controller_dt_ms"] - PERIOD_MS) <= 1.0, info


def _plausible_frozen(info: dict[str, Any]) -> None:
    assert 0.0 <= info["age_ms"] <= 100.0, info
    assert info["controller_dt_ms"] <= 0.0, info  # F2 failed
    assert info["lag_ms"] is not None


def _plausible_backlog(info: dict[str, Any]) -> None:
    assert 0.0 <= info["age_ms"] <= 100.0, info
    assert 50.0 < info["lag_ms"] < 250.0, info  # F3 failed: about the 120 ms of delay
    assert abs(info["controller_dt_ms"] - PERIOD_MS) <= 1.0, info


RULES: dict[str, tuple[Callable[[MotionRig, bool], None], Callable[[dict[str, Any]], None]]] = {
    "silent": (_silent, _plausible_silent),
    "frozen_clock": (_frozen, _plausible_frozen),
    "backlog": (_late, _plausible_backlog),
}


@pytest.mark.parametrize("rule", list(RULES))
def test_each_freshness_rule_names_itself_and_its_figures(
    core_factory: CoreFactory, rule: str
) -> None:
    rig = enabled_rig(core_factory)
    make, plausible = RULES[rule]
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    make(rig, True)
    try:
        end = rig.wait_motion_end(motion_id, 4.0)
    finally:
        rig.stop_heartbeats()
    record = rig.record(motion_id)
    make(rig, False)
    assert record["fault"] == "stale_feedback", record["fault"]
    detail = record["fault_detail"]
    assert detail["rule"] == rule, detail
    plausible(detail)
    shown = end.data["stale_feedback"]
    assert shown == {k: detail[k] for k in ("rule", "age_ms", "lag_ms", "controller_dt_ms")}
    latched = rig.wait_stop_event("latched", t0)
    assert latched.data["cause"] == "stale_feedback", latched.data
    assert latched.data["stale_feedback"] == shown, latched.data
    rig.wait_stop_event("at_rest", t0, timeout_s=6.0)
    rig.wait_core_at_rest()
    rig.recover()


def test_repeated_packets_never_let_a_stream_settle(core_factory: CoreFactory) -> None:
    """Ruling 90 through the fake robot: after the release the arm drifts on, and every packet
    is the same one again (it shows an arm standing still). The stream must not end as settled:
    it ends `released` with the fault `stale_feedback` (F2, the controller's clock does not move)
    and Stop latched."""
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_tau_factor = 2.0
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.release(motion_id, "pointerup")
    rig.stop_heartbeats()
    wait_until(
        lambda: (m := rig.snap().control.motion) is not None and m.status == "stopping",
        1.0,
        "the motion stopping",
    )
    rig.fake.faults.feedback_repeat = True
    before = rig.joints()[0]
    try:
        end = rig.wait_motion_end(motion_id, 4.0)
    finally:
        rig.fake.faults.feedback_repeat = False
    assert rig.joints()[0] - before > 0.05, "precondition: the arm moved behind the repeats"
    record = rig.record(motion_id)
    assert end.data["end_reason"] == "released"
    assert record["fault"] == "stale_feedback", record
    assert record["fault_detail"]["rule"] == "frozen_clock", record["fault_detail"]
    assert rig.snap().control.stop.latched
    rig.wait_core_at_rest()
    rig.recover()
    rig.jog_works()


# -- F15 ----------------------------------------------------------------------------------------


@pytest.mark.serial  # a: the shutdown inside its 4.0 s total
def test_a_shutdown_during_a_jog_shows_no_external_control(
    server_factory: ServerFactory, caplog: pytest.LogCaptureFixture
) -> None:
    server = server_factory(
        robots=1, robot_extra={"joint_limits_deg": [list(p) for p in LIMITS_DEG]}
    )
    unit = server.runtime.registry.unit("r0")
    events = server.runtime.registry.events
    rig = MotionRig(
        SimpleNamespace(core=unit, fake=server.fakes[0], events=events),  # type: ignore[arg-type]
        "r0",
    )
    rig.enable()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    caplog.set_level(logging.INFO)
    t_request = time.perf_counter_ns()
    server.runtime.request_shutdown("test")
    try:
        assert server.runtime.wait_shutdown(6.0)
    finally:
        rig.stop_heartbeats()
    end = rig.motion_event(motion_id, "ended")
    assert end is not None
    assert end.data["end_reason"] == "halted", end.data
    assert server.fakes[0].snapshot().enabled is False
    currents = [e.data["current"] for e in rig.state_events(t_request)]
    assert "external_control" not in currents, currents
    # ruling 104(e): from the end of the stream, enabled_unclaimed then disabled (the registry
    # then stops, which shows as disconnected)
    shown = [c for c in currents if c not in ("streaming", "enabled_idle")]
    if shown[-1:] == ["disconnected"]:
        shown = shown[:-1]
    assert shown == ["enabled_unclaimed", "disabled"], currents
    assert not rig.events_of("external", t_request)
    noted = [r.getMessage() for r in caplog.records if "external_control" in r.getMessage()]
    assert not noted, noted


def test_a_real_external_motion_after_our_disable_is_still_reported(
    core_factory: CoreFactory,
) -> None:
    """F15 suppresses only the controller's mode read as running at the end of our own stream
    while our disable is pending; an arm that moves once our disable is done is external."""
    rig = enabled_rig(core_factory)
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.release(motion_id, "pointerup")
    rig.stop_heartbeats()
    rig.wait_motion_end(motion_id)
    rig.operation(CommandKind.DISABLE)
    rig.wait_state(RobotState.DISABLED)
    stays(
        lambda: rig.snap().state is RobotState.DISABLED,
        SETTLE_TIMEOUT_S + 0.2,
        "precondition: disabled and quiet",
    )
    t_move = time.perf_counter_ns()
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}
    rig.fake.set_joint_speeds([0.0, 2.0, 0.0, 0.0, 0.0, 0.0])
    try:
        wait_until(
            lambda: any(e.data["current"] == "external_control" for e in rig.state_events(t_move)),
            3.0,
            "the external motion reported",
        )
    finally:
        rig.fake.set_joint_speeds([0.0] * 6)
        rig.fake.faults.feedback_field_overrides = {}
