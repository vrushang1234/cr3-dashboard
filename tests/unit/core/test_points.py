# ruff: noqa: RUF001, RUF002
"""T6.18 A1, T6.2: the points store (M6 section 4, core.md 9, session.md 8.1).

Test names carry the acceptance criterion ("c1" to "c6").
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import unicodedata
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from backend.core.errors import StorageError
from backend.core.events import Event, EventBus
from backend.core.points import (
    MAX_POINTS_PER_ROBOT,
    POINT_NAME_MAX,
    PointCapture,
    PointError,
    PointsFileUnavailable,
    PointStore,
    StoredPoint,
    capture_from,
    check_name,
    frames_match,
    points_path,
)

FRAME_TOL = 0.001  # motion.md 2
ROBOT = "cr3"
HOST = "192.168.5.11"
UTC_STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

JOINTS = (106.0751, 2.8792, 68.3261, 16.6514, -96.5459, 78.7070)
POSE = (209.4410, -304.9003, 382.4431, -172.8071, 0.7216, 117.3231)
ZEROS = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


def capture(
    joints: tuple[float, ...] = JOINTS,
    user_frame: tuple[float, ...] = ZEROS,
    tool_frame: tuple[float, ...] = ZEROS,
    user_index: int = 0,
    tool_index: int = 0,
) -> PointCapture:
    return PointCapture(
        joints_deg=joints,  # type: ignore[arg-type]
        pose=POSE,
        user_index=user_index,
        tool_index=tool_index,
        user_frame=user_frame,  # type: ignore[arg-type]
        tool_frame=tool_frame,  # type: ignore[arg-type]
    )


def entry_for(
    name: str, *, robot: str = ROBOT, host: str = HOST, point_id: str | None = None
) -> dict[str, Any]:
    return {
        "point_id": point_id or str(uuid.uuid4()),
        "robot_id": robot,
        "host": host,
        "name": name,
        "revision": 1,
        "joints_deg": list(JOINTS),
        "pose": list(POSE),
        "user_index": 0,
        "tool_index": 0,
        "user_frame": list(ZEROS),
        "tool_frame": list(ZEROS),
        "created_utc": "2026-11-20T17:05:00Z",
        "updated_utc": "2026-11-20T17:05:00Z",
    }


def write_document(path: Path, entries: list[Any], version: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"format_version": version, "points": entries}, indent=2) + "\n",
        encoding="utf-8",
    )


def read_document(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def events_of(bus: EventBus, kind: str | None = None) -> list[Event]:
    found, _ = bus.since(0, limit=100000)
    return [e for e in found if kind is None or e.kind == kind]


@pytest.fixture
def bus() -> EventBus:
    return EventBus()


@pytest.fixture
def store(tmp_path: Path, bus: EventBus) -> PointStore:
    return PointStore(points_path(tmp_path, simulated=False), events=bus)


def backups_of(data_dir: Path) -> list[Path]:
    return sorted((data_dir / "backups").rglob("*.bak"))


def fail_replace_of(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Make ``os.replace`` fail for the final file only (as the storage tests make it fail)."""
    real = os.replace

    def broken(src: Any, dst: Any) -> None:
        if Path(dst) == target:
            raise OSError("disk on fire")
        real(src, dst)

    monkeypatch.setattr(os, "replace", broken)


# -- c1: create, rename, re-teach, delete ---------------------------------------------------------


def test_c1_create_stores_a_revision_one_point_and_a_valid_file(
    tmp_path: Path, store: PointStore
) -> None:
    point = store.create(ROBOT, HOST, "above the tray", capture())
    assert isinstance(point, StoredPoint)
    assert (point.robot_id, point.host, point.name, point.revision) == (
        ROBOT,
        HOST,
        "above the tray",
        1,
    )
    assert uuid.UUID(point.point_id).version == 4
    assert point.joints_deg == JOINTS
    assert point.pose == POSE
    assert (point.user_index, point.tool_index) == (0, 0)
    assert point.user_frame == ZEROS
    assert point.tool_frame == ZEROS
    assert UTC_STAMP.match(point.created_utc)
    assert UTC_STAMP.match(point.updated_utc)
    assert point.created_utc == point.updated_utc
    document = read_document(tmp_path / "points.json")
    assert document["format_version"] == 1
    assert len(document["points"]) == 1
    stored = document["points"][0]
    assert stored["point_id"] == point.point_id
    assert stored["name"] == "above the tray"
    assert stored["revision"] == 1
    assert stored["joints_deg"] == list(JOINTS)
    assert set(stored) == set(entry_for("x"))


def test_c1_numbers_are_stored_unrounded(tmp_path: Path, store: PointStore) -> None:
    joints = (106.07512345678901, 2.879212345678, -1e-07, 16.6514, -96.5459, 359.99999999)
    point = store.create(ROBOT, HOST, "precise", capture(joints=joints))
    assert point.joints_deg == joints
    assert read_document(tmp_path / "points.json")["points"][0]["joints_deg"] == list(joints)
    assert store.get(ROBOT, HOST, point.point_id).joints_deg == joints


def test_c1_the_second_write_leaves_a_backup_and_a_valid_file(
    tmp_path: Path, store: PointStore
) -> None:
    store.create(ROBOT, HOST, "a", capture())
    assert backups_of(tmp_path) == []  # nothing to back up before the first write
    store.create(ROBOT, HOST, "b", capture())
    backups = backups_of(tmp_path)
    assert len(backups) == 1
    old = json.loads(backups[0].read_text(encoding="utf-8"))
    assert old["format_version"] == 1
    assert [p["name"] for p in old["points"]] == ["a"]
    assert [p["name"] for p in read_document(tmp_path / "points.json")["points"]] == ["a", "b"]


def test_c1_rename_raises_the_revision_and_keeps_the_rest(
    tmp_path: Path, store: PointStore
) -> None:
    created = store.create(ROBOT, HOST, "old", capture())
    renamed = store.update(ROBOT, HOST, created.point_id, name="new")
    assert renamed.point_id == created.point_id
    assert renamed.name == "new"
    assert renamed.revision == 2
    assert renamed.created_utc == created.created_utc
    assert renamed.updated_utc >= created.updated_utc
    assert renamed.joints_deg == created.joints_deg
    assert store.get(ROBOT, HOST, created.point_id) == renamed
    assert read_document(tmp_path / "points.json")["points"][0]["revision"] == 2


def test_c1_reteach_replaces_the_position_and_raises_the_revision(
    store: PointStore,
) -> None:
    created = store.create(ROBOT, HOST, "p", capture())
    taught = capture(
        joints=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0),
        user_frame=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0),
        tool_frame=(0.0, 0.0, 60.0, 0.0, 0.0, 0.0),
        user_index=1,
        tool_index=2,
    )
    updated = store.update(ROBOT, HOST, created.point_id, capture=taught)
    assert updated.name == "p"
    assert updated.revision == 2
    assert updated.joints_deg == (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    assert (updated.user_index, updated.tool_index) == (1, 2)
    assert updated.tool_frame == (0.0, 0.0, 60.0, 0.0, 0.0, 0.0)
    assert updated.created_utc == created.created_utc


def test_c1_rename_and_reteach_together_raise_the_revision_once(store: PointStore) -> None:
    created = store.create(ROBOT, HOST, "p", capture())
    updated = store.update(
        ROBOT, HOST, created.point_id, name="q", capture=capture(joints=(9.0,) * 6)
    )
    assert updated.revision == 2
    assert (updated.name, updated.joints_deg) == ("q", (9.0,) * 6)


def test_c1_every_change_raises_the_revision_by_one(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "p", capture())
    for expected, name in enumerate(["q", "r", "s"], start=2):
        point = store.update(ROBOT, HOST, point.point_id, name=name)
        assert point.revision == expected
    point = store.update(ROBOT, HOST, point.point_id, capture=capture())
    assert point.revision == 5


def test_c1_delete_removes_the_point_from_memory_and_the_file(
    tmp_path: Path, store: PointStore
) -> None:
    a = store.create(ROBOT, HOST, "a", capture())
    b = store.create(ROBOT, HOST, "b", capture())
    assert store.delete(ROBOT, HOST, a.point_id) is None
    assert [p.point_id for p in store.list(ROBOT, HOST)] == [b.point_id]
    assert [p["point_id"] for p in read_document(tmp_path / "points.json")["points"]] == [
        b.point_id
    ]
    with pytest.raises(PointError) as info:
        store.get(ROBOT, HOST, a.point_id)
    assert info.value.code == "not_found"


def test_c1_list_is_in_order_of_creation_and_rename_keeps_the_place(store: PointStore) -> None:
    a = store.create(ROBOT, HOST, "a", capture())
    b = store.create(ROBOT, HOST, "b", capture())
    c = store.create(ROBOT, HOST, "c", capture())
    store.update(ROBOT, HOST, a.point_id, name="z")
    assert [p.point_id for p in store.list(ROBOT, HOST)] == [a.point_id, b.point_id, c.point_id]
    store.delete(ROBOT, HOST, b.point_id)
    assert [p.point_id for p in store.list(ROBOT, HOST)] == [a.point_id, c.point_id]


def test_c1_a_new_store_on_the_same_file_sees_the_points(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    first = PointStore(path, events=bus)
    made = first.create(ROBOT, HOST, "kept", capture())
    second = PointStore(path, events=bus)
    assert second.list(ROBOT, HOST) == (made,)


@pytest.mark.parametrize("operation", ["get", "update", "delete"])
def test_c1_an_unknown_point_is_not_found(store: PointStore, operation: str) -> None:
    store.create(ROBOT, HOST, "a", capture())
    calls = {
        "get": lambda: store.get(ROBOT, HOST, "no-such-id"),
        "update": lambda: store.update(ROBOT, HOST, "no-such-id", name="x"),
        "delete": lambda: store.delete(ROBOT, HOST, "no-such-id"),
    }
    with pytest.raises(PointError) as info:
        calls[operation]()
    assert info.value.code == "not_found"


def test_c1_each_write_publishes_its_own_point_event(bus: EventBus, store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "a", capture())
    store.update(ROBOT, HOST, point.point_id, name="b")
    store.delete(ROBOT, HOST, point.point_id)
    seen = events_of(bus, "point")
    assert [e.data["what"] for e in seen] == ["saved", "updated", "deleted"]
    assert [e.data["point_id"] for e in seen] == [point.point_id] * 3
    assert [e.data["name"] for e in seen] == ["a", "b", "b"]
    assert [e.data["revision"] for e in seen] == [1, 2, 2]


def test_c1_reads_publish_nothing(bus: EventBus, store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "a", capture())
    before = bus.last_seq
    store.list(ROBOT, HOST)
    store.get(ROBOT, HOST, point.point_id)
    assert bus.last_seq == before


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
def test_c1_a_failed_write_changes_nothing_and_publishes_nothing(
    tmp_path: Path,
    bus: EventBus,
    store: PointStore,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    keep = store.create(ROBOT, HOST, "keep", capture())
    other = store.create(ROBOT, HOST, "other", capture())
    path = tmp_path / "points.json"
    file_before = path.read_bytes()
    listed_before = store.list(ROBOT, HOST)
    seq_before = bus.last_seq
    fail_replace_of(monkeypatch, path)
    calls = {
        "create": lambda: store.create(ROBOT, HOST, "new", capture()),
        "update": lambda: store.update(
            ROBOT, HOST, keep.point_id, name="renamed", capture=capture(JOINTS)
        ),
        "delete": lambda: store.delete(ROBOT, HOST, keep.point_id),
    }
    with pytest.raises(StorageError):
        calls[operation]()
    monkeypatch.undo()
    assert path.read_bytes() == file_before
    assert store.list(ROBOT, HOST) == listed_before
    assert store.get(ROBOT, HOST, other.point_id) == other
    assert bus.last_seq == seq_before
    assert [p.name for p in PointStore(path, events=EventBus()).list(ROBOT, HOST)] == [
        "keep",
        "other",
    ]
    # the store still works once the disk does
    store.create(ROBOT, HOST, "new", capture())
    assert [p.name for p in store.list(ROBOT, HOST)] == ["keep", "other", "new"]


def test_c1_a_failed_first_write_leaves_no_file_and_no_point(
    tmp_path: Path, bus: EventBus, store: PointStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "points.json"
    fail_replace_of(monkeypatch, path)
    with pytest.raises(StorageError):
        store.create(ROBOT, HOST, "first", capture())
    monkeypatch.undo()
    assert not path.exists()
    assert store.list(ROBOT, HOST) == ()
    assert events_of(bus, "point") == []
    # the name is not held by the failed attempt
    assert store.create(ROBOT, HOST, "first", capture()).revision == 1


def test_c1_a_failed_write_does_not_use_up_a_name_or_a_rename(
    tmp_path: Path, store: PointStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    point = store.create(ROBOT, HOST, "a", capture())
    fail_replace_of(monkeypatch, tmp_path / "points.json")
    with pytest.raises(StorageError):
        store.update(ROBOT, HOST, point.point_id, name="b")
    monkeypatch.undo()
    assert store.get(ROBOT, HOST, point.point_id).name == "a"
    assert store.get(ROBOT, HOST, point.point_id).revision == 1
    other = store.create(ROBOT, HOST, "b", capture())  # "b" is free
    assert other.name == "b"


# -- c2: the name rules ---------------------------------------------------------------------------


def test_c2_the_constants() -> None:
    assert MAX_POINTS_PER_ROBOT == 500
    assert POINT_NAME_MAX == 40


def test_c2_forty_characters_pass_and_forty_one_do_not(store: PointStore) -> None:
    assert store.create(ROBOT, HOST, "a" * 40, capture()).name == "a" * 40
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, "b" * 41, capture())
    assert (info.value.code, info.value.problem) == ("name_invalid", "too_long")
    assert check_name("é" * 40) == "é" * 40
    with pytest.raises(PointError):
        check_name("é" * 41)


def test_c2_the_name_is_stripped_before_it_is_measured_and_stored(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "   " + "a" * 40 + "   ", capture())
    assert point.name == "a" * 40
    assert check_name("  tray  ") == "tray"
    with pytest.raises(PointError) as info:
        check_name("  " + "a" * 41 + "  ")
    assert info.value.problem == "too_long"


@pytest.mark.parametrize("name", ["", " ", "   ", "\t "])
def test_c2_an_empty_name_is_refused(name: str, store: PointStore) -> None:
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, name, capture())
    assert (info.value.code, info.value.problem) == ("name_invalid", "empty")
    assert store.list(ROBOT, HOST) == ()


@pytest.mark.parametrize(
    "name", ["a\nb", "a\tb", "a\x00b", "a\x1fb", "a\x7fb", "a\rb", "a\x85b", "\x01start"]
)
def test_c2_a_control_character_is_refused(name: str, store: PointStore) -> None:
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, name, capture())
    assert (info.value.code, info.value.problem) == ("name_invalid", "control_character")


def test_c2_a_control_character_in_a_rename_is_refused_and_changes_nothing(
    store: PointStore,
) -> None:
    point = store.create(ROBOT, HOST, "ok", capture())
    with pytest.raises(PointError) as info:
        store.update(ROBOT, HOST, point.point_id, name="no\nway")
    assert info.value.problem == "control_character"
    assert store.get(ROBOT, HOST, point.point_id) == point


@pytest.mark.parametrize("name", ["tray", "Tray", "TRAY", "  tray  ", "tRaY"])
def test_c2_a_name_clash_ignores_case_and_surrounding_spaces(name: str, store: PointStore) -> None:
    store.create(ROBOT, HOST, "tray", capture())
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, name, capture())
    assert info.value.code == "name_taken"
    assert info.value.problem == "taken"
    assert len(store.list(ROBOT, HOST)) == 1


def test_c2_renaming_onto_another_pointss_name_is_refused(store: PointStore) -> None:
    store.create(ROBOT, HOST, "Tray", capture())
    other = store.create(ROBOT, HOST, "other", capture())
    with pytest.raises(PointError) as info:
        store.update(ROBOT, HOST, other.point_id, name="tRAY")
    assert info.value.code == "name_taken"
    assert store.get(ROBOT, HOST, other.point_id) == other


def test_c2_a_rename_to_its_own_name_is_allowed(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "Tray", capture())
    same = store.update(ROBOT, HOST, point.point_id, name="Tray")
    assert same.name == "Tray"
    assert same.revision == 2
    recased = store.update(ROBOT, HOST, point.point_id, name="TRAY")
    assert recased.name == "TRAY"
    assert recased.revision == 3


def test_c2_re_teaching_never_trips_the_name_rule(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "Tray", capture())
    assert store.update(ROBOT, HOST, point.point_id, capture=capture()).revision == 2


def test_c2_the_same_name_may_exist_on_another_robot_or_host(store: PointStore) -> None:
    store.create(ROBOT, HOST, "tray", capture())
    store.create("cr3b", HOST, "tray", capture())
    store.create(ROBOT, "192.168.5.12", "TRAY", capture())
    assert len(store.list(ROBOT, HOST)) == 1


def test_c2_a_free_name_may_be_reused_after_a_delete(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "tray", capture())
    store.delete(ROBOT, HOST, point.point_id)
    assert store.create(ROBOT, HOST, "tray", capture()).revision == 1


def _fill(path: Path, count: int, *, robot: str = ROBOT, host: str = HOST) -> None:
    write_document(path, [entry_for(f"p{i}", robot=robot, host=host) for i in range(count)])


def test_c2_the_500th_point_is_accepted_and_the_501st_is_refused(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    _fill(path, 499)
    store = PointStore(path, events=bus)
    last = store.create(ROBOT, HOST, "the 500th", capture())
    assert len(store.list(ROBOT, HOST)) == 500
    seq = bus.last_seq
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, "the 501st", capture())
    assert info.value.code == "too_many"
    assert len(store.list(ROBOT, HOST)) == 500
    assert len(read_document(path)["points"]) == 500
    assert bus.last_seq == seq
    # at the limit a point can still be renamed, re-taught and deleted, and then there is room
    assert store.update(ROBOT, HOST, last.point_id, name="renamed").revision == 2
    store.delete(ROBOT, HOST, last.point_id)
    assert store.create(ROBOT, HOST, "again", capture()).revision == 1


def test_c2_the_limit_is_per_robot_and_host(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(
        path,
        [entry_for(f"p{i}") for i in range(500)]
        + [entry_for(f"q{i}", robot="cr3b") for i in range(10)]
        + [entry_for(f"r{i}", host="192.168.5.12") for i in range(10)],
    )
    store = PointStore(path, events=bus)
    assert store.create("cr3b", HOST, "q-new", capture()).revision == 1
    assert store.create(ROBOT, "192.168.5.12", "r-new", capture()).revision == 1
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, "over", capture())
    assert info.value.code == "too_many"


def test_c2_name_taken_is_checked_whatever_the_count(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    _fill(path, 3)
    store = PointStore(path, events=bus)
    with pytest.raises(PointError) as info:
        store.create(ROBOT, HOST, "P1", capture())
    assert info.value.code == "name_taken"


# -- capture_from ---------------------------------------------------------------------------------


def _data() -> dict[str, Any]:
    return {
        "joints_deg": list(JOINTS),
        "pose": list(POSE),
        "user_index": 1,
        "tool_index": 2,
        "user_frame": [1, 2, 3, 4, 5, 6],
        "tool_frame": list(ZEROS),
    }


def test_c1_capture_from_builds_a_record() -> None:
    got = capture_from(_data())
    assert got == PointCapture(
        joints_deg=JOINTS,
        pose=POSE,
        user_index=1,
        tool_index=2,
        user_frame=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0),
        tool_frame=ZEROS,
    )
    as_tuples = dict(_data(), joints_deg=tuple(JOINTS))
    assert capture_from(as_tuples).joints_deg == JOINTS


@pytest.mark.parametrize("key", list(_data()))
def test_c1_capture_from_refuses_a_missing_key(key: str) -> None:
    data = _data()
    del data[key]
    with pytest.raises(ValueError, match=r".*"):
        capture_from(data)


@pytest.mark.parametrize("key", ["joints_deg", "pose", "user_frame", "tool_frame"])
@pytest.mark.parametrize(
    "bad",
    [[1.0] * 5, [1.0] * 7, [], "123456", None, [True] + [1.0] * 5, [math.nan] + [1.0] * 5,
     [math.inf] + [1.0] * 5, ["1"] + [1.0] * 5, 5],
)  # fmt: skip
def test_c1_capture_from_refuses_a_malformed_six(key: str, bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        capture_from(dict(_data(), **{key: bad}))


@pytest.mark.parametrize("key", ["user_index", "tool_index"])
@pytest.mark.parametrize("bad", [True, "1", 1.5, None, -1])
def test_c1_capture_from_refuses_a_malformed_index(key: str, bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        capture_from(dict(_data(), **{key: bad}))


# -- c3: a corrupt file, a newer version ----------------------------------------------------------


def _two_writes(tmp_path: Path) -> tuple[Path, list[str]]:
    path = points_path(tmp_path, simulated=False)
    first = PointStore(path, events=EventBus())
    first.create(ROBOT, HOST, "one", capture())
    first.create(ROBOT, HOST, "two", capture())
    return path, ["one", "two"]


def test_c3_a_corrupt_file_with_a_valid_backup_loads_the_backup(tmp_path: Path) -> None:
    path, _ = _two_writes(tmp_path)  # the backup holds "one"
    path.write_text('{"format_version": 1, "points": [', encoding="utf-8")
    bus = EventBus()
    store = PointStore(path, events=bus)
    assert [p.name for p in store.list(ROBOT, HOST)] == ["one"]
    set_aside = [p for p in path.parent.iterdir() if p.name.startswith("points.json.corrupt-")]
    assert len(set_aside) == 1
    assert set_aside[0].read_text(encoding="utf-8").startswith('{"format_version": 1, "points": [')
    notices = events_of(bus, "notice")
    assert len(notices) == 1
    assert notices[0].level == "warning"
    assert "points.json" in notices[0].message
    # the store is usable and its next write is valid
    store.create(ROBOT, HOST, "three", capture())
    assert [p["name"] for p in read_document(path)["points"]] == ["one", "three"]


def test_c3_a_corrupt_file_without_a_backup_gives_an_empty_store_and_a_warning(
    tmp_path: Path,
) -> None:
    path = points_path(tmp_path, simulated=False)
    path.write_bytes(b"\x00\xff not json")
    bus = EventBus()
    store = PointStore(path, events=bus)
    assert store.list(ROBOT, HOST) == ()
    assert not path.exists()
    assert len([p for p in tmp_path.iterdir() if ".corrupt-" in p.name]) == 1
    notices = events_of(bus, "notice")
    assert len(notices) == 1
    assert notices[0].level == "warning"
    store.create(ROBOT, HOST, "fresh", capture())
    assert [p.name for p in PointStore(path, events=EventBus()).list(ROBOT, HOST)] == ["fresh"]


@pytest.mark.parametrize(
    "content", ["", "[]", '{"points": []}', '{"format_version": "1", "points": []}', "null"]
)
def test_c3_a_file_that_is_not_a_versioned_document_is_corrupt(
    tmp_path: Path, content: str
) -> None:
    path = points_path(tmp_path, simulated=False)
    path.write_text(content, encoding="utf-8")
    bus = EventBus()
    store = PointStore(path, events=bus)
    assert store.list(ROBOT, HOST) == ()
    assert [e.level for e in events_of(bus, "notice")] == ["warning"]


def test_c3_the_newest_valid_backup_is_used_when_the_newest_backup_is_corrupt(
    tmp_path: Path,
) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=EventBus())
    store.create(ROBOT, HOST, "one", capture())
    store.create(ROBOT, HOST, "two", capture())  # backup 1: ["one"]
    store.create(ROBOT, HOST, "three", capture())  # backup 2: ["one", "two"]
    newest = sorted((tmp_path / "backups").rglob("*.bak"))[-1]
    newest.write_text("not json", encoding="utf-8")
    path.write_text("garbage", encoding="utf-8")
    loaded = PointStore(path, events=EventBus())
    assert [p.name for p in loaded.list(ROBOT, HOST)] == ["one"]


def test_c3_a_newer_format_version_is_refused_and_never_touched(tmp_path: Path) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(path, [entry_for("future", point_id="x")], version=2)
    before = path.read_bytes()
    with pytest.raises(StorageError):
        PointStore(path, events=EventBus())
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["points.json"]  # not set aside, no backup


def test_c3_a_file_that_turns_newer_while_running_is_not_overwritten(tmp_path: Path) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=EventBus())
    store.create(ROBOT, HOST, "mine", capture())
    write_document(path, [entry_for("future")], version=2)
    before = path.read_bytes()
    with pytest.raises(StorageError):
        store.create(ROBOT, HOST, "another", capture())
    assert path.read_bytes() == before
    assert [p.name for p in store.list(ROBOT, HOST)] == ["mine"]


def test_c3_a_missing_file_is_an_empty_store_and_is_not_created_by_reading(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=bus)
    assert store.list(ROBOT, HOST) == ()
    assert events_of(bus) == []


# -- c4: concurrent writers -----------------------------------------------------------------------


def _run_threads(count: int, target: Any) -> list[BaseException]:
    errors: list[BaseException] = []
    barrier = threading.Barrier(count)

    def run(n: int) -> None:
        try:
            barrier.wait(timeout=10)
            target(n)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(n,)) for n in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()
    return errors


def test_c4_threads_creating_different_points_lose_none(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=bus)
    threads, each = 8, 6

    def work(n: int) -> None:
        for i in range(each):
            store.create(ROBOT, HOST, f"t{n}-{i}", capture())

    assert _run_threads(threads, work) == []
    names = [p.name for p in store.list(ROBOT, HOST)]
    assert len(names) == threads * each
    assert len(set(names)) == threads * each
    ids = [p.point_id for p in store.list(ROBOT, HOST)]
    assert len(set(ids)) == threads * each
    on_disk = read_document(path)["points"]
    assert sorted(p["name"] for p in on_disk) == sorted(names)
    assert len(events_of(bus, "point")) == threads * each
    assert [p.name for p in PointStore(path, events=EventBus()).list(ROBOT, HOST)] == names


def test_c4_threads_creating_one_name_make_exactly_one_point(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=bus)
    outcomes: list[str] = []
    lock = threading.Lock()

    def work(n: int) -> None:
        name = "Same" if n % 2 == 0 else "SAME"
        try:
            store.create(ROBOT, HOST, name, capture())
            result = "ok"
        except PointError as exc:
            result = exc.code
        with lock:
            outcomes.append(result)

    assert _run_threads(8, work) == []
    assert outcomes.count("ok") == 1
    assert outcomes.count("name_taken") == 7
    assert len(store.list(ROBOT, HOST)) == 1
    assert len(read_document(path)["points"]) == 1
    assert len(events_of(bus, "point")) == 1


def test_c4_threads_racing_for_the_last_place_make_exactly_one_point(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    _fill(path, 499)
    store = PointStore(path, events=bus)
    outcomes: list[str] = []
    lock = threading.Lock()

    def work(n: int) -> None:
        try:
            store.create(ROBOT, HOST, f"racer{n}", capture())
            result = "ok"
        except PointError as exc:
            result = exc.code
        with lock:
            outcomes.append(result)

    assert _run_threads(6, work) == []
    assert outcomes.count("ok") == 1
    assert outcomes.count("too_many") == 5
    assert len(store.list(ROBOT, HOST)) == 500


def test_c4_mixed_writers_keep_the_file_and_memory_in_step(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    store = PointStore(path, events=bus)
    seeds = [store.create(ROBOT, HOST, f"seed{i}", capture()) for i in range(6)]

    def work(n: int) -> None:
        if n < 3:
            store.update(ROBOT, HOST, seeds[n].point_id, name=f"renamed{n}")
        elif n < 6:
            store.delete(ROBOT, HOST, seeds[n].point_id)
        else:
            store.create(ROBOT, HOST, f"new{n}", capture())

    assert _run_threads(9, work) == []
    in_memory = store.list(ROBOT, HOST)
    on_disk = read_document(path)["points"]
    assert [p.point_id for p in in_memory] == [p["point_id"] for p in on_disk]
    assert len(in_memory) == 6
    assert sorted(p.name for p in in_memory)[:3] == ["new6", "new7", "new8"]
    assert len({p.name.casefold() for p in in_memory}) == 6


# -- c5: frames_match -----------------------------------------------------------------------------

_USER = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
_TOOL = (0.0, 0.0, 60.0, 0.0, 0.0, 90.0)


@pytest.fixture
def framed(store: PointStore) -> StoredPoint:
    return store.create(
        ROBOT,
        HOST,
        "framed",
        capture(user_frame=_USER, tool_frame=_TOOL, user_index=1, tool_index=2),
    )


def _match(
    point: StoredPoint,
    *,
    user: tuple[float, ...] = _USER,
    tool: tuple[float, ...] = _TOOL,
    user_index: int = 1,
    tool_index: int = 2,
) -> bool:
    return frames_match(
        point, user_index=user_index, tool_index=tool_index, user_frame=user, tool_frame=tool
    )


def test_c5_identical_frames_match(framed: StoredPoint) -> None:
    assert _match(framed) is True
    assert _match(framed, user=list(_USER), tool=list(_TOOL)) is True  # type: ignore[arg-type]


@pytest.mark.parametrize("component", range(6))
@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("frame", ["user", "tool"])
def test_c5_040_times_the_tolerance_matches_and_twice_it_does_not(
    framed: StoredPoint, component: int, sign: int, frame: str
) -> None:
    base = _USER if frame == "user" else _TOOL

    def moved(by: float) -> tuple[float, ...]:
        values = list(base)
        values[component] += sign * by
        return tuple(values)

    for delta, expected in ((0.4 * FRAME_TOL, True), (2 * FRAME_TOL, False)):
        kwargs = {frame: moved(delta)}
        assert _match(framed, **kwargs) is expected, (frame, component, sign, delta)  # type: ignore[arg-type]


def test_c5_a_different_index_never_matches(framed: StoredPoint) -> None:
    assert _match(framed, user_index=0) is False
    assert _match(framed, tool_index=0) is False
    assert _match(framed, user_index=2, tool_index=1) is False


def test_c5_one_bad_component_among_good_ones_fails(framed: StoredPoint) -> None:
    user = (_USER[0] + 0.0004, _USER[1] - 0.0004, _USER[2], _USER[3], _USER[4], _USER[5] + 0.002)
    assert _match(framed, user=user) is False


# -- c6: other robots, hosts, unparseable entries; the two files ----------------------------------


def _foreign_entries() -> list[Any]:
    other_robot = entry_for("their point", robot="cr5")
    other_host = entry_for("old address", host="192.168.5.99")
    extra = dict(
        entry_for("newer fields", robot="cr7"), colour="red", nested={"a": [1, 2, {"b": None}]}
    )
    exotic = dict(
        entry_for("exotic numbers", robot="cr8"), joints_deg=[1e-07, 1e22, -0.0, 5e-324, 1, 2]
    )
    same_id = entry_for("same id elsewhere", robot="cr9", point_id="shared-id")
    return [
        other_robot,
        {"junk": True},
        {"robot_id": ROBOT, "host": HOST, "name": "half an entry"},  # ours, but unparseable
        other_host,
        extra,
        exotic,
        same_id,
    ]


def _write_all_kinds_of_writes(store: PointStore) -> None:
    mine = store.create(ROBOT, HOST, "mine", capture())
    store.create(ROBOT, HOST, "mine too", capture())
    store.update(ROBOT, HOST, mine.point_id, name="renamed")
    store.update(ROBOT, HOST, mine.point_id, capture=capture(joints=(7.0,) * 6))
    store.delete(ROBOT, HOST, mine.point_id)
    # operations aimed at another robot's or host's point id never touch the entry
    with pytest.raises(PointError):
        store.update(ROBOT, HOST, "shared-id", name="hijack")
    with pytest.raises(PointError):
        store.delete(ROBOT, HOST, "shared-id")


def test_c6_entries_of_other_robots_hosts_and_unparseable_entries_survive_every_write(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    foreign = _foreign_entries()
    write_document(path, foreign)
    store = PointStore(path, events=bus)
    assert store.list(ROBOT, HOST) == ()  # the half entry is not a point
    _write_all_kinds_of_writes(store)
    survivors = read_document(path)["points"]
    for entry in foreign:
        assert entry in survivors, entry
    assert [e for e in survivors if e in foreign] == foreign  # same order
    assert len(survivors) == len(foreign) + 1


@pytest.mark.parametrize("junk", ["a string", 42, None, [1, 2, 3], True])
def test_c6_an_entry_that_is_not_even_an_object_survives_every_write(
    tmp_path: Path, bus: EventBus, junk: object
) -> None:
    """core.md 9 and M6 section 4: entries the store cannot use are kept in the file untouched."""
    path = points_path(tmp_path, simulated=False)
    foreign = [entry_for("their point", robot="cr5"), junk, entry_for("old", host="192.168.5.99")]
    write_document(path, foreign)
    store = PointStore(path, events=bus)
    made = store.create(ROBOT, HOST, "mine", capture())
    store.update(ROBOT, HOST, made.point_id, name="renamed")
    survivors = read_document(path)["points"]
    assert foreign[0] in survivors
    assert junk in survivors
    assert foreign[2] in survivors


def test_c6_other_entries_survive_a_failed_write_and_a_reload(
    tmp_path: Path, bus: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = points_path(tmp_path, simulated=False)
    foreign = _foreign_entries()
    write_document(path, foreign)
    before = path.read_bytes()
    store = PointStore(path, events=bus)
    fail_replace_of(monkeypatch, path)
    with pytest.raises(StorageError):
        store.create(ROBOT, HOST, "x", capture())
    monkeypatch.undo()
    assert path.read_bytes() == before
    store.create(ROBOT, HOST, "x", capture())
    reloaded = PointStore(path, events=bus)
    assert [p.name for p in reloaded.list(ROBOT, HOST)] == ["x"]
    assert all(e in read_document(path)["points"] for e in foreign)


def test_c6_other_robots_and_hosts_are_never_listed_or_found(tmp_path: Path, bus: EventBus) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(
        path,
        [
            entry_for("a", point_id="id-a"),
            entry_for("b", robot="cr5", point_id="id-b"),
            entry_for("c", host="192.168.5.99", point_id="id-c"),
        ],
    )
    store = PointStore(path, events=bus)
    assert [p.point_id for p in store.list(ROBOT, HOST)] == ["id-a"]
    assert [p.point_id for p in store.list("cr5", HOST)] == ["id-b"]
    assert [p.point_id for p in store.list(ROBOT, "192.168.5.99")] == ["id-c"]
    assert store.list("cr3", "192.168.5.12") == ()  # an id pointed at another address: none
    for robot, host, point_id in [
        (ROBOT, HOST, "id-b"),
        (ROBOT, HOST, "id-c"),
        ("cr5", HOST, "id-a"),
    ]:
        with pytest.raises(PointError) as info:
            store.get(robot, host, point_id)
        assert info.value.code == "not_found"


def test_c6_update_and_delete_of_another_robots_point_change_nothing(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(path, [entry_for("b", robot="cr5", point_id="id-b")])
    before = path.read_bytes()
    store = PointStore(path, events=bus)
    with pytest.raises(PointError) as info:
        store.update(ROBOT, HOST, "id-b", name="stolen")
    assert info.value.code == "not_found"
    with pytest.raises(PointError) as info:
        store.delete(ROBOT, HOST, "id-b")
    assert info.value.code == "not_found"
    assert path.read_bytes() == before
    assert events_of(bus, "point") == []


def test_c6_an_operation_on_one_robot_leaves_a_point_with_the_same_id_elsewhere(
    tmp_path: Path, bus: EventBus
) -> None:
    path = points_path(tmp_path, simulated=False)
    ours = entry_for("ours", point_id="dup")
    theirs = entry_for("theirs", robot="cr5", point_id="dup")
    write_document(path, [ours, theirs])
    store = PointStore(path, events=bus)
    store.update(ROBOT, HOST, "dup", name="ours renamed")
    assert read_document(path)["points"][1] == theirs
    store.delete(ROBOT, HOST, "dup")
    assert read_document(path)["points"] == [theirs]
    assert store.get("cr5", HOST, "dup").name == "theirs"


def test_c6_the_two_paths_differ_and_follow_the_specification(tmp_path: Path) -> None:
    real = points_path(tmp_path, simulated=False)
    sim = points_path(tmp_path, simulated=True)
    assert real != sim
    assert real == tmp_path / "points.json"
    assert sim == tmp_path / "sim" / "points.json"


def test_c6_a_simulated_robots_points_are_in_their_own_file(tmp_path: Path, bus: EventBus) -> None:
    real = PointStore(points_path(tmp_path, simulated=False), events=bus)
    sim = PointStore(points_path(tmp_path, simulated=True), events=bus)
    taught_on_sim = sim.create(ROBOT, HOST, "taught on the simulator", capture())
    taught_real = real.create(ROBOT, HOST, "taught on the arm", capture())
    assert [p.name for p in real.list(ROBOT, HOST)] == ["taught on the arm"]
    assert [p.name for p in sim.list(ROBOT, HOST)] == ["taught on the simulator"]
    assert [p["point_id"] for p in read_document(tmp_path / "sim" / "points.json")["points"]] == [
        taught_on_sim.point_id
    ]
    assert [p["point_id"] for p in read_document(tmp_path / "points.json")["points"]] == [
        taught_real.point_id
    ]
    # fresh stores on the same files agree
    assert PointStore(points_path(tmp_path, simulated=True), events=bus).list(ROBOT, HOST) == (
        taught_on_sim,
    )


def test_c6_the_two_files_keep_separate_backups_and_corruption_stays_separate(
    tmp_path: Path, bus: EventBus
) -> None:
    real_path = points_path(tmp_path, simulated=False)
    sim_path = points_path(tmp_path, simulated=True)
    real = PointStore(real_path, events=bus)
    sim = PointStore(sim_path, events=bus)
    real.create(ROBOT, HOST, "real one", capture())
    real.create(ROBOT, HOST, "real two", capture())
    sim.create(ROBOT, HOST, "sim one", capture())
    sim.create(ROBOT, HOST, "sim two", capture())
    sim_path.write_text("broken", encoding="utf-8")
    restored = PointStore(sim_path, events=bus)
    assert [p.name for p in restored.list(ROBOT, HOST)] == ["sim one"]  # its own backup, not real's
    assert [p.name for p in PointStore(real_path, events=bus).list(ROBOT, HOST)] == [
        "real one",
        "real two",
    ]


# -- T6.22, ruling 129(g): names are NFC, a format character is refused, "taken" folds case --------

COMPOSED_E = "é"  # é
DECOMPOSED_E = "é"


def stored_names(store: PointStore) -> list[str]:
    return [p.name for p in store.list(ROBOT, HOST)]


def refusal_of(call: Any) -> PointError:
    with pytest.raises(PointError) as raised:
        call()
    return raised.value


def test_t622_a_decomposed_name_is_stored_composed(tmp_path: Path, store: PointStore) -> None:
    point = store.create(ROBOT, HOST, f"caf{DECOMPOSED_E}", capture())
    assert point.name == f"caf{COMPOSED_E}"
    assert stored_names(store) == [f"caf{COMPOSED_E}"]
    assert f"caf{COMPOSED_E}" in (tmp_path / "points.json").read_text(encoding="utf-8")
    assert DECOMPOSED_E not in (tmp_path / "points.json").read_text(encoding="utf-8")
    assert check_name(f"caf{DECOMPOSED_E}") == f"caf{COMPOSED_E}"


def test_t622_a_rename_is_stored_composed(store: PointStore) -> None:
    point = store.create(ROBOT, HOST, "plain", capture())
    renamed = store.update(ROBOT, HOST, point.point_id, name=f"r{DECOMPOSED_E}sum{DECOMPOSED_E}")
    assert renamed.name == f"r{COMPOSED_E}sum{COMPOSED_E}"
    assert stored_names(store) == [f"r{COMPOSED_E}sum{COMPOSED_E}"]


@pytest.mark.parametrize("char", ["\u200b", "\u202e", "\ufeff", "\u2060"])
@pytest.mark.parametrize("where", ["inside", "end", "start", "alone"])
def test_t622_a_format_character_is_refused_as_control_character(
    store: PointStore, char: str, where: str
) -> None:
    name = {"inside": f"ab{char}cd", "end": f"abcd{char}", "start": f"{char}abcd", "alone": char}[
        where
    ]
    error = refusal_of(lambda: store.create(ROBOT, HOST, name, capture()))
    assert (error.code, error.problem) == ("name_invalid", "control_character")
    assert stored_names(store) == []
    error = refusal_of(lambda: check_name(name))
    assert (error.code, error.problem) == ("name_invalid", "control_character")


def test_t622_a_format_character_in_a_rename_is_refused_and_changes_nothing(
    store: PointStore,
) -> None:
    point = store.create(ROBOT, HOST, "plain", capture())
    error = refusal_of(lambda: store.update(ROBOT, HOST, point.point_id, name="a\u200bb"))
    assert (error.code, error.problem) == ("name_invalid", "control_character")
    assert store.get(ROBOT, HOST, point.point_id) == point


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Straße", "STRASSE"),
        ("Straße", "strasse"),
        ("STRASSE", "straße"),
        (f"caf{COMPOSED_E}", f"caf{DECOMPOSED_E}"),
        (f"CAF{COMPOSED_E.upper()}", f"caf{DECOMPOSED_E}"),
        (f"caf{DECOMPOSED_E}", f"CAF{DECOMPOSED_E.upper()}"),
        ("ǅ", "ǆ"),  # a titlecase digraph against its lower case
        ("İ", "i̇"),  # Turkish dotted capital I folds to i + combining dot above
    ],
)
def test_t622_taken_compares_nfc_case_folded_names(
    store: PointStore, first: str, second: str
) -> None:
    store.create(ROBOT, HOST, first, capture())
    error = refusal_of(lambda: store.create(ROBOT, HOST, second, capture()))
    assert (error.code, error.problem) == ("name_taken", "taken")
    assert len(store.list(ROBOT, HOST)) == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("I", "ı"),  # dotless i is its own letter: casefold leaves it, "I" folds to "i"
        ("İ", "i"),  # dotted capital I folds to "i" + U+0307, which is not "i"
        ("İ", "I"),
        ("ı", "i"),
        ("e", COMPOSED_E),  # an accent makes another letter
        ("ab", "a b"),
    ],
)
def test_t622_turkish_i_and_accents_are_not_merged(
    store: PointStore, first: str, second: str
) -> None:
    """`str.casefold` is locale-free: "I" -> "i"; "ı" (U+0131) stays "ı"; "İ" (U+0130) becomes
    "i" followed by U+0307. So the Turkish pairs are NOT taken against each other, except the
    dotted capital against "i" + combining dot (tested above). Pinned as it is."""
    assert "ı".casefold() == "ı"
    assert "İ".casefold() == "i̇"
    assert "I".casefold() == "i"
    store.create(ROBOT, HOST, first, capture())
    store.create(ROBOT, HOST, second, capture())
    assert len(store.list(ROBOT, HOST)) == 2


def test_t622_a_rename_onto_a_folded_equal_name_is_refused_and_to_its_own_is_not(
    store: PointStore,
) -> None:
    one = store.create(ROBOT, HOST, "Straße", capture())
    two = store.create(ROBOT, HOST, "other", capture())
    error = refusal_of(lambda: store.update(ROBOT, HOST, two.point_id, name="STRASSE"))
    assert (error.code, error.problem) == ("name_taken", "taken")
    renamed = store.update(ROBOT, HOST, one.point_id, name="STRASSE")  # its own, folded equal
    assert renamed.name == "STRASSE"


def test_t622_the_limit_of_40_counts_the_normalised_trimmed_name(store: PointStore) -> None:
    forty_decomposed = DECOMPOSED_E * 40  # 80 code points, 40 after NFC
    point = store.create(ROBOT, HOST, forty_decomposed, capture())
    assert point.name == COMPOSED_E * 40
    assert len(check_name(f"  {forty_decomposed}  ")) == 40
    assert check_name(f"   {'x' * 40}   ") == "x" * 40
    error = refusal_of(lambda: store.create(ROBOT, HOST, DECOMPOSED_E * 41, capture()))
    assert (error.code, error.problem) == ("name_invalid", "too_long")
    error = refusal_of(lambda: check_name("x" * 41))
    assert error.problem == "too_long"
    # characters that compose out of existence are not counted: 41 code points that normalise
    # to 40 are accepted
    assert check_name("e" * 39 + DECOMPOSED_E) == "e" * 39 + COMPOSED_E
    assert len("e" * 39 + DECOMPOSED_E) == 41


def test_t622_a_name_of_only_format_characters_or_blanks_is_refused(store: PointStore) -> None:
    assert refusal_of(lambda: store.create(ROBOT, HOST, " \t ", capture())).problem == "empty"
    assert (
        refusal_of(lambda: store.create(ROBOT, HOST, " \u200b ", capture())).problem
        == "control_character"
    )


def _file_with_decomposed_name(tmp_path: Path) -> tuple[Path, str]:
    path = points_path(tmp_path, simulated=False)
    decomposed = f"caf{DECOMPOSED_E}"
    write_document(path, [entry_for(decomposed, point_id="old-style")])
    return path, decomposed


def test_t622_a_stored_name_that_is_not_nfc_is_read_as_it_is(tmp_path: Path, bus: EventBus) -> None:
    path, decomposed = _file_with_decomposed_name(tmp_path)
    store = PointStore(path, events=bus)
    assert stored_names(store) == [decomposed]
    assert store.get(ROBOT, HOST, "old-style").name == decomposed


def test_t622_a_stored_name_that_is_not_nfc_is_compared_after_normalisation(
    tmp_path: Path, bus: EventBus
) -> None:
    path, decomposed = _file_with_decomposed_name(tmp_path)
    store = PointStore(path, events=bus)
    for name in (f"caf{COMPOSED_E}", f"CAF{COMPOSED_E.upper()}", decomposed):
        error = refusal_of(lambda name=name: store.create(ROBOT, HOST, name, capture()))
        assert error.code == "name_taken"


def test_t622_a_reteach_keeps_a_stored_name_that_is_not_nfc(tmp_path: Path, bus: EventBus) -> None:
    path, decomposed = _file_with_decomposed_name(tmp_path)
    store = PointStore(path, events=bus)
    taught = store.update(ROBOT, HOST, "old-style", capture=capture((1.0, 2.0, 3.0, 4.0, 5.0, 6.0)))
    assert taught.name == decomposed
    assert taught.revision == 2
    assert stored_names(store) == [decomposed]
    assert read_document(path)["points"][0]["name"] == decomposed


def test_t622_a_rename_replaces_a_stored_name_that_is_not_nfc(
    tmp_path: Path, bus: EventBus
) -> None:
    path, decomposed = _file_with_decomposed_name(tmp_path)
    store = PointStore(path, events=bus)
    renamed = store.update(ROBOT, HOST, "old-style", name=decomposed)  # the same text, typed again
    assert renamed.name == f"caf{COMPOSED_E}"
    assert read_document(path)["points"][0]["name"] == f"caf{COMPOSED_E}"
    assert renamed.revision == 2


_ALPHABET = "aAbBiIıİsSßẞſeE ́̇"


def _folded(name: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


@st.composite
def _name_pairs(draw: st.DrawFn) -> tuple[str, str]:
    first = draw(st.text(alphabet=_ALPHABET, min_size=1, max_size=8))
    variants = [
        first,
        first.upper(),
        first.lower(),
        first.swapcase(),
        unicodedata.normalize("NFD", first),
        unicodedata.normalize("NFD", first).upper(),
        first.casefold(),
    ]
    second = draw(
        st.one_of(st.sampled_from(variants), st.text(alphabet=_ALPHABET, min_size=1, max_size=8))
    )
    return first, second


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(pair=_name_pairs())
def test_t622_property_two_accepted_names_are_taken_exactly_when_their_folded_forms_are_equal(
    pair: tuple[str, str],
) -> None:
    first, second = pair
    try:
        check_name(first)
        check_name(second)
    except PointError:
        assume(False)
    with tempfile.TemporaryDirectory() as directory:
        store = PointStore(points_path(Path(directory), simulated=False), events=EventBus())
        store.create(ROBOT, HOST, first, capture())
        codes: list[str] = []
        try:
            store.create(ROBOT, HOST, second, capture())
        except PointError as error:
            taken = error.code == "name_taken"
            codes.append(error.code)
        else:
            taken = False
        assert codes in ([], ["name_taken"])
        assert taken == (_folded(first) == _folded(second)), (first, second)
        assert len(store.list(ROBOT, HOST)) == (1 if taken else 2)


# -- T6.22, ruling 129(e): a points file from a newer version ------------------------------------


def test_t622_a_newer_format_version_raises_points_file_unavailable_from_the_constructor(
    tmp_path: Path,
) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(path, [entry_for("future", point_id="x")], version=2)
    before = path.read_bytes()
    with pytest.raises(PointsFileUnavailable) as raised:
        PointStore(path, events=EventBus())
    error = raised.value
    assert isinstance(error, StorageError)
    assert Path(error.path) == path
    assert isinstance(error.reason, str)
    assert "newer" in error.reason
    assert error.reason in str(error)
    assert path.read_bytes() == before
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == [
        "points.json"
    ]  # nothing set aside, no backup, no temporary file


def test_t622_the_unavailable_file_of_a_simulated_robot_is_left_alone_too(tmp_path: Path) -> None:
    path = points_path(tmp_path, simulated=True)
    write_document(path, [entry_for("future")], version=7)
    before = path.read_bytes()
    with pytest.raises(PointsFileUnavailable) as raised:
        PointStore(path, events=EventBus())
    assert Path(raised.value.path) == path
    assert path.read_bytes() == before
    assert sorted(
        p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()
    ) == ["sim/points.json"]


def test_t622_a_newer_file_publishes_no_event_and_a_second_try_fails_the_same_way(
    tmp_path: Path,
) -> None:
    path = points_path(tmp_path, simulated=False)
    write_document(path, [entry_for("future")], version=2)
    bus = EventBus()
    for _ in range(2):
        with pytest.raises(PointsFileUnavailable):
            PointStore(path, events=bus)
    assert events_of(bus) == []
