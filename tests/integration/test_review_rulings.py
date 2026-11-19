"""Rulings of the Phase 3 review that need no timing bound (BOARD.md rulings 92, 99, 103(c),
108(c) and (d)), through the configuration loader, the core and a real server on the fake robot.

- Ruling 92 (A13): joint limits whose soft range is empty for the margin are refused by the
  configuration, naming the field. (A14): a step plan whose tool index or tool frame changed
  between planning and `motion_start` is void with `tool_changed`, and nothing moves.
- Rulings 99, 103(c), 108(d): each of the page's release reasons sent with `motion_stop` is the
  `release_reason` of the `ended` event and of the record; a motion that ended otherwise has
  null; a reason outside the list is recorded as null, answered `bad_message`, and the stop is
  honoured all the same (ruling 115(f)).
- Ruling 108(c): a REST Stop never carries a cause: whatever its body says, it is the
  operator's Stop.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.errors import ConfigError
from backend.sim.kinematics import Pose
from tests.conftest import CoreFactory, ServerFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.motionrig import build
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, server_extra, server_fake

# -- ruling 92 (A13) ----------------------------------------------------------------------------


@pytest.mark.parametrize(("lower", "upper", "margin"), [(-3.0, 3.0, 3.0), (10.0, 12.0, 1.0)])
def test_joint_limits_with_an_empty_soft_range_are_refused_naming_the_field(
    tmp_path: Path, lower: float, upper: float, margin: float
) -> None:
    limits = [[-150.0, 150.0]] * 6
    limits[2] = [lower, upper]
    entry = robot_entry("r0", joint_limits_deg=limits, joint_limit_margin_deg=margin)
    with pytest.raises(ConfigError) as caught:
        make_config(tmp_path, config_document(robots=[entry]))
    text = "\n".join(caught.value.problems)
    assert "joint_limits_deg[2]" in text, text
    assert "margin" in text, text


def test_joint_limits_with_room_inside_the_margin_are_accepted(tmp_path: Path) -> None:
    limits = [[-150.0, 150.0]] * 6
    limits[2] = [-3.0, 3.01]  # 0.01 deg of soft range with the 3 deg margin
    config = make_config(
        tmp_path, config_document(robots=[robot_entry("r0", joint_limits_deg=limits)])
    )
    assert config.robots[0].joint_limits_deg is not None


# -- ruling 92 (A14) ----------------------------------------------------------------------------

TOOL_1 = Pose(0.0, 0.0, 120.0, 0.0, 0.0, 0.0)
TOOL_1_MOVED = Pose(0.0, 0.0, 135.0, 0.0, 0.0, 0.0)
TOOL_2 = Pose(10.0, 0.0, 100.0, 0.0, 0.0, 0.0)


@pytest.mark.parametrize("change", ["tool_index", "tool_frame"])
def test_a_step_plan_whose_tool_changed_is_void_and_nothing_moves(
    core_factory: CoreFactory, change: str
) -> None:
    rig = build(core_factory)
    rig.fake.define_frame("tool", 1, TOOL_1)
    rig.fake.define_frame("tool", 2, TOOL_2)
    rig.fake.select_frames(user_index=0, tool_index=1)
    rig.enable()
    wait_until(lambda: rig.snap().feedback is not None, 2.0, "feedback")
    rig.set_speed(0.1)
    plan_id = rig.plan_step("x", 1, 10.0)
    if change == "tool_index":
        rig.fake.select_frames(user_index=0, tool_index=2)
    else:
        rig.fake.define_frame("tool", 1, TOOL_1_MOVED)
    seq = rig.snap().health.packets_total
    wait_until(lambda: rig.snap().health.packets_total > seq + 3, 2.0, "new packets")
    before = rig.fake.snapshot().servoj_total
    joints = rig.joints()
    _, result = rig.run_plan(plan_id)
    assert not result.accepted, result
    assert result.code == "plan_void", result
    assert dict(result.data or {}).get("reason") == "tool_changed", result
    plan = rig.core.plan(plan_id)
    assert plan is not None
    assert (plan["status"], plan.get("void_reason")) == ("void", "tool_changed"), plan
    time.sleep(0.2)
    assert rig.fake.snapshot().servoj_total == before, "a ServoJ was sent"
    assert rig.joints() == joints
    assert rig.snap().control.motion is None


def test_a_step_plan_whose_tool_did_not_change_runs(core_factory: CoreFactory) -> None:
    """The control case: the same plan with the tool left alone is admitted."""
    rig = build(core_factory)
    rig.fake.define_frame("tool", 1, TOOL_1)
    rig.fake.select_frames(user_index=0, tool_index=1)
    rig.enable()
    rig.set_speed(0.1)
    plan_id = rig.plan_step("x", 1, 2.0)
    motion_id, result = rig.run_plan(plan_id)
    assert result.accepted, result
    end = rig.wait_motion_end(motion_id, 6.0)
    assert end.data["end_reason"] == "arrived", end.data


# -- rulings 99, 103(c), 108(d) -----------------------------------------------------------------

PAGE_REASONS = (
    "pointerup",
    "pointercancel",
    "lostpointercapture",
    "left-window",
    "blur",
    "hidden",
    "contextmenu",
    "pagehide",
    "disabled",
    "unmount",
    "aborted",
    "stalled",
    "callback-error",
)


@pytest.fixture
def jog_server(server_factory: ServerFactory) -> Iterator[tuple[ServerRig, Tab]]:
    rig = server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())
    tab = Tab(rig, "tab-a")
    wait_until(tab.holds, 3.0, "the lock")
    enable_robot(rig, "tab-a")
    yield rig, tab
    tab.close()


def _record(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    unit = rig.runtime.registry.unit("r0")

    def find() -> dict[str, Any] | None:
        for row in unit.diagnostics_view().motion_records:
            if row.get("motion_id") == motion_id:
                return dict(row)
        return None

    wait_until(lambda: find() is not None, 3.0, f"the record of {motion_id}")
    row = find()
    assert row is not None
    return row


def _ended_event(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    def find() -> dict[str, Any] | None:
        events, _ = rig.runtime.registry.events.since(0, limit=5000)
        for event in events:
            if (
                event.kind == "motion"
                and event.data.get("motion_id") == motion_id
                and event.data.get("what") == "ended"
            ):
                return dict(event.data)
        return None

    wait_until(lambda: find() is not None, 4.0, f"{motion_id} ended")
    data = find()
    assert data is not None
    return data


def _jog_for(tab: Tab, direction: int, hold_s: float) -> tuple[str, Any]:
    motion_id = tab.start_jog(1, direction)
    tab.wait_motion(motion_id, "started")
    beats = tab.heartbeats(motion_id)
    time.sleep(hold_s)
    return motion_id, beats


def test_each_release_reason_of_the_page_is_recorded(jog_server: tuple[ServerRig, Tab]) -> None:
    rig, tab = jog_server
    for n, reason in enumerate(PAGE_REASONS):
        motion_id, beats = _jog_for(tab, 1 if n % 2 == 0 else -1, 0.12)
        tab.send(
            {"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id, "reason": reason}
        )
        beats.set()
        tab.wait_motion(motion_id, "ended")
        event = _ended_event(rig, motion_id)
        assert (event["end_reason"], event["release_reason"]) == ("released", reason), event
        record = _record(rig, motion_id)
        assert (record["end_reason"], record["release_reason"]) == ("released", reason), record
        wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
    assert not tab.errors()


def test_a_motion_that_ended_otherwise_has_no_release_reason(
    jog_server: tuple[ServerRig, Tab],
) -> None:
    rig, tab = jog_server
    motion_id, beats = _jog_for(tab, 1, 0.15)
    beats.set()  # the heartbeats stop: heartbeat_lost
    tab.wait_motion(motion_id, "ended")
    event = _ended_event(rig, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("heartbeat_lost", None), event
    assert _record(rig, motion_id)["release_reason"] is None


def test_a_release_reason_outside_the_list_is_recorded_as_null_and_the_motion_is_stopped(
    jog_server: tuple[ServerRig, Tab],
) -> None:
    """Ruling 115(f), amending 99: a `motion_stop` from the owner is honoured whatever its reason.
    The motion ends with the heartbeats still arriving, `released` with a null reason, and the
    client is answered `bad_message`. More of this in `test_stop_malformed.py`."""
    rig, tab = jog_server
    motion_id, beats = _jog_for(tab, 1, 0.15)
    try:
        tab.send(
            {"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id, "reason": "released"}
        )
        # the heartbeats go on, so only the stop can end it (the time is in test_stop_malformed)
        tab.wait_motion(motion_id, "ended")
    finally:
        beats.set()
    wait_until(lambda: bool(tab.errors()), 2.0, "the answer")
    assert tab.errors()[-1]["code"] == "bad_message", tab.errors()
    event = _ended_event(rig, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("released", None), event
    assert _record(rig, motion_id)["release_reason"] is None


# -- ruling 108(c) ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [{"cause": "halt_failed"}, {"cause": "halt_failed", "reason": "take over"}, {"cause": 3}],
    ids=["cause", "cause_and_reason", "not_a_string"],
)
def test_a_rest_stop_is_always_the_operators_stop(
    server_factory: ServerFactory, body: dict[str, Any]
) -> None:
    rig = server_factory(robots=1)
    t0 = time.perf_counter_ns()
    response = request(rig, "POST", "/stop", client_id="tab-a", json=body)
    assert response.status_code in (200, 202), response.text
    state = request(rig, "GET", "/robots/r0/state").json()
    assert state["control"]["stop"]["latched"] is True
    assert state["control"]["stop"]["cause"] == "operator", state["control"]["stop"]
    events, _ = rig.runtime.registry.events.since(0, limit=5000)
    latched = [
        e for e in events if e.kind == "stop" and e.data.get("what") == "latched" and e.t_ns >= t0
    ]
    assert [e.data["cause"] for e in latched] == ["operator"]
    assert latched[0].data["phase"] in ("planned_stop", "at_rest"), latched[0].data
