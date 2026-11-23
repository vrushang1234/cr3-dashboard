"""After a trim the motion-record file holds exactly the bytes of the newest half of its lines
(BOARD.md ruling 175; `backend/core/motion_records.py`): the trim makes no call over the whole
file, so its cut is found in pieces, and the bytes must not change by it.

Only the store's public methods and the file on disk are used. The expectation is made from the
same input with a store that has no bound, so the test needs no copy of the store's own record
format: what a trimmed store holds is the lines of the untrimmed one from its middle on. A file
cut short by a kill has its last line made whole by the next append (a line of its own, counted
with the others).

Proven by breaking the product: the cut one line too far, `range(lines // 2)` made
`range(lines // 2 + 1)` in `MotionRecordStore._trim` of `backend/core/motion_records.py`
(catalogue B207).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.core.motion_records import MotionRecordStore


def _row(n: int, pad: int) -> dict[str, object]:
    return {"motion_id": f"m{n}", "recorded_utc": f"2026-03-01T10:00:{n % 60:02d}Z", "p": "x" * pad}


def _lines(count: int, pad: int) -> bytes:
    store_form = (
        json.dumps(_row(n, pad), ensure_ascii=True, separators=(",", ":")).encode("ascii")
        for n in range(count)
    )
    return b"".join(line + b"\n" for line in store_form)


def _newest_half(untrimmed: bytes) -> bytes:
    """The lines of `untrimmed` from the middle on: the oldest ``len // 2`` are dropped."""
    lines = untrimmed.split(b"\n")
    assert lines.pop() == b"", "the untrimmed file must end with a line end"
    return b"".join(line + b"\n" for line in lines[len(lines) // 2 :])


def _trimmed_and_untrimmed(tmp_path: Path, initial: bytes, bound: int) -> tuple[bytes, bytes, bool]:
    """The file after one append with a store of ``bound`` bytes, the same file after the same
    append with no bound, and whether the first one was over its bound (was trimmed)."""
    new = _row(10_000, 40)
    free = tmp_path / "free.jsonl"
    free.write_bytes(initial)
    MotionRecordStore(free, max_bytes=1 << 40).append(new)
    bounded = tmp_path / "bounded.jsonl"
    bounded.write_bytes(initial)
    MotionRecordStore(bounded, max_bytes=bound).append(new)
    untrimmed = free.read_bytes()
    return bounded.read_bytes(), untrimmed, len(untrimmed) > bound


@pytest.mark.parametrize("lines", [9, 10, 401, 1500])
def test_a_full_file_keeps_the_bytes_of_its_newest_half(tmp_path: Path, lines: int) -> None:
    initial = _lines(lines, pad=150)  # 1,500 lines are over 300 KiB: several 64 KiB pieces
    bound = len(initial) + 1
    after, untrimmed, trimmed = _trimmed_and_untrimmed(tmp_path, initial, bound)
    assert trimmed
    assert after == _newest_half(untrimmed)
    assert after.endswith(b"\n")
    assert len(after) < len(untrimmed)


@pytest.mark.parametrize("cut", [1, 20, 120])
def test_a_file_with_a_torn_last_line_keeps_the_bytes_of_its_newest_half(
    tmp_path: Path, cut: int
) -> None:
    whole = _lines(801, pad=150)
    initial = whole[:-cut]  # the last record cut short by a kill: no line end
    assert not initial.endswith(b"\n")
    after, untrimmed, trimmed = _trimmed_and_untrimmed(tmp_path, initial, len(initial))
    assert trimmed
    assert untrimmed.count(b"\n") == 802  # the torn line is a line of its own now
    assert after == _newest_half(untrimmed)
    assert after.endswith(b"\n")


@pytest.mark.parametrize("initial_lines", [0, 1, 2, 3])
def test_a_short_file_over_its_bound_keeps_the_bytes_of_its_newest_half(
    tmp_path: Path, initial_lines: int
) -> None:
    initial = _lines(initial_lines, pad=10)
    after, untrimmed, trimmed = _trimmed_and_untrimmed(tmp_path, initial, 1)
    assert trimmed
    assert untrimmed.count(b"\n") == initial_lines + 1
    assert after == _newest_half(untrimmed)
    assert after, "a trim never empties the file: the newest record is kept"
    # one line (a record bigger than the whole bound) is kept as it is
    if initial_lines == 0:
        assert after == untrimmed


def test_a_file_within_its_bound_is_not_trimmed(tmp_path: Path) -> None:
    initial = _lines(50, pad=100)
    after, untrimmed, trimmed = _trimmed_and_untrimmed(tmp_path, initial, 10 * len(initial))
    assert not trimmed
    assert after == untrimmed


def test_the_trimmed_file_keeps_the_newest_record_and_reads_back_in_order(
    tmp_path: Path,
) -> None:
    path = tmp_path / "records.jsonl"
    initial = _lines(1000, pad=150)
    path.write_bytes(initial)
    store = MotionRecordStore(path, max_bytes=len(initial) + 1)
    store.append(_row(5000, 150))
    rows = store.read_all()
    assert rows[-1]["motion_id"] == "m5000"
    assert [r["motion_id"] for r in rows[:-1]] == [f"m{n}" for n in range(500, 1000)]
