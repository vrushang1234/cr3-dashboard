"""The motion records on disk (BOARD.md ruling 71, F13): one JSON-lines file per robot.

``<data dir>/state/motion-records/<robot_id>.jsonl``, one record per line, appended and flushed
as each record is made, so a server restart during a characterisation run loses nothing. A
simulated robot's file is ``<data dir>/state/motion-records/sim/<robot_id>.jsonl`` (BOARD.md
ruling 94(b)): a real robot never reads or writes it, and the other way round. The file is
bounded: when it passes ``MAX_BYTES`` (4 MiB, about 2000 records) the oldest half of its lines is
dropped by an atomic rewrite. Field names are those of the in-memory record (ruling 49) plus
``recorded_utc``, which with ``motion_id`` identifies a record when the file and memory are
merged. Two things never go to disk: a client id (ruling 5: every ``*client_id`` is blanked) and a
raw ``perf_counter_ns`` value (it means nothing in another process: every ``*_ns`` is blanked).

Every call here is storage I/O: ``append`` is called only by the core's record-writer thread,
never by the motion loop; ``read_all`` by the diagnostics path and at server start.
"""

from __future__ import annotations

import io
import json
import logging
import os
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

from backend.core.storage import write_atomic

__all__ = ["MAX_BYTES", "MotionRecordStore", "motion_records_path", "record_key", "storable"]

MAX_BYTES: Final[int] = 4 * 1024 * 1024
_COUNT_PIECE: Final[int] = 64 * 1024  # bytes counted in one call when the file is trimmed
_SIM_DIR: Final = "sim"

_log = logging.getLogger("cr3.core.motion_records")


def motion_records_path(data_dir: Path, robot_id: str, *, simulated: bool) -> Path:
    """The records file of ``robot_id``: a simulated robot's sits apart (ruling 94(b))."""
    folder = Path(data_dir) / "state" / "motion-records"
    if simulated:
        folder = folder / _SIM_DIR
    return folder / f"{robot_id}.jsonl"


def record_key(row: Mapping[str, Any]) -> tuple[Any, Any]:
    """What identifies a record when the file and memory are merged."""
    return (row.get("motion_id"), row.get("recorded_utc"))


def storable(value: Any) -> Any:
    """``value`` as plain JSON-ready values with client ids and raw ``*_ns`` values blanked."""
    if isinstance(value, Mapping):
        return {
            str(key): None if str(key).endswith(("client_id", "_ns")) else storable(item)
            for key, item in value.items()
        }
    if isinstance(value, tuple | list):
        return [storable(item) for item in value]
    return value


class MotionRecordStore:
    """The file of one robot's motion records."""

    def __init__(self, path: Path, *, max_bytes: int = MAX_BYTES) -> None:
        self._path = Path(path)
        self._max_bytes = max_bytes

    @property
    def path(self) -> Path:
        return self._path

    def read_all(self) -> list[dict[str, Any]]:
        """Every record on disk, oldest first; a line that is not a JSON object is skipped."""
        return list(self.iter_records())

    def iter_records(self) -> Iterator[dict[str, Any]]:
        """``read_all`` one record at a time, so that a reader keeps one record alive at once.

        The file is read in one call (which gives the interpreter up) and taken a line at a time
        (decoding and splitting 4 MiB in one call keeps the interpreter for about 4 ms, T7.12c);
        the records are ASCII JSON, so a line ends only at ``\\n``.
        """
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return
        except OSError:
            _log.warning("could not read %s", self._path.name, exc_info=True)
            return
        for raw_line in io.BytesIO(raw):
            line = raw_line.decode("utf-8", errors="replace")
            try:
                row = json.loads(line)
            except ValueError:
                continue  # a line cut short by a kill
            if isinstance(row, dict):
                yield row

    def append(self, row: Mapping[str, Any]) -> None:
        """Append one record and flush; trims the file when it is over the bound. Never raises."""
        try:
            line = json.dumps(storable(row), ensure_ascii=True, separators=(",", ":"), default=str)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a+b") as handle:
                # A file cut short by a kill does not end with a newline: start on a new line, so
                # the torn last line costs one record and not two (ruling 101, N5).
                end = handle.seek(0, os.SEEK_END)
                prefix = b""
                if end > 0:
                    handle.seek(end - 1)
                    if handle.read(1) != b"\n":
                        prefix = b"\n"
                handle.write(prefix + line.encode("ascii") + b"\n")
                handle.flush()
            if self._path.stat().st_size > self._max_bytes:
                self._trim()
        except Exception:  # noqa: BLE001 - a failed write is logged; the motion path goes on
            _log.warning("could not write a motion record to %s", self._path.name, exc_info=True)

    def _trim(self) -> None:
        """Drop the oldest half of the lines (atomic rewrite).

        No call here works on the whole 4 MiB at once, because no other thread can run during
        such a call (T7.12i, measured on the record writer during the other robot's jog): the
        file was split into some 2,700 line objects and joined again (up to 11 ms), and even
        counting its line ends in one call takes 4 ms. The line ends are counted in pieces of
        ``_COUNT_PIECE`` bytes, the cut is found line by line, and the kept part is written from
        a view of the bytes read, not a copy. The records are ASCII JSON, so a line ends only at
        ``\\n``.
        """
        data = self._path.read_bytes()
        lines = sum(
            data.count(b"\n", start, start + _COUNT_PIECE)
            for start in range(0, len(data), _COUNT_PIECE)
        )
        torn = bool(data) and not data.endswith(b"\n")
        if torn:
            lines += 1
        cut = 0
        for _ in range(lines // 2):
            cut = data.index(b"\n", cut) + 1
        kept = memoryview(data)[cut:]
        write_atomic(self._path, bytes(kept) + b"\n" if torn and len(kept) else kept)
