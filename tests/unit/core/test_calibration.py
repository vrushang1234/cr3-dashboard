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
    Setup,
    calibration_path,
    load_calibration,
    setup_matches,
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
# The setup of `make_robot`'s configuration: the default payload, no end effector (117(c)).
SETUP = {"payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]}, "tool_reach_mm": 0.0}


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
        "measured": {
            "tau_s": 0.12,
            "settle_s": 0.55,
            "d_cap_deg": 4.0,
            "v_cap_deg_s": 18.0,
            **SETUP,
        },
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


def _measured_at(cap: float) -> dict[str, Any]:
    return {"tau_s": 0.12, "settle_s": 0.55, "d_cap_deg": 4.0, "v_cap_deg_s": cap, **SETUP}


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


# -- ruling 117(c), M6 8.4: a calibration is bound to the payload and the tool reach -------------

NO_SETUP_WORDS = (
    "cr3.json does not record the payload and the tool reach it was measured with (it was made "
    "before calibrations recorded them). Run characterise report again on the diagnostics file of "
    "the characterisation run, then characterise apply."
)


def with_measured(**changes: Any) -> dict[str, Any]:
    """The good document with `measured` changed; a value `...` removes that key."""
    doc = document()
    measured = {**doc["measured"], **changes}
    doc["measured"] = {k: v for k, v in measured.items() if v is not ...}
    return doc


def other_words(was: tuple[str, ...], now: tuple[str, ...]) -> str:
    """The words of a setup that does not match; each tuple is (mass, x, y, z, reach)."""
    m, x, y, z, r = was
    m2, x2, y2, z2, r2 = now
    return (
        f"cr3.json was measured with payload {m} kg at ({x}, {y}, {z}) mm and tool reach {r} mm, "
        f"but the configuration has payload {m2} kg at ({x2}, {y2}, {z2}) mm and tool reach {r2} "
        "mm: the arm was measured as another setup. Run the characterisation again."
    )


DEFAULT_NOW = ("1.3", "0", "0", "60", "0")  # the configuration of the `robot` fixture


def robot_with(
    tmp_path: Path,
    *,
    mass: float | None = None,
    center: tuple[float, float, float] | None = None,
    reach: float | None = None,
) -> RobotConfig:
    """A configuration with the given payload and, when `reach` is given, an end effector."""
    extra: dict[str, Any] = {}
    payload: dict[str, Any] = {}
    if mass is not None:
        payload["mass_kg"] = mass
    if center is not None:
        payload["center_mm"] = list(center)
    if payload:
        extra["payload"] = payload
    if reach is not None:
        extra["end_effector"] = {"driver": "dh_ag145", "reach_mm": reach}
    return make_robot(tmp_path / "cfg", "cr3", HOST, **extra)


def stored_load(tmp_path: Path, doc: dict[str, Any], robot: RobotConfig) -> Any:
    path = calibration_path(tmp_path, "cr3")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return load_calibration(tmp_path, robot, joint_speed_cap_deg_s=18.0)


def assert_provisional_with(result: Any, words: str) -> None:
    assert result.source == PROVISIONAL
    assert result.refusal is None
    assert result.times == CalibratedTimes()  # the provisional 1.0 / 1.5 / 300, not the file's
    assert result.thresholds is not None
    assert (result.thresholds.track_lag_s, result.thresholds.guard_lag_s) == (0.20, 0.30)
    assert result.problems == (words,)
    assert result.problems[0].isascii()


PAYLOAD_OK = {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]}


@pytest.mark.parametrize(
    "measured_changes",
    [
        {"payload": ...},
        {"tool_reach_mm": ...},
        {"payload": ..., "tool_reach_mm": ...},
        {"payload": "1.3 kg"},
        {"payload": [1.3, 0.0, 0.0, 60.0]},
        {"payload": {**PAYLOAD_OK, "mass_kg": "1.3"}},
        {"payload": {**PAYLOAD_OK, "center_mm": "0,0,60"}},
        {"payload": {**PAYLOAD_OK, "center_mm": [0.0, 60.0]}},
        {"payload": {**PAYLOAD_OK, "center_mm": [0.0, 0.0, 60.0, 1.0]}},
        {"payload": {**PAYLOAD_OK, "center_mm": [0.0, "0", 60.0]}},
        {"payload": {**PAYLOAD_OK, "mass_kg": float("nan")}},
        {"payload": {**PAYLOAD_OK, "center_mm": [0.0, float("nan"), 60.0]}},
        {"payload": {**PAYLOAD_OK, "center_mm": [0.0, 0.0, float("inf")]}},
        {"payload": {**PAYLOAD_OK, "mass_kg": True}},
        {"payload": {**PAYLOAD_OK, "center_mm": [False, 0.0, 60.0]}},
        {"payload": {"mass_kg": 1.3}},
        {"payload": {"center_mm": [0.0, 0.0, 60.0]}},
        {"tool_reach_mm": "0"},
        {"tool_reach_mm": float("nan")},
        {"tool_reach_mm": True},
        {"tool_reach_mm": None},
    ],
    ids=[
        "no-payload",
        "no-reach",
        "neither",
        "string-payload",
        "list-payload",
        "string-mass",
        "string-centre",
        "two-coordinates",
        "four-coordinates",
        "string-coordinate",
        "nan-mass",
        "nan-coordinate",
        "inf-coordinate",
        "boolean-mass",
        "boolean-coordinate",
        "no-centre",
        "no-mass",
        "string-reach",
        "nan-reach",
        "boolean-reach",
        "null-reach",
    ],
)
def test_the_loader_gives_the_provisional_values_for_a_document_without_a_usable_setup(
    tmp_path: Path, robot: RobotConfig, measured_changes: dict[str, Any]
) -> None:
    """M6 8.4 criterion 3. Broken by removing the setup check from `load_calibration`."""
    result = stored_load(tmp_path, with_measured(**measured_changes), robot)
    assert result.source == PROVISIONAL
    assert result.times == CalibratedTimes()
    assert result.refusal is None
    assert len(result.problems) == 1
    assert result.problems[0] == NO_SETUP_WORDS


@pytest.mark.parametrize(
    ("changes", "was"),
    [
        ({"payload": {**PAYLOAD_OK, "mass_kg": 1.302}}, ("1.302", "0", "0", "60", "0")),
        (
            {"payload": {**PAYLOAD_OK, "center_mm": [0.02, 0.0, 60.0]}},
            ("1.3", "0.02", "0", "60", "0"),
        ),
        (
            {"payload": {**PAYLOAD_OK, "center_mm": [0.0, -0.02, 60.0]}},
            ("1.3", "0", "-0.02", "60", "0"),
        ),
        (
            {"payload": {**PAYLOAD_OK, "center_mm": [0.0, 0.0, 60.02]}},
            ("1.3", "0", "0", "60.02", "0"),
        ),
        ({"tool_reach_mm": 0.02}, ("1.3", "0", "0", "60", "0.02")),
        ({"tool_reach_mm": 200}, ("1.3", "0", "0", "60", "200")),
    ],
    ids=["mass", "x", "y", "z", "reach", "reach-200-without-end-effector"],
)
def test_the_loader_refuses_a_setup_that_differs_by_more_than_the_tolerance_with_the_words(
    tmp_path: Path, robot: RobotConfig, changes: dict[str, Any], was: tuple[str, ...]
) -> None:
    """M6 8.4 criterion 3, the exact words. The configuration is the default payload (1.3 kg at
    (0, 0, 60) mm) and no end effector (reach 0)."""
    result = stored_load(tmp_path, with_measured(**changes), robot)
    assert_provisional_with(result, other_words(was, DEFAULT_NOW))


def test_the_words_name_the_configurations_setup_when_it_has_an_end_effector(
    tmp_path: Path,
) -> None:
    robot = robot_with(tmp_path, mass=2.5, center=(1.5, -2.0, 80.0), reach=200.0)
    result = stored_load(tmp_path, document(), robot)  # measured with 1.3 kg and no reach
    assert_provisional_with(result, other_words(DEFAULT_NOW, ("2.5", "1.5", "-2", "80", "200")))


def test_a_document_with_no_reach_is_refused_against_a_configuration_with_an_end_effector(
    tmp_path: Path,
) -> None:
    robot = robot_with(tmp_path, reach=200.0)  # the default payload, reach 200
    result = stored_load(tmp_path, document(), robot)  # reach 0
    assert_provisional_with(result, other_words(DEFAULT_NOW, ("1.3", "0", "0", "60", "200")))


def test_a_document_with_a_matching_reach_is_applied_against_an_end_effector(
    tmp_path: Path,
) -> None:
    robot = robot_with(tmp_path, reach=200.0)
    result = stored_load(tmp_path, with_measured(tool_reach_mm=200.0), robot)
    assert result.problems == ()
    assert result.source != PROVISIONAL
    assert result.times == CalibratedTimes(1.1, 1.6, 230.0)


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"payload": {"mass_kg": 1.3005, "center_mm": [0.005, -0.005, 60.005]}},
        {"payload": {"mass_kg": 1.2995, "center_mm": [0.0, 0.0, 59.995]}},
        {"tool_reach_mm": 0.005},
    ],
    ids=["exact", "above", "below", "reach"],
)
def test_a_setup_inside_the_tolerances_is_applied(
    tmp_path: Path, robot: RobotConfig, changes: dict[str, Any]
) -> None:
    result = stored_load(tmp_path, with_measured(**changes), robot)
    assert result.problems == ()
    assert result.source != PROVISIONAL
    assert result.times == CalibratedTimes(1.1, 1.6, 230.0)


def test_a_setup_written_with_integers_is_a_setup(tmp_path: Path) -> None:
    robot = robot_with(tmp_path, mass=1.0, center=(0.0, 0.0, 60.0))
    doc = with_measured(payload={"mass_kg": 1, "center_mm": [0, 0, 60]}, tool_reach_mm=0)
    result = stored_load(tmp_path, doc, robot)
    assert result.problems == ()
    assert result.source != PROVISIONAL


def test_the_tolerances_are_inclusive_at_exactly_0_001_kg_and_0_01_mm(tmp_path: Path) -> None:
    """Zeros are used so that no floating point noise enters the difference: 0.001 - 0.0 is
    exactly 0.001 and 0.01 - 0.0 exactly 0.01."""
    robot = robot_with(tmp_path, mass=0.0, center=(0.0, 0.0, 0.0), reach=0.0)

    def doc(mass: float, centre: tuple[float, float, float], reach: float) -> dict[str, Any]:
        return with_measured(
            payload={"mass_kg": mass, "center_mm": list(centre)}, tool_reach_mm=reach
        )

    at = stored_load(tmp_path, doc(0.001, (0.01, 0.01, 0.01), 0.01), robot)
    assert at.problems == ()
    assert at.source != PROVISIONAL
    for bad in (
        doc(0.0011, (0.0, 0.0, 0.0), 0.0),
        doc(0.0, (0.0101, 0.0, 0.0), 0.0),
        doc(0.0, (0.0, 0.0101, 0.0), 0.0),
        doc(0.0, (0.0, 0.0, 0.0101), 0.0),
        doc(0.0, (0.0, 0.0, 0.0), 0.0101),
    ):
        result = stored_load(tmp_path, bad, robot)
        assert result.source == PROVISIONAL
        assert len(result.problems) == 1
        assert "another setup" in result.problems[0]


# Ruling 119(d): "differs by at most the tolerance" has 1e-9 of slack for floating point. These
# pairs have a difference that is not exactly the tolerance in binary (1.301 - 1.3 is a little
# above 0.001, 0.501 - 0.5 and 60.01 - 60 a little off in either direction), and all of them are
# at the tolerance as written.
AT_TOLERANCE = [
    # (configured mass, configured z, measured changes, id)
    (0.5, 60.0, {"payload": {"mass_kg": 0.501, "center_mm": [0.0, 0.0, 60.0]}}, "mass-0.501-0.5"),
    (0.5, 60.0, {"payload": {"mass_kg": 0.499, "center_mm": [0.0, 0.0, 60.0]}}, "mass-0.499-0.5"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.301, "center_mm": [0.0, 0.0, 60.0]}}, "mass-1.301-1.3"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.299, "center_mm": [0.0, 0.0, 60.0]}}, "mass-1.299-1.3"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.01]}}, "z-60.01-60"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 59.99]}}, "z-59.99-60"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.01, 0.0, 60.0]}}, "x-0.01-0"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.0, -0.01, 60.0]}}, "y-minus-0.01-0"),
    (1.3, 60.0, {"tool_reach_mm": 0.01}, "reach-0.01-0"),
]
BEYOND_TOLERANCE = [
    (0.5, 60.0, {"payload": {"mass_kg": 0.5011, "center_mm": [0.0, 0.0, 60.0]}}, "mass-0.5011-0.5"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.011]}}, "z-60.011-60"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.011, 0.0, 60.0]}}, "x-0.011-0"),
    (1.3, 60.0, {"payload": {"mass_kg": 1.3, "center_mm": [0.0, -0.011, 60.0]}}, "y-0.011-0"),
    (1.3, 60.0, {"tool_reach_mm": 0.011}, "reach-0.011-0"),
]


@pytest.mark.parametrize(
    ("mass", "z_mm", "changes"), [c[:3] for c in AT_TOLERANCE], ids=[c[3] for c in AT_TOLERANCE]
)
def test_a_difference_at_the_tolerance_matches_whatever_the_floating_point_says(
    tmp_path: Path, mass: float, z_mm: float, changes: dict[str, Any]
) -> None:
    robot = robot_with(tmp_path, mass=mass, center=(0.0, 0.0, z_mm))
    result = stored_load(tmp_path, with_measured(**changes), robot)
    assert result.problems == ()
    assert result.source != PROVISIONAL
    assert result.times == CalibratedTimes(1.1, 1.6, 230.0)


@pytest.mark.parametrize(
    ("mass", "z_mm", "changes"),
    [c[:3] for c in BEYOND_TOLERANCE],
    ids=[c[3] for c in BEYOND_TOLERANCE],
)
def test_a_difference_just_beyond_the_tolerance_does_not_match(
    tmp_path: Path, mass: float, z_mm: float, changes: dict[str, Any]
) -> None:
    robot = robot_with(tmp_path, mass=mass, center=(0.0, 0.0, z_mm))
    result = stored_load(tmp_path, with_measured(**changes), robot)
    assert result.source == PROVISIONAL
    assert len(result.problems) == 1
    assert "another setup" in result.problems[0]


def test_setup_matches_directly_at_and_beyond_the_tolerance() -> None:
    def setup(mass: float, z_mm: float, reach: float = 0.0, x_mm: float = 0.0) -> Setup:
        return Setup(mass, (x_mm, 0.0, z_mm), reach)

    assert setup_matches(setup(0.501, 60.0), setup(0.5, 60.0))
    assert setup_matches(setup(1.301, 60.0), setup(1.3, 60.0))
    assert setup_matches(setup(1.3, 60.01), setup(1.3, 60.0))
    assert setup_matches(setup(1.3, 60.0, x_mm=0.01), setup(1.3, 60.0))
    assert setup_matches(setup(1.3, 60.0, reach=0.01), setup(1.3, 60.0))
    assert setup_matches(setup(1.3, 60.0), setup(1.301, 60.0))  # the other way round
    assert not setup_matches(setup(0.5011, 60.0), setup(0.5, 60.0))
    assert not setup_matches(setup(1.3, 60.011), setup(1.3, 60.0))
    assert not setup_matches(setup(1.3, 60.0, reach=0.011), setup(1.3, 60.0))
    assert not setup_matches(setup(1.3, 60.0), setup(1.3011, 60.0))


def test_the_order_of_the_loader_checks_is_cap_then_setup_then_values(
    tmp_path: Path, robot: RobotConfig
) -> None:
    """A document wrong in all three ways says the cap; one right at the cap but with no setup
    and bad values says the setup; the values are only looked at after both."""
    bad_values = {k: v for k, v in GOOD.items() if k != "SETTLE_TIMEOUT_S"}
    everything = with_measured(v_cap_deg_s=10.0, payload=...)
    everything["values"] = bad_values
    result = stored_load(tmp_path, everything, robot)
    assert result.problems[0].startswith("cr3.json was measured at a joint speed cap of 10")
    no_setup = with_measured(payload=...)
    no_setup["values"] = bad_values
    assert stored_load(tmp_path, no_setup, robot).problems == (NO_SETUP_WORDS,)
    wrong_setup = with_measured(tool_reach_mm=50.0)
    wrong_setup["values"] = bad_values
    assert "another setup" in stored_load(tmp_path, wrong_setup, robot).problems[0]
    right = document()
    right["values"] = bad_values
    problem = stored_load(tmp_path, right, robot).problems[0]
    assert "SETTLE_TIMEOUT_S" in problem
    assert "another setup" not in problem


def test_the_robot_id_and_host_are_checked_before_the_setup(
    tmp_path: Path, robot: RobotConfig
) -> None:
    doc = with_measured(payload=...)
    doc["host"] = "192.168.5.99"
    result = stored_load(tmp_path, doc, robot)
    assert "192.168.5.99" in result.problems[0]
    assert "payload" not in result.problems[0]
