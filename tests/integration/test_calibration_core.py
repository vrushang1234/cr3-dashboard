"""BOARD.md rulings 61, 62, 69 through the core: the applied calibration reaches the loop and the
robot's view, a file for another robot is ignored, an unusable one raises a notice, and one that is
inconsistent at the configured cap is refused (notice, capability reason and command answer).

A simulated robot always uses the provisional values (motion.md 16), so these tests use a core
that is not simulated (a real-robot setup on the fake robot's loopback address, granted phases
0 to 2) and write the calibration file where the core reads it, `data/state/motion-calibration`.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from backend.core.calibration import write_calibration
from backend.core.capabilities import Capability
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from tests.conftest import CoreFactory, CoreRig
from tests.motionutil import (
    enable_and_link,
    fake_config,
    heartbeat,
    jog_command,
    new_id,
    record_of,
    servoj_texts,
    set_speed,
    wait_motion_over,
)
from tests.phase2 import snap, submit, to_enabled

HOST = "127.0.0.1"  # the fake robot's address, which is the configured host
VALUES = {
    "TRACK_LAG_S": 0.25,
    "GUARD_LAG_S": 0.38,
    "SETTLE_TIMEOUT_S": 1.1,
    "STOP_PLANNED_TIMEOUT_S": 1.6,
    "HEARTBEAT_TIMEOUT_MS": 230.0,
}
# The setup of the configuration these cores are built with: the default payload, no end effector.
SETUP = {"payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]}, "tool_reach_mm": 0.0}


def calibration(
    robot_id: str = "r0", values: dict[str, float] | None = None, cap_deg_s: float = 18.0
) -> dict[str, Any]:
    return {
        "format_version": 1,
        "robot_id": robot_id,
        "host": HOST,
        "created_utc": "2026-11-18T10:00:00Z",
        "source_zip": "dashboard-test.zip",
        "coverage": {"complete": True, "missing": []},
        "measured": {
            "tau_s": 0.12,
            "settle_s": 0.55,
            "d_cap_deg": 4.0,
            "v_cap_deg_s": cap_deg_s,
            **SETUP,
        },
        "values": dict(VALUES if values is None else values),
        "applied_utc": "2026-11-18T11:00:00Z",
    }


def real_core(
    core_factory: CoreFactory, tmp_path: Path, document: dict[str, Any] | None, **kwargs: Any
) -> CoreRig:
    """A core that is not simulated, with the calibration file in place before it is built."""
    if document is not None:
        write_calibration(tmp_path / "data", document)
    extra = kwargs.pop("document_extra", None)
    robot_extra = {"joint_limits_deg": [[-150, 150]] * 6, **kwargs.pop("robot_extra", {})}
    return core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra=robot_extra,
        granted=grant_for(2, simulated=False),
        simulated=False,
        document_extra=extra,
        **kwargs,
    )


def notices(rig: CoreRig) -> list[Any]:
    events, _ = rig.events.since(0, limit=5000)
    return [e for e in events if e.kind == "notice"]


def health(rig: CoreRig) -> dict[str, Any]:
    result = rig.core.diagnostics_view().motion_health
    assert result is not None
    return dict(result)


def test_the_provisional_values_are_in_use_without_a_file(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    rig = real_core(core_factory, tmp_path, None)
    assert health(rig)["calibration"]["source"] == "provisional"
    assert health(rig)["calibration"]["provisional"] is True
    control = snap(rig).control
    assert control.calibration_applied is False
    assert control.heartbeat_timeout_ms == 300.0
    assert [n for n in notices(rig) if str(n.data.get("code", "")).startswith("calibration")] == []


def test_an_applied_calibration_reaches_the_robots_view_and_the_health_record(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    rig = real_core(core_factory, tmp_path, calibration())
    control = snap(rig).control
    assert control.calibration_applied is True
    assert control.heartbeat_timeout_ms == 230.0  # the page's settings read this (ruling 69 F9)
    values = health(rig)["calibration"]
    assert values["provisional"] is False
    assert values["source"].startswith("calibration file")
    assert "dashboard-test.zip" in values["source"]
    assert values["values"] == VALUES
    assert [n for n in notices(rig) if str(n.data.get("code", "")).startswith("calibration")] == []
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    assert statuses[Capability.JOG].available
    assert statuses[Capability.STEP].available


@pytest.mark.serial  # a: the stop begins 0.230 to 0.290 s after the last heartbeat
def test_the_calibrated_heartbeat_timeout_is_the_one_the_loops_watchdog_uses(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    rig = real_core(core_factory, tmp_path, calibration())
    enable_and_link(rig)
    set_speed(rig, 0.5)
    motion_id = new_id()
    assert jog_command(rig, 1, 1, motion_id).accepted
    last_ns = 0
    end_at = time.perf_counter() + 0.6
    while time.perf_counter() < end_at:
        last_ns = time.perf_counter_ns()
        heartbeat(rig, motion_id, at_ns=last_ns)
        time.sleep(0.1)
    end = wait_motion_over(rig, motion_id, 3.0)
    assert end.data["end_reason"] == "heartbeat_lost"
    after_s = (record_of(rig, motion_id)["stop_begin_ns"] - last_ns) / 1e9
    # the calibrated 230 ms, plus at most the loop's 30 ms tick and its lateness: not 300 ms
    assert 0.230 <= after_s <= 0.290, after_s


def test_a_value_out_of_bounds_is_clamped_in_use(core_factory: CoreFactory, tmp_path: Path) -> None:
    values = {**VALUES, "HEARTBEAT_TIMEOUT_MS": 900.0, "SETTLE_TIMEOUT_S": 9.0}
    rig = real_core(core_factory, tmp_path, calibration(values=values))
    assert snap(rig).control.heartbeat_timeout_ms == 300.0
    assert health(rig)["calibration"]["values"]["SETTLE_TIMEOUT_S"] == 2.0


def test_a_file_for_another_robot_is_ignored(core_factory: CoreFactory, tmp_path: Path) -> None:
    write_calibration(tmp_path / "data", calibration("r1"))  # r1.json: not r0's
    rig = real_core(core_factory, tmp_path, None)
    assert health(rig)["calibration"]["source"] == "provisional"
    assert snap(rig).control.calibration_applied is False
    assert snap(rig).control.heartbeat_timeout_ms == 300.0
    assert [n for n in notices(rig) if str(n.data.get("code", "")).startswith("calibration")] == []


def test_a_file_for_the_wrong_host_is_unusable_with_an_error_notice(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    document = calibration()
    document["host"] = "192.168.5.99"
    rig = real_core(core_factory, tmp_path, document)
    assert health(rig)["calibration"]["source"] == "provisional"
    found = [n for n in notices(rig) if n.data.get("code") == "calibration_unusable"]
    assert len(found) == 1
    assert found[0].level == "error"
    assert "192.168.5.99" in found[0].message
    assert snap(rig).control.calibration_applied is False


def test_a_corrupt_file_gives_the_provisional_values_and_an_error_notice(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    path = tmp_path / "data" / "state" / "motion-calibration" / "r0.json"
    path.parent.mkdir(parents=True)
    path.write_text("{ this is not json", encoding="utf-8")
    rig = real_core(core_factory, tmp_path, None)
    found = [n for n in notices(rig) if n.data.get("code") == "calibration_unusable"]
    assert len(found) == 1
    assert found[0].level == "error"
    assert health(rig)["calibration"]["provisional"] is True
    assert snap(rig).control.heartbeat_timeout_ms == 300.0


def test_a_simulated_robot_always_uses_the_provisional_values(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    write_calibration(tmp_path / "data", calibration())
    rig = core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
    )
    assert health(rig)["calibration"]["provisional"] is True
    assert snap(rig).control.calibration_applied is False
    assert snap(rig).control.heartbeat_timeout_ms == 300.0
    assert [n for n in notices(rig) if str(n.data.get("code", "")).startswith("calibration")] == []


# -- ruling 61 and 69: refused at the configured cap ---------------------------------------------


def inconsistent_core(core_factory: CoreFactory, tmp_path: Path) -> CoreRig:
    values = {**VALUES, "TRACK_LAG_S": 0.40, "GUARD_LAG_S": 0.45}
    return real_core(
        core_factory,
        tmp_path,
        calibration(values=values, cap_deg_s=36.0),  # measured AT the configured cap (ruling 95)
        document_extra={"limits": {"joint_speed_cap_deg_s": 36.0}},
    )


def test_a_calibration_inconsistent_at_the_cap_is_refused_with_a_notice(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    rig = inconsistent_core(core_factory, tmp_path)
    found = [n for n in notices(rig) if n.data.get("code") == "calibration_inconsistent"]
    assert len(found) == 1
    assert found[0].level == "error"
    assert found[0].robot_id == "r0"
    assert "36" in found[0].message
    assert "config.yaml" in found[0].message
    assert found[0].message.isascii()
    assert not [n for n in notices(rig) if n.data.get("code") == "calibration_unusable"]


def test_a_refused_calibration_shows_in_the_capabilities_and_the_commands_answer_it(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    rig = inconsistent_core(core_factory, tmp_path)
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    for cap in (Capability.JOG, Capability.STEP):
        assert statuses[cap].implemented is True
        assert statuses[cap].unlocked is True
        assert statuses[cap].available is False
        assert statuses[cap].reason == "calibration_inconsistent"
        assert statuses[cap].message
    assert statuses[Capability.POWER].available is True
    to_enabled(rig)
    time.sleep(0.3)
    rig.fake.clear_received()
    for kind, params in (
        (CommandKind.JOG_START, {"motion_id": new_id(), "joint": 1, "direction": 1}),
        (
            CommandKind.PLAN_STEP,
            {"plan_id": "p", "frame": "base", "axis": "x", "direction": 1, "step": 1},
        ),
        (CommandKind.RUN_PLAN, {"motion_id": new_id(), "plan_id": "p"}),
    ):
        result = submit(rig, kind, **params)
        assert (result.accepted, result.code) == (False, "calibration_inconsistent"), kind
    assert servoj_texts(rig) == []
    assert snap(rig).state is RobotState.ENABLED_IDLE  # the arm itself is untouched
    assert snap(rig).control.motion is None


# -- ruling 117(c), M6 8.4 criterion 3: a calibration measured as another setup ------------------


def _without_setup(document: dict[str, Any]) -> dict[str, Any]:
    measured = {k: v for k, v in document["measured"].items() if k not in SETUP}
    return {**document, "measured": measured}


def _with_setup(**changes: Any) -> dict[str, Any]:
    document = calibration()
    document["measured"] = {**document["measured"], **changes}
    return document


@pytest.mark.parametrize(
    ("document", "words"),
    [
        (_without_setup(calibration()), "does not record the payload and the tool reach"),
        (
            _with_setup(payload={"mass_kg": 2.0, "center_mm": [0.0, 0.0, 60.0]}),
            (
                "was measured with payload 2 kg at (0, 0, 60) mm and tool reach 0 mm, but the "
                "configuration has payload 1.3 kg at (0, 0, 60) mm and tool reach 0 mm"
            ),
        ),
        (
            _with_setup(tool_reach_mm=200.0),
            (
                "and tool reach 200 mm, but the configuration has payload 1.3 kg at (0, 0, 60) mm "
                "and tool reach 0 mm"
            ),
        ),
        (
            _with_setup(payload={"mass_kg": 1.3, "center_mm": [0.0, 0.0]}),
            "does not record the payload and the tool reach",
        ),
    ],
    ids=["no-setup", "other-mass", "other-reach", "two-coordinates"],
)
def test_a_calibration_of_another_setup_is_unusable_with_an_error_notice_and_provisional_timeout(
    core_factory: CoreFactory, tmp_path: Path, document: dict[str, Any], words: str
) -> None:
    """Criterion 3 through RobotCore on a robot that is not simulated. Broken by removing the
    setup check from `load_calibration`: the file is then applied and no notice is raised."""
    rig = real_core(core_factory, tmp_path, document)
    found = [n for n in notices(rig) if n.data.get("code") == "calibration_unusable"]
    assert len(found) == 1
    assert found[0].level == "error"
    assert found[0].robot_id == "r0"
    assert words in found[0].message
    assert found[0].message.isascii()
    assert health(rig)["calibration"]["provisional"] is True
    control = snap(rig).control
    assert control.calibration_applied is False
    assert control.heartbeat_timeout_ms == 300.0  # the provisional value, not the file's 230
    assert not [n for n in notices(rig) if n.data.get("code") == "calibration_inconsistent"]


def test_a_calibration_measured_with_the_configured_other_payload_is_applied(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    """The same setup check from the other side: the configuration's payload changed to the
    document's, so the document matches and is applied."""
    document = _with_setup(payload={"mass_kg": 2.0, "center_mm": [1.0, 2.0, 70.0]})
    rig = real_core(
        core_factory,
        tmp_path,
        document,
        robot_extra={"payload": {"mass_kg": 2.0, "center_mm": [1.0, 2.0, 70.0]}},
    )
    assert snap(rig).control.calibration_applied is True
    assert snap(rig).control.heartbeat_timeout_ms == 230.0
    assert not [n for n in notices(rig) if n.data.get("code") == "calibration_unusable"]
