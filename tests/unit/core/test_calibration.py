"""The motion calibration loader (motion.md 16; BOARD.md rulings 61, 62 and 69).

Per robot: one file `data/state/motion-calibration/<robot_id>.json`, read only by that robot's
core, applied only when `robot_id` and `host` match, every value clamped to the bounds of motion.md
16, a file it cannot use giving the provisional values and a reason, and a usable file that is
inconsistent at the configured joint speed cap refused.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.core.calibration import (
    CALIBRATION_FORMAT_VERSION,
    PROVISIONAL,
    CalibratedTimes,
    calibration_path,
    load_calibration,
    write_calibration,
)
from backend.core.config import RobotConfig
from tests.coreutil import make_robot

HOST = "192.168.5.11"
GOOD = {
    "TRACK_LAG_S": 0.25,
    "GUARD_LAG_S": 0.38,
    "SETTLE_TIMEOUT_S": 1.1,
    "STOP_PLANNED_TIMEOUT_S": 1.6,
    "HEARTBEAT_TIMEOUT_MS": 230.0,
}


def document(
    robot_id: str = "cr3", host: str = HOST, values: dict[str, Any] | None = None, **extra: Any
) -> dict[str, Any]:
    return {
        "format_version": CALIBRATION_FORMAT_VERSION,
        "robot_id": robot_id,
        "host": host,
        "created_utc": "2026-11-18T10:00:00Z",
        "source_zip": "dashboard-20261118T100000Z.zip",
        "coverage": {"complete": True, "missing": []},
        "measured": {"tau_s": 0.12, "settle_s": 0.55, "d_cap_deg": 4.0, "v_cap_deg_s": 18.0},
        "values": dict(GOOD if values is None else values),
        **extra,
    }


@pytest.fixture
def robot(tmp_path: Path) -> RobotConfig:
    return make_robot(tmp_path / "cfg", "cr3", HOST)


def test_the_file_is_per_robot_under_the_state_folder(tmp_path: Path) -> None:
    assert (
        calibration_path(tmp_path, "cr3") == tmp_path / "state" / "motion-calibration" / "cr3.json"
    )
    for bad in ("", "../x", "CR3", "a b", "x" * 33, "1abc"):
        with pytest.raises(ValueError, match=r"\w"):
            calibration_path(tmp_path, bad)


def test_without_a_file_the_provisional_values_are_in_use(
    tmp_path: Path, robot: RobotConfig
) -> None:
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL == "provisional"
    assert result.problems == ()
    assert result.refusal is None
    assert result.times == CalibratedTimes(1.0, 1.5, 300.0)
    assert result.thresholds is not None
    assert (result.thresholds.track_lag_s, result.thresholds.guard_lag_s) == (0.20, 0.30)
    assert (result.thresholds.track_margin_deg, result.thresholds.guard_margin_deg) == (1.0, 2.0)
    assert result.thresholds.guard_ceiling_deg == 10.0


def test_a_good_file_for_this_robot_is_applied_and_its_source_names_it(
    tmp_path: Path, robot: RobotConfig
) -> None:
    write_calibration(tmp_path, document(applied_utc="2026-11-18T11:00:00Z"))
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.problems == ()
    assert result.refusal is None
    assert result.source != PROVISIONAL
    assert result.source.startswith("calibration file")
    assert "dashboard-20261118T100000Z.zip" in result.source
    assert "2026-11-18T11:00:00Z" in result.source
    assert result.source.isascii()
    assert result.thresholds is not None
    assert result.thresholds.track_lag_s == 0.25
    assert result.thresholds.guard_lag_s == 0.38
    assert result.times == CalibratedTimes(1.1, 1.6, 230.0)
    # the margins and the ceiling are never calibrated
    assert (result.thresholds.track_margin_deg, result.thresholds.guard_margin_deg) == (1.0, 2.0)
    assert result.thresholds.guard_ceiling_deg == 10.0


def test_write_calibration_names_the_file_by_the_documents_robot_and_keeps_a_backup(
    tmp_path: Path,
) -> None:
    path, backup = write_calibration(tmp_path, document("alpha"))
    assert path == calibration_path(tmp_path, "alpha")
    assert backup is None
    assert json.loads(path.read_text(encoding="utf-8"))["robot_id"] == "alpha"
    path2, backup2 = write_calibration(
        tmp_path, document("alpha", values={**GOOD, "TRACK_LAG_S": 0.3})
    )
    assert path2 == path
    assert backup2 is not None
    assert backup2.exists()
    assert json.loads(backup2.read_text(encoding="utf-8"))["values"]["TRACK_LAG_S"] == 0.25
    with pytest.raises(ValueError, match=r"\w"):
        write_calibration(tmp_path, {**document(), "robot_id": "../evil"})
    with pytest.raises(ValueError, match=r"\w"):
        write_calibration(tmp_path, {k: v for k, v in document().items() if k != "robot_id"})


def test_a_file_for_another_robot_is_never_read(tmp_path: Path, robot: RobotConfig) -> None:
    write_calibration(tmp_path, document("other"))  # other.json
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL
    assert result.problems == ()  # not even looked at: no complaint about it


def test_a_file_whose_content_names_another_robot_or_host_is_ignored_with_a_reason(
    tmp_path: Path, robot: RobotConfig
) -> None:
    path = calibration_path(tmp_path, "cr3")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document("other")), encoding="utf-8")
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL
    assert len(result.problems) == 1
    assert "other" in result.problems[0]
    path.write_text(json.dumps(document("cr3", host="192.168.5.99")), encoding="utf-8")
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL
    assert len(result.problems) == 1
    assert "192.168.5.99" in result.problems[0]
    assert HOST in result.problems[0]


@pytest.mark.parametrize(
    "content",
    [
        b"not json at all",
        b"[]",
        b'{"format_version": 99, "robot_id": "cr3"}',
        b"",
    ],
    ids=["garbage", "list", "newer-format", "empty"],
)
def test_a_corrupt_file_gives_the_provisional_values_and_a_reason(
    tmp_path: Path, robot: RobotConfig, content: bytes
) -> None:
    path = calibration_path(tmp_path, "cr3")
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL
    assert result.times == CalibratedTimes()
    assert result.thresholds is not None
    assert result.thresholds.track_lag_s == 0.20
    assert result.refusal is None
    assert len(result.problems) == 1


@pytest.mark.parametrize(
    "values",
    [
        {k: v for k, v in GOOD.items() if k != "SETTLE_TIMEOUT_S"},
        {**GOOD, "TRACK_LAG_S": "slow"},
        {**GOOD, "GUARD_LAG_S": float("nan")},
        {**GOOD, "HEARTBEAT_TIMEOUT_MS": None},
        {**GOOD, "TRACK_LAG_S": True},
    ],
    ids=["missing", "text", "nan", "null", "bool"],
)
def test_a_file_with_a_missing_or_unusable_value_gives_the_provisional_values(
    tmp_path: Path, robot: RobotConfig, values: dict[str, Any]
) -> None:
    path = calibration_path(tmp_path, "cr3")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document(values=values)), encoding="utf-8")
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.source == PROVISIONAL
    assert len(result.problems) == 1


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("TRACK_LAG_S", 0.01, 0.05),
        ("TRACK_LAG_S", 5.0, 0.40),
        ("SETTLE_TIMEOUT_S", 0.1, 0.5),
        ("SETTLE_TIMEOUT_S", 9.0, 2.0),
        ("STOP_PLANNED_TIMEOUT_S", 0.2, 1.0),
        ("STOP_PLANNED_TIMEOUT_S", 9.0, 2.5),
        ("HEARTBEAT_TIMEOUT_MS", 50.0, 200.0),
        ("HEARTBEAT_TIMEOUT_MS", 900.0, 300.0),
    ],
)
def test_every_value_is_clamped_to_its_bounds(
    tmp_path: Path, robot: RobotConfig, name: str, value: float, expected: float
) -> None:
    values = {**GOOD, name: value}
    if name == "TRACK_LAG_S":
        values["GUARD_LAG_S"] = 0.5
    write_calibration(tmp_path, document(values=values))
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.problems == ()
    assert result.refusal is None
    assert result.thresholds is not None
    got = {
        "TRACK_LAG_S": result.thresholds.track_lag_s,
        "SETTLE_TIMEOUT_S": result.times.settle_timeout_s,
        "STOP_PLANNED_TIMEOUT_S": result.times.stop_planned_timeout_s,
        "HEARTBEAT_TIMEOUT_MS": result.times.heartbeat_timeout_ms,
    }[name]
    assert got == pytest.approx(expected)


@pytest.mark.parametrize(
    ("track", "guard", "expected_guard"),
    [(0.20, 0.21, 0.25), (0.40, 0.30, 0.45), (0.30, 0.9, 0.50)],
)
def test_the_guard_lag_is_clamped_from_the_clamped_tracking_lag_plus_0_05_up_to_0_5(
    tmp_path: Path, robot: RobotConfig, track: float, guard: float, expected_guard: float
) -> None:
    write_calibration(
        tmp_path, document(values={**GOOD, "TRACK_LAG_S": track, "GUARD_LAG_S": guard})
    )
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert result.thresholds is not None
    assert result.thresholds.track_lag_s == pytest.approx(track)
    assert result.thresholds.guard_lag_s == pytest.approx(expected_guard)


def _measured_at(cap: float) -> dict[str, float]:
    return {"tau_s": 0.12, "settle_s": 0.55, "d_cap_deg": 4.0, "v_cap_deg_s": cap}


def test_a_calibration_inconsistent_at_the_configured_cap_is_refused_not_ignored(
    tmp_path: Path, robot: RobotConfig
) -> None:
    # Ruling 61 with a document measured AT the configured cap (ruling 95 makes a lower one
    # unusable). Tracking 0.40 s and guard 0.45 s: at 18 deg/s 8.2 deg against 10 deg, fine; at
    # 36 deg/s the tracking window (15.4 deg) is beyond the guard window (10 deg).
    values = {**GOOD, "TRACK_LAG_S": 0.40, "GUARD_LAG_S": 0.45}
    write_calibration(tmp_path, document(values=values, measured=_measured_at(18.0)))
    fine = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert fine.refusal is None
    assert fine.thresholds is not None
    write_calibration(tmp_path, document(values=values, measured=_measured_at(36.0)))
    refused = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=36.0)
    assert refused.thresholds is None
    assert refused.refusal is not None
    assert "tracking window" in refused.refusal
    assert refused.problems == ()
    assert refused.source != PROVISIONAL  # it is the applied file that was refused
    assert refused.times.heartbeat_timeout_ms == 230.0


def test_a_document_measured_below_the_configured_cap_is_unusable_ruling_95(
    tmp_path: Path, robot: RobotConfig
) -> None:
    write_calibration(tmp_path, document(measured=_measured_at(18.0)))
    result = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=36.0)
    assert result.source == PROVISIONAL
    assert result.refusal is None
    assert result.times == CalibratedTimes()  # the provisional values, not the file's
    assert len(result.problems) == 1
    assert "18" in result.problems[0]
    assert "36" in result.problems[0]
    assert result.thresholds is not None
    assert result.thresholds.joint_speed_cap_deg_s == 36.0
    # measured at or above the configured cap: usable
    again = load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)
    assert again.source != PROVISIONAL
    assert again.problems == ()


def test_the_cap_itself_must_be_a_speed_the_thresholds_accept(
    tmp_path: Path, robot: RobotConfig
) -> None:
    for cap in (0.0, -1.0, 36.5):
        with pytest.raises(ValueError, match=r"\w"):
            load_calibration(tmp_path, robot, joint_speed_cap_deg_s=cap)


def test_two_robots_each_read_only_their_own_file(tmp_path: Path) -> None:
    a = make_robot(tmp_path / "a", "alpha", HOST)
    b = make_robot(tmp_path / "b", "beta", HOST)
    write_calibration(tmp_path, document("alpha", values={**GOOD, "SETTLE_TIMEOUT_S": 0.9}))
    write_calibration(tmp_path, document("beta", values={**GOOD, "SETTLE_TIMEOUT_S": 1.7}))
    assert load_calibration(tmp_path, a, joint_speed_cap_deg_s=18.0).times.settle_timeout_s == 0.9
    assert load_calibration(tmp_path, b, joint_speed_cap_deg_s=18.0).times.settle_timeout_s == 1.7
