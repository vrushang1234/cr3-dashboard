"""T2.3 criterion 5: the phase lock (session.md 8): levels table, fail closed, never writes on read."""  # noqa: E501

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, CAPABILITY_PHASE, Capability
from backend.session.phase_lock import (
    PhaseLock,
    PhaseRecord,
    grant_for,
    load_phase_lock,
    passed_level,
    phase_lock_path,
    write_phase_lock,
)
from tests.coreutil import make_robot

C = Capability
LEVELS: dict[int | None, frozenset[Capability]] = {
    None: frozenset(),
    0: frozenset({C.MONITOR, C.RECORD}),
    1: frozenset({C.MONITOR, C.RECORD, C.POWER}),
    2: frozenset({C.MONITOR, C.RECORD, C.POWER, C.JOG, C.STEP}),
    3: ALL_CAPABILITIES,
    4: ALL_CAPABILITIES,
}

HISTORY = [
    {
        "action": "pass",
        "phase": 0,
        "utc": "2026-11-17T18:40:00Z",
        "server_version": "0.1.0",
        "note": "preflight-20261117T181500Z-robot.zip",
    },
    {
        "action": "pass",
        "phase": 1,
        "utc": "2026-11-19T17:05:00Z",
        "server_version": "0.1.0",
        "note": "",
    },
]


def write_raw(data_dir: Path, content: str | bytes) -> Path:
    path = phase_lock_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


def good_document(**robot: Any) -> dict[str, Any]:
    entry = {"robot_id": "cr3", "host": "192.168.5.11", "passed": 1, "history": HISTORY}
    entry.update(robot)
    return {"format_version": 1, "robots": [entry]}


def snapshot_of(directory: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()
    }


# -- grant_for ------------------------------------------------------------------------------------


@pytest.mark.parametrize("passed", [None, 0, 1, 2, 3, 4])
def test_grant_for_equals_the_table_of_8_2(passed: int | None) -> None:
    assert grant_for(passed, simulated=False) == LEVELS[passed]


@pytest.mark.parametrize("passed", [None, 0, 1, 2, 3, 4])
def test_grant_for_follows_the_rule_passed_at_least_phase_minus_one(passed: int | None) -> None:
    expected = {
        c for c, phase in CAPABILITY_PHASE.items() if passed is not None and passed >= phase - 1
    }
    assert set(grant_for(passed, simulated=False)) == expected


@pytest.mark.parametrize("passed", [None, 0, 4])
def test_a_simulated_robot_has_everything(passed: int | None) -> None:
    assert grant_for(passed, simulated=True) == ALL_CAPABILITIES


# -- load_phase_lock ------------------------------------------------------------------------------


def test_no_file_means_readable_and_none(tmp_path: Path) -> None:
    lock = load_phase_lock(tmp_path)
    assert lock.readable is True
    assert lock.problem is None
    assert lock.records == ()
    assert passed_level(lock, make_robot(tmp_path / "cfg")) is None
    assert not phase_lock_path(tmp_path).exists()
    assert not (tmp_path / "backups").exists()


def test_a_valid_file_is_read(tmp_path: Path) -> None:
    write_raw(tmp_path, json.dumps(good_document()))
    lock = load_phase_lock(tmp_path)
    assert lock.readable
    assert lock.problem is None
    assert len(lock.records) == 1
    record = lock.records[0]
    assert (record.robot_id, record.host, record.passed) == ("cr3", "192.168.5.11", 1)
    assert [dict(h) for h in record.history] == HISTORY


def test_a_null_passed_is_none(tmp_path: Path) -> None:
    write_raw(tmp_path, json.dumps(good_document(passed=None, history=[])))
    lock = load_phase_lock(tmp_path)
    assert lock.readable
    assert lock.records[0].passed is None
    assert passed_level(lock, make_robot(tmp_path / "cfg")) is None


def test_the_path_is_under_state(tmp_path: Path) -> None:
    assert phase_lock_path(tmp_path) == tmp_path / "state" / "phase-lock.json"


def test_passed_level_needs_both_id_and_host_to_match(tmp_path: Path) -> None:
    write_raw(tmp_path, json.dumps(good_document(passed=2)))
    lock = load_phase_lock(tmp_path)
    assert passed_level(lock, make_robot(tmp_path / "cfg", "cr3", "192.168.5.11")) == 2
    assert passed_level(lock, make_robot(tmp_path / "cfg", "cr3", "192.168.5.12")) is None
    assert passed_level(lock, make_robot(tmp_path / "cfg", "other", "192.168.5.11")) is None
    assert passed_level(lock, make_robot(tmp_path / "cfg", "other", "192.168.5.12")) is None


def test_two_records_for_two_robots(tmp_path: Path) -> None:
    document = good_document()
    document["robots"].append(
        {"robot_id": "arm2", "host": "192.168.5.12", "passed": 3, "history": []}
    )
    write_raw(tmp_path, json.dumps(document))
    lock = load_phase_lock(tmp_path)
    assert passed_level(lock, make_robot(tmp_path / "cfg", "cr3", "192.168.5.11")) == 1
    assert passed_level(lock, make_robot(tmp_path / "cfg", "arm2", "192.168.5.12")) == 3


BAD_FILES: list[tuple[str, str | bytes]] = [
    ("not json", "{broken"),
    ("empty", ""),
    ("binary", b"\xff\xfe\x00\x01"),
    ("a list", "[1, 2]"),
    ("no version", json.dumps({"robots": []})),
    ("version string", json.dumps({"format_version": "1", "robots": []})),
    ("newer version", json.dumps({"format_version": 2, "robots": []})),
    ("robots not a list", json.dumps({"format_version": 1, "robots": {}})),
    ("no robots", json.dumps({"format_version": 1})),
    ("passed too high", json.dumps(good_document(passed=5))),
    ("passed negative", json.dumps(good_document(passed=-1))),
    ("passed a string", json.dumps(good_document(passed="1"))),
    ("passed a float", json.dumps(good_document(passed=1.5))),
    (
        "missing host",
        json.dumps(
            {"format_version": 1, "robots": [{"robot_id": "cr3", "passed": 1, "history": []}]}
        ),
    ),
    (
        "missing id",
        json.dumps({"format_version": 1, "robots": [{"host": "h", "passed": 1, "history": []}]}),
    ),
    ("entry not an object", json.dumps({"format_version": 1, "robots": ["cr3"]})),
]


@pytest.mark.parametrize(("label", "content"), BAD_FILES, ids=[label for label, _ in BAD_FILES])
def test_an_unreadable_invalid_or_newer_file_fails_closed_and_is_never_touched(
    tmp_path: Path, label: str, content: str | bytes
) -> None:
    robots = [
        make_robot(tmp_path / "cfg", "cr3", "192.168.5.11"),
        make_robot(tmp_path / "cfg", "arm2", "192.168.5.12"),
    ]
    path = write_raw(tmp_path, content)
    before = snapshot_of(tmp_path)
    lock = load_phase_lock(tmp_path)
    assert lock.readable is False, label
    assert isinstance(lock.problem, str)
    assert lock.problem
    assert lock.records == ()
    for robot in robots:
        assert passed_level(lock, robot) is None
    assert snapshot_of(tmp_path) == before  # not modified, renamed, backed up or copied
    assert path.exists()


def test_load_phase_lock_never_raises_for_a_directory_in_the_way(tmp_path: Path) -> None:
    phase_lock_path(tmp_path).mkdir(parents=True)
    lock = load_phase_lock(tmp_path)
    assert lock.readable is False
    assert lock.records == ()


def test_phase_lock_record_types() -> None:
    lock = PhaseLock(readable=True, problem=None, records=())
    assert lock.records == ()
    record = PhaseRecord(robot_id="a", host="h", passed=None, history=())
    assert record.passed is None


# -- write_phase_lock -----------------------------------------------------------------------------


def test_write_phase_lock_round_trips_and_keeps_a_backup(tmp_path: Path) -> None:
    first = PhaseRecord("cr3", "192.168.5.11", 0, tuple(HISTORY[:1]))
    write_phase_lock(tmp_path, [first])
    document = json.loads(phase_lock_path(tmp_path).read_text(encoding="utf-8"))
    assert document["format_version"] == 1
    assert document["robots"] == [
        {"robot_id": "cr3", "host": "192.168.5.11", "passed": 0, "history": HISTORY[:1]}
    ]
    second = PhaseRecord("cr3", "192.168.5.11", 1, tuple(HISTORY))
    write_phase_lock(tmp_path, [second])
    lock = load_phase_lock(tmp_path)
    assert lock.readable
    assert lock.records[0].passed == 1
    assert [dict(h) for h in lock.records[0].history] == HISTORY
    backups = list((tmp_path / "backups" / "phase-lock").iterdir())
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8"))["robots"][0]["passed"] == 0


def test_write_phase_lock_leaves_no_temporary_files(tmp_path: Path) -> None:
    write_phase_lock(tmp_path, [PhaseRecord("cr3", "h", 2, ())])
    assert sorted(p.name for p in phase_lock_path(tmp_path).parent.iterdir()) == ["phase-lock.json"]
