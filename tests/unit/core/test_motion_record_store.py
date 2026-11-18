"""Ruling 101 N5: a torn last line costs one record, and the file stays within its bound."""

from __future__ import annotations

import json
from pathlib import Path

from backend.core.motion_records import MotionRecordStore


def _row(n: int, pad: int = 0) -> dict[str, object]:
    return {
        "motion_id": f"m{n}",
        "recorded_utc": f"2026-03-01T10:00:{n % 60:02d}Z",
        "pad": "x" * pad,
    }


def test_a_torn_last_line_followed_by_an_append_loses_only_the_torn_record(
    tmp_path: Path,
) -> None:
    path = tmp_path / "records.jsonl"
    store = MotionRecordStore(path)
    store.append(_row(1))
    store.append(_row(2))
    whole = path.read_bytes()
    second_line_start = whole.index(b"\n") + 1
    path.write_bytes(whole[: second_line_start + 15])  # the second record cut short by a kill
    assert not path.read_bytes().endswith(b"\n")
    store.append(_row(3))
    assert [r["motion_id"] for r in store.read_all()] == ["m1", "m3"]  # only m2 is lost
    lines = path.read_bytes().split(b"\n")
    assert lines[-1] == b""
    assert json.loads(lines[-2])["motion_id"] == "m3"


def test_an_append_to_a_file_that_ends_properly_adds_no_blank_line(tmp_path: Path) -> None:
    path = tmp_path / "records.jsonl"
    store = MotionRecordStore(path)
    for n in range(3):
        store.append(_row(n))
    assert b"\n\n" not in path.read_bytes()
    assert len(path.read_bytes().splitlines()) == 3


def test_the_first_append_to_a_missing_file_and_to_an_empty_one(tmp_path: Path) -> None:
    store = MotionRecordStore(tmp_path / "deep" / "records.jsonl")
    store.append(_row(1))
    assert not store.path.read_bytes().startswith(b"\n")
    empty = MotionRecordStore(tmp_path / "empty.jsonl")
    empty.path.write_bytes(b"")
    empty.append(_row(2))
    assert [r["motion_id"] for r in empty.read_all()] == ["m2"]


def test_the_file_stays_within_its_size_bound_with_torn_lines_in_between(tmp_path: Path) -> None:
    bound = 4096
    path = tmp_path / "records.jsonl"
    store = MotionRecordStore(path, max_bytes=bound)
    biggest = 0
    for n in range(200):
        store.append(_row(n, pad=100))
        if n % 7 == 0:  # a kill cut the last line short
            path.write_bytes(path.read_bytes()[:-20])
        biggest = max(biggest, path.stat().st_size)
        assert path.stat().st_size <= bound + 400, (n, path.stat().st_size)
    assert biggest > bound // 2  # it did fill up and was trimmed, not just stay small
    rows = store.read_all()
    assert rows
    assert rows[-1]["motion_id"] == "m199"  # the newest survives the trimming
    assert path.read_bytes().endswith(b"\n")
