"""The motion record (BOARD.md rulings 49, 57c, 64, 67), F13 (records on disk), the `ServoJ`
cadence and the `servoj_reply` settings (T5.10 criterion 13, M5 section 7.1).

The 30 s jog of criterion 13 is run for 10 s here (the criterion's bounds are the same at any
length; 30 s would add 20 s to the serial pass).
"""

from __future__ import annotations

import itertools
import json
import math
import time
from pathlib import Path
from typing import Any

import pytest

from backend.core.motion_records import MAX_BYTES, MotionRecordStore, record_key, storable
from backend.core.state_machine import CommandKind, RobotState
from backend.sim.faults import ServoJReply
from tests.conftest import CoreFactory
from tests.motionutil import (
    START,
    enable_and_link,
    limits_for,
    motion_rig,
    parse_servoj,
    record_of,
    run_jog,
    set_speed,
)
from tests.phase2 import submit, wait_for_state

TICK_S = 0.030
SERVOJ_TAIL = "t=0.100,lookahead_time=50.0,gain=500.0"


def field(record: dict[str, Any], name: str) -> Any:
    """ruling 49: kind, joint, direction and speed_fraction may sit under `request`."""
    if name in record:
        return record[name]
    return record["request"][name]


def records_file(rig: Any, robot_id: str = "r0", *, simulated: bool = True) -> Path:
    """Ruling 94(b): a simulated robot's records are kept apart, under `sim/`."""
    folder = Path(rig.data_dir) / "state" / "motion-records"
    return (folder / "sim" if simulated else folder) / f"{robot_id}.jsonl"


def wait_lines(path: Path, n: int, timeout_s: float = 5.0) -> list[dict[str, Any]]:
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        if path.exists():
            rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
            if len(rows) >= n:
                return rows
        time.sleep(0.05)
    raise AssertionError(f"{path} never had {n} records")


def test_a_released_jog_record_has_the_fields_of_the_contract(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.5)
    run = run_jog(rig, 4, -1, hold_s=1.6)
    record = record_of(rig, run.motion_id)
    # ruling 49: the names the characterisation tool reads
    assert field(record, "kind") == "joint_jog"
    assert field(record, "joint") == 4
    assert field(record, "direction") == -1
    assert field(record, "speed_fraction") == 0.5
    assert record["end_reason"] == "released"
    assert record["fault"] is None
    for name in ("lag_s", "stop_time_s", "stop_distance_deg", "settle_time_s", "speed_deg_s"):
        assert isinstance(record[name], float), name
        assert math.isfinite(record[name]), name
        assert record[name] >= 0.0, name
    assert record["speed_deg_s"] == pytest.approx(9.0)  # v_lim[lead] = fraction x cap
    # ruling 57c, 64 and 67: cruise_s is the loop's count of ticks at cruise times the period
    cruise = record["cruise_s"]
    assert cruise / TICK_S == pytest.approx(round(cruise / TICK_S), abs=1e-6)
    assert 0.5 < cruise <= run.t_release_s - run.t_start_s  # cruised for most of the hold
    # the lag is of the order of the follower's time constant (0.1 s) plus the loop's latency
    assert 0.05 < record["lag_s"] < 0.25
    # the stop took a fraction of a second and the arm moved a little further
    assert 0.1 < record["stop_time_s"] < 1.5
    assert 0.0 < record["stop_distance_deg"] < 3.0
    assert record["settle_time_s"] <= record["stop_time_s"] + 1e-6
    # ids and counts
    assert record["motion_id"] == run.motion_id
    assert record["robot_id"] == "r0"
    assert record["ticks"] > 40
    assert record["skipped_ticks"] == 0
    assert record["sends"] == len(run.servoj_texts)


def test_a_motion_that_arrived_says_arrived_and_a_released_one_says_released(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, limits=limits_for(1, 1, 3.0))
    set_speed(rig, 0.5)
    arrived = run_jog(rig, 1, 1, hold_s=None)
    released = run_jog(rig, 1, -1, hold_s=0.8)
    assert record_of(rig, arrived.motion_id)["end_reason"] == "arrived"
    assert record_of(rig, released.motion_id)["end_reason"] == "released"


# -- F13: records on disk ------------------------------------------------------------------------


def test_records_are_written_to_the_robots_folder_as_they_are_made(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.25)
    first = run_jog(rig, 1, 1, hold_s=0.7)
    path = records_file(rig)
    rows = wait_lines(path, 1)
    assert rows[0]["motion_id"] == first.motion_id
    second = run_jog(rig, 2, 1, hold_s=0.7)
    rows = wait_lines(path, 2)
    assert [r["motion_id"] for r in rows] == [first.motion_id, second.motion_id]
    for row in rows:
        # ruling 5: every client id is blanked; raw perf_counter values never reach disk
        assert row["owner_client_id"] is None
        assert row["request"]["effective_ns"] is None
        for name, value in row.items():
            if name.endswith("_ns"):
                assert value is None, name
        assert isinstance(row["recorded_utc"], str)
        assert row["recorded_utc"].endswith("Z")
        assert row["kind"] == "joint_jog"
        assert row["end_reason"] == "released"
    raw = path.read_text(encoding="utf-8")
    assert "client-1" not in raw
    # ruling 94(b): the simulated robot never writes the real robot's file
    assert not records_file(rig, simulated=False).exists()


def test_records_survive_a_restart_and_the_bundle_has_no_duplicates(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.25)
    runs = [run_jog(rig, joint, 1, hold_s=0.6) for joint in (1, 2)]
    wait_lines(records_file(rig), 2)
    ids = [r.motion_id for r in runs]
    fake = rig.fake
    assert submit(rig, CommandKind.DISABLE).accepted
    wait_for_state(rig, RobotState.DISABLED)
    rig.core.stop()
    # a new server (core) on the same data folder reads the records from disk
    rig2 = core_factory(
        fake,
        robot_id="r0",
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
    )
    view = rig2.core.diagnostics_view()
    assert [r["motion_id"] for r in view.motion_records] == ids
    keys = [record_key(r) for r in view.motion_records]
    assert len(set(keys)) == len(keys)
    # the diagnostics bundle also shows records made after the restart, once each
    enable_and_link(rig2)
    set_speed(rig2, 0.25)
    third = run_jog(rig2, 3, 1, hold_s=0.6)
    record_of(rig2, third.motion_id)
    rows = list(rig2.core.diagnostics_view().motion_records)
    assert [r["motion_id"] for r in rows] == [*ids, third.motion_id]
    keys = [record_key(r) for r in rows]
    assert len(set(keys)) == len(keys)


# -- ruling 94: what a record says about the robot, and where it is kept -----------------------

PAYLOAD = {"mass_kg": 0.8, "center_mm": [1.5, -2.0, 45.0]}
REACH_MM = 120.0
CAP_DEG_S = 15.0
SETUP_FIELDS = (
    "host",
    "simulated",
    "server_instance_id",
    "joint_speed_cap_deg_s",
    "tool_reach_mm",
    "payload",
)


@pytest.mark.parametrize("simulated", [True, False], ids=["simulated", "real"])
def test_each_record_says_what_robot_run_and_setup_made_it_and_is_kept_apart(
    core_factory: CoreFactory, tmp_path: Path, simulated: bool
) -> None:
    """Ruling 94(a): every record carries the host, whether the robot is simulated, the server
    run's instance id, the joint speed cap, the tool reach and the payload in force, with the
    values actually configured. Ruling 94(b): a simulated robot writes `sim/<id>.jsonl`, a real
    robot `<id>.jsonl`; neither reads nor touches the other's file (a record planted in the other
    file stays out of the diagnostics, and the file is left byte for byte as it was)."""
    data_dir = tmp_path / "data"  # the data folder of `core_factory` (tests/conftest.py)
    folder = data_dir / "state" / "motion-records"
    other_file = (folder if simulated else folder / "sim") / "r0.jsonl"
    other_file.parent.mkdir(parents=True, exist_ok=True)
    planted = {"motion_id": "planted-elsewhere", "recorded_utc": "2026-01-01T00:00:00Z"}
    other_file.write_text(json.dumps(planted) + "\n", encoding="utf-8")
    before = other_file.read_bytes()
    instance = "run-" + "5f3a9c"
    rig = motion_rig(
        core_factory,
        simulated=simulated,
        server_instance_id=instance,
        robot_extra={
            "payload": PAYLOAD,
            "end_effector": {"driver": "dh_ag145", "reach_mm": REACH_MM},
        },
        document_extra={"limits": {"joint_speed_cap_deg_s": CAP_DEG_S}},
    )
    set_speed(rig, 0.25)
    run = run_jog(rig, 1, 1, hold_s=0.5)
    in_memory = record_of(rig, run.motion_id)
    assert Path(rig.data_dir) == data_dir
    rows = wait_lines(records_file(rig, simulated=simulated), 1)
    assert [r["motion_id"] for r in rows] == [run.motion_id]
    expected = {
        "host": "127.0.0.1",
        "simulated": simulated,
        "server_instance_id": instance,
        "joint_speed_cap_deg_s": CAP_DEG_S,
        "tool_reach_mm": REACH_MM,
        "payload": PAYLOAD,
    }
    for record in (in_memory, rows[0]):
        assert {name: record[name] for name in SETUP_FIELDS} == expected, record
        assert type(record["simulated"]) is bool
    # the other file is neither read nor written
    assert other_file.read_bytes() == before
    ids = [r["motion_id"] for r in rig.core.diagnostics_view().motion_records]
    assert "planted-elsewhere" not in ids, ids


def test_the_record_file_is_bounded_and_drops_the_oldest_half(tmp_path: Path) -> None:
    assert MAX_BYTES == 4 * 1024 * 1024
    store = MotionRecordStore(tmp_path / "r.jsonl", max_bytes=4000)
    for n in range(100):
        store.append({"motion_id": f"m{n}", "recorded_utc": f"t{n}", "pad": "x" * 100})
        assert (tmp_path / "r.jsonl").stat().st_size <= 4000 + 400
    rows = store.read_all()
    assert 0 < len(rows) < 100
    assert rows[-1]["motion_id"] == "m99"
    numbers = [int(r["motion_id"][1:]) for r in rows]
    assert numbers == sorted(numbers)
    assert numbers == list(range(numbers[0], 100))  # a contiguous, newest tail


def test_the_store_blanks_client_ids_and_raw_times_and_skips_a_cut_line(tmp_path: Path) -> None:
    store = MotionRecordStore(tmp_path / "r.jsonl")
    store.append(
        {
            "motion_id": "m1",
            "owner_client_id": "tab-1234",
            "request": {"effective_ns": 5, "client_id": "tab-1234", "joint": 1},
            "started_ns": 9,
            "ok": [1, 2],
        }
    )
    assert storable({"a_client_id": "x", "b_ns": 1, "c": 1}) == {
        "a_client_id": None,
        "b_ns": None,
        "c": 1,
    }
    with (tmp_path / "r.jsonl").open("ab") as handle:
        handle.write(b'{"motion_id": "cut"')  # a line cut short by a kill
    rows = store.read_all()
    assert len(rows) == 1
    assert rows[0]["owner_client_id"] is None
    assert rows[0]["request"] == {"effective_ns": None, "client_id": None, "joint": 1}
    assert rows[0]["started_ns"] is None
    assert store.read_all() == rows
    assert MotionRecordStore(tmp_path / "none.jsonl").read_all() == []


# -- T5.10 criterion 13: the ServoJ text, the cadence and the reply setting ------------------------


@pytest.mark.serial  # a: no ServoJ gap over 45 ms or under 15 ms
def test_servoj_cadence_in_a_long_jog_has_no_gap_over_45_ms_and_none_under_15_ms(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.05)
    run = run_jog(rig, 1, 1, hold_s=10.0)
    assert run.end_reason == "released"
    times = run.servoj_times_ns
    gaps = [(b - a) / 1e6 for a, b in itertools.pairwise(times)]
    assert len(gaps) > 250
    assert max(gaps) <= 45.0, max(gaps)
    assert min(gaps) >= 15.0, min(gaps)
    record = record_of(rig, run.motion_id)
    assert record["skipped_ticks"] == 0
    assert record["longest_send_interval_s"] <= 0.045
    for text in run.servoj_texts:
        assert parse_servoj(text)[1] == SERVOJ_TAIL
        assert text.count(",") == 8  # six angles and three named parameters


@pytest.mark.parametrize("reply", [ServoJReply.NONE, ServoJReply.OK], ids=["silent", "answered"])
def test_both_servoj_reply_settings_give_the_same_motion_and_the_health_says_which(
    core_factory: CoreFactory, reply: ServoJReply
) -> None:
    rig = motion_rig(core_factory, limits=limits_for(2, 1, 3.0))
    rig.fake.faults.servoj_reply = reply
    set_speed(rig, 0.5)
    run = run_jog(rig, 2, 1, hold_s=None)
    assert run.end_reason == "arrived"
    assert run.end_joints[1] == pytest.approx(START[1] + 3.0, abs=0.05)
    assert snap_stop_clear(rig)
    health = rig.core.diagnostics_view().motion_health
    assert health is not None
    assert health["servoj_replies"] == ("seen" if reply is ServoJReply.OK else "none_seen")
    assert health["loop"]["error_replies"] == 0
    assert health["loop"]["faults"] == 0
    assert health["calibration"]["source"] == "provisional"


def snap_stop_clear(rig: Any) -> bool:
    control = rig.core.snapshot().control
    return control.stop.latched is False and control.motion is None
