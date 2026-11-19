"""F11 and F12 (BOARD.md ruling 71) and F9 (ruling 69): the robot's view carries the jog cap of
each joint, the tool reach in use and whether the applied calibration is the one in use, and the
settings carry the robot's heartbeat timeout.

Through the core (`ControlView`) and through the API (`GET /robots/{id}/state`, `control`). The
values are those of `motion.md` 9.1 and 9.2: `lever[j] = lever_base_mm[j] + extent`, `extent =
max(|xyz of the active tool frame|, end_effector.reach_mm or 0)`, `jog_cap[j] = min(Vcap, Vt /
(lever[j] * pi / 180))`, `lever_base_mm = (758.4, 758.4, 484.4, 221.0, 105.0, 0.0)`.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from backend.core.calibration import write_calibration
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobotConfig
from backend.sim.kinematics import Pose
from tests.conftest import CoreFactory
from tests.motionutil import fake_config, motion_rig
from tests.phase2 import snap
from tests.serverutil import build_server, request, stop_server
from tests.support import wait_until
from tests.wsutil import control

LEVER_BASE = (758.4, 758.4, 484.4, 221.0, 105.0, 0.0)


def expected_caps(extent_mm: float, v_cap: float = 18.0, tool_cap: float = 250.0) -> list[float]:
    out = []
    for base in LEVER_BASE:
        lever = base + extent_mm
        out.append(v_cap if lever <= 0.0 else min(v_cap, tool_cap / (lever * math.pi / 180.0)))
    return out


def test_with_no_end_effector_and_the_flange_as_tool_the_caps_are_the_joint_cap(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    control_view = snap(rig).control
    assert control_view.tool_reach_mm == 0.0
    assert control_view.jog_caps_deg_s is not None
    assert list(control_view.jog_caps_deg_s) == pytest.approx(expected_caps(0.0))
    assert list(control_view.jog_caps_deg_s) == pytest.approx([18.0] * 6)  # 250/(758.4 rad) > 18
    assert control_view.calibration_applied is False


def test_the_default_end_effector_reach_of_200_mm_gives_14_9_14_9_and_18s(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, robot_extra={"end_effector": {"driver": "dh_ag145"}})
    view = snap(rig).control
    assert view.tool_reach_mm == 200.0
    assert view.jog_caps_deg_s is not None
    assert list(view.jog_caps_deg_s) == pytest.approx(expected_caps(200.0))
    assert [round(c, 1) for c in view.jog_caps_deg_s] == [14.9, 14.9, 18.0, 18.0, 18.0, 18.0]


def test_a_configured_reach_changes_the_reach_and_the_caps(core_factory: CoreFactory) -> None:
    rig = motion_rig(
        core_factory,
        robot_extra={"end_effector": {"driver": "dh_ag145", "reach_mm": 350.0}},
        document_extra={"limits": {"joint_speed_cap_deg_s": 30.0, "tool_speed_cap_mm_s": 100.0}},
    )
    view = snap(rig).control
    assert view.tool_reach_mm == 350.0
    assert view.jog_caps_deg_s is not None
    assert list(view.jog_caps_deg_s) == pytest.approx(expected_caps(350.0, 30.0, 100.0))
    assert view.jog_caps_deg_s[0] < 8.0  # 100 mm/s at 1108 mm


def test_the_active_tool_frame_adds_to_the_lever_arms(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory, enable=False)
    rig.fake.define_frame("tool", 1, Pose(60.0, -40.0, 100.0, 0.0, 0.0, 0.0))  # |xyz| = 124.5 mm
    rig.fake.select_frames(user_index=0, tool_index=1)
    extent = math.sqrt(60.0**2 + 40.0**2 + 100.0**2)
    wait_until(
        lambda: (
            snap(rig).control.jog_caps_deg_s is not None
            and snap(rig).control.jog_caps_deg_s[0] < 17.5
        ),
        5.0,
        "caps follow the tool frame",
    )
    view = snap(rig).control
    assert view.jog_caps_deg_s is not None
    assert list(view.jog_caps_deg_s) == pytest.approx(expected_caps(extent), rel=1e-3)
    # Whether `tool_reach_mm` then shows the extent of motion.md 9.1 or only the end effector's
    # configured reach is not settled by ruling 71 ("the tool reach in use"); it is not asserted.


# -- through the API -----------------------------------------------------------------------------


def test_the_api_state_carries_the_three_fields(tmp_path: Path) -> None:
    rig = build_server(
        tmp_path,
        robots=1,
        fake_config=fake_config(),
        robot_extra={
            "joint_limits_deg": [[-150, 150]] * 6,
            "end_effector": {"driver": "dh_ag145"},
        },
    )
    try:
        wait_until(lambda: snap_state(rig)["control"]["jog_caps_deg_s"] is not None, 5.0)
        control_info = snap_state(rig)["control"]
        assert [round(c, 1) for c in control_info["jog_caps_deg_s"]] == [
            14.9, 14.9, 18.0, 18.0, 18.0, 18.0,
        ]  # fmt: skip
        assert control_info["tool_reach_mm"] == 200.0
        assert control_info["calibration_applied"] is False
        # the descriptor says the jog and step capabilities are available
        robot = request(rig, "GET", "/robots/r0").json()
        names = {c["name"]: c for c in robot["capabilities"]}
        assert names["jog"]["available"] is True
        assert names["step"]["available"] is True
    finally:
        stop_server(rig)


def snap_state(rig: Any) -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", "/robots/r0/state").json()
    return body


def test_an_applied_calibration_shows_on_the_page_and_sets_the_heartbeat_timeout(
    tmp_path: Path,
) -> None:
    # A real (not simulated) robot at the fake's address, phases 0 to 2 passed, with the
    # calibration file in place before the server starts.
    data = tmp_path / "data"
    write_phase_lock(data, [PhaseRecord("r0", "127.0.0.1", 2)])
    write_calibration(
        data,
        {
            "format_version": 1,
            "robot_id": "r0",
            "host": "127.0.0.1",
            "created_utc": "2026-11-18T10:00:00Z",
            "source_zip": "dashboard-test.zip",
            "coverage": {"complete": True, "missing": []},
            "measured": {
                "tau_s": 0.12,
                "settle_s": 0.55,
                "d_cap_deg": 4.0,
                "v_cap_deg_s": 18.0,
                "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
                "tool_reach_mm": 0.0,
            },
            "values": {
                "TRACK_LAG_S": 0.25,
                "GUARD_LAG_S": 0.38,
                "SETTLE_TIMEOUT_S": 1.1,
                "STOP_PLANNED_TIMEOUT_S": 1.6,
                "HEARTBEAT_TIMEOUT_MS": 230.7,
            },
            "applied_utc": "2026-11-18T11:00:00Z",
        },
    )
    rig = build_server(
        tmp_path,
        robots=1,
        fake_config=FakeRobotConfig(time_scale=20.0),
        simulated=False,
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
    )
    try:
        wait_until(lambda: snap_state(rig)["control"]["calibration_applied"], 5.0)
        # the page's settings read the robot's own timeout, rounded down (F9)
        client, welcome, _ = control(rig, "tab-a", sync=False)
        try:
            assert welcome["settings"]["heartbeat_timeout_ms"] == 230
            assert welcome["settings"]["heartbeat_interval_ms"] == 100
        finally:
            client.close()
        bootstrap = request(rig, "GET", "/bootstrap").json()
        assert bootstrap["control"]["heartbeat_timeout_ms"] == 230
        # and the robot's capabilities are the unlocked ones of phase 2
        robot = request(rig, "GET", "/robots/r0").json()
        names = {c["name"]: c for c in robot["capabilities"]}
        assert names["jog"]["available"] is True
    finally:
        stop_server(rig)
