"""Telemetry recording to CSV (core.md 10).

One recording at a time per robot. The feedback reader calls ``Recorder.offer`` for every valid
packet; ``offer`` only appends a reference to a bounded in-memory queue (or counts a dropped
row). A writer thread formats the rows, writes them, flushes once a second and, every 5 s,
checks the duration and the free disk space.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Final

import backend
from backend.core.errors import CoreError, StorageError
from backend.core.storage import write_atomic

if TYPE_CHECKING:
    from backend.core.config import RecordingConfig, RobotConfig
    from backend.core.events import EventBus
    from backend.core.snapshot import FeedbackView

__all__ = [
    "CSV_COLUMNS",
    "CSV_FORMAT_VERSION",
    "META_FORMAT_VERSION",
    "QUEUE_CAPACITY",
    "Recorder",
    "RecordingError",
    "RecordingInfo",
    "format_row",
]

CSV_FORMAT_VERSION: Final[int] = 1
META_FORMAT_VERSION: Final[int] = 1
QUEUE_CAPACITY: Final[int] = 2500  # 20 s of packets (core.md 10)

_LABEL_PATTERN: Final = re.compile(r"[A-Za-z0-9_-]{1,32}")
_NAME_PATTERN: Final = re.compile(
    r"rec-\d{8}T\d{6}Z-[a-z][a-z0-9_-]{0,31}(-[A-Za-z0-9_-]{1,32})?\.csv"
)
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"
_UTC_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_WRITER_POLL_S: Final[float] = 0.02
_FLUSH_PERIOD_S: Final[float] = 1.0
_CHECK_PERIOD_S: Final[float] = 5.0
_WARN_PERIOD_S: Final[float] = 1.0
_JOIN_TIMEOUT_S: Final[float] = 10.0
_MIB: Final[int] = 1024 * 1024
_NS_PER_S: Final[int] = 1_000_000_000


def _sleep_unless_stopped(stop: threading.Event, delay_s: float) -> None:
    """Sleep ``delay_s`` with ``time.sleep`` to an absolute ``perf_counter`` deadline, in
    slices of at most ``_WRITER_POLL_S`` that see ``stop`` (ruling 150(d); never
    ``Event.wait(timeout)``, which rounds to about 15 ms on Windows). Returns early once
    ``stop`` is set, at most one slice (20 ms) late."""
    deadline_s = time.perf_counter() + delay_s
    while not stop.is_set():
        remaining_s = deadline_s - time.perf_counter()
        if remaining_s <= 0:
            return
        time.sleep(min(remaining_s, _WRITER_POLL_S))


_log = logging.getLogger("cr3.core.recording")


def _build_columns() -> tuple[tuple[str, str], ...]:
    columns: list[tuple[str, str]] = [
        ("packet_seq", "count"),
        ("host_time_s", "s"),
        ("controller_time_ms", "ms"),
        ("lag_ms", "ms"),
        ("robot_mode", "none"),
    ]

    def six(stem: str, unit: str) -> None:
        columns.extend((f"{stem}_j{joint}", unit) for joint in range(1, 7))

    six("q_actual_deg", "deg")
    six("q_target_deg", "deg")
    six("qd_actual_deg_s", "deg/s")
    six("i_actual", "unspecified")
    six("m_actual", "unspecified")
    columns.extend(
        [
            ("tcp_x_mm", "mm"),
            ("tcp_y_mm", "mm"),
            ("tcp_z_mm", "mm"),
            ("tcp_rx_deg", "deg"),
            ("tcp_ry_deg", "deg"),
            ("tcp_rz_deg", "deg"),
        ]
    )
    six("temperature_c", "deg C")
    columns.append(("speed_scaling_percent", "percent"))
    columns.extend(
        (name, "flag")
        for name in (
            "enable_status",
            "error_status",
            "drag_status",
            "running_status",
            "run_queued_cmd",
        )
    )
    columns.append(("brake_status", "bit mask"))
    columns.append(("digital_inputs", "bit mask"))
    columns.append(("digital_outputs", "bit mask"))
    return tuple(columns)


CSV_COLUMNS: Final[tuple[tuple[str, str], ...]] = _build_columns()
"""The 56 ``(name, unit)`` pairs of core.md 10.1, in file order."""

_HEADER: Final[str] = ",".join(name for name, _ in CSV_COLUMNS)


def format_row(view: FeedbackView, first_t_rx_ns: int) -> str:
    """One CSV row (no line end) for ``view``; ``host_time_s`` counts from ``first_t_rx_ns``."""
    packet = view.packet
    host_time_s = (view.t_rx_ns - first_t_rx_ns) / _NS_PER_S
    fields = [
        f"{view.packet_seq:d}",
        f"{host_time_s:.6f}",
        f"{packet.timestamp_ms:d}",
        f"{view.lag_ms:.1f}",
        f"{packet.robot_mode:d}",
    ]
    for group in (
        packet.q_actual_deg,
        packet.q_target_deg,
        packet.qd_actual_deg_s,
        packet.i_actual,
        packet.m_actual,
        packet.tool_vector_actual,
    ):
        fields.extend(f"{value:.4f}" for value in group)
    fields.extend(f"{value:.2f}" for value in packet.motor_temperatures)
    fields.append(f"{packet.speed_scaling:.1f}")
    fields.extend(
        f"{value:d}"
        for value in (
            packet.enable_status,
            packet.error_status,
            packet.drag_status,
            packet.running_status,
            packet.run_queued_cmd,
            packet.brake_status,
        )
    )
    fields.append(f"{packet.digital_inputs:016x}")
    fields.append(f"{packet.digital_outputs:016x}")
    return ",".join(fields)


class RecordingError(CoreError):
    """A recording operation was refused. ``code`` is an API error code (api.md section 2)."""

    code: str

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class RecordingInfo:
    """One recording, with the fields of the API's ``RecordingInfo``."""

    name: str  # file name of the CSV
    path: str  # absolute
    robot_id: str
    label: str | None
    status: str  # "recording", "complete" or "interrupted"
    stop_reason: str | None  # "operator", "max_duration", "disk_low", "shutdown", "error"
    started_utc: str
    stopped_utc: str | None
    duration_s: float | None
    rows: int | None  # for the active recording: rows written so far
    dropped_rows: int
    size_bytes: int

    def to_json(self) -> dict[str, Any]:
        """The plain-value form used in events and the API."""
        return {
            "name": self.name,
            "path": self.path,
            "robot_id": self.robot_id,
            "label": self.label,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "started_utc": self.started_utc,
            "stopped_utc": self.stopped_utc,
            "duration_s": self.duration_s,
            "rows": self.rows,
            "dropped_rows": self.dropped_rows,
            "size_bytes": self.size_bytes,
        }


class _Session:
    """State of the recording in progress. Written by the writer thread except where noted."""

    def __init__(self, *, name: str, csv_path: Path, label: str | None, started: datetime) -> None:
        self.name = name
        self.csv_path = csv_path
        self.meta_path = csv_path.with_name(name[: -len(".csv")] + ".meta.json")
        self.label = label
        self.started = started
        self.started_ns = time.perf_counter_ns()
        self.queue: deque[FeedbackView] = deque()
        self.first_t_rx_ns: int | None = None  # set by offer (reader thread)
        self.dropped_rows = 0  # incremented by offer (reader thread)
        self.rows = 0
        self.first_seq: int | None = None
        self.last_seq: int | None = None
        self.stop_requested = threading.Event()
        self.stop_reason: str = "operator"
        self.accepting = True  # cleared before the writer drains; read by offer
        self.thread: threading.Thread | None = None
        self.final: RecordingInfo | None = None
        self.handle: IO[str] | None = None


class Recorder:
    """Records one robot's feedback to a CSV file (core.md 10)."""

    def __init__(
        self,
        robot: RobotConfig,
        config: RecordingConfig,
        *,
        data_dir: Path,
        events: EventBus,
    ) -> None:
        self._robot_id = robot.id
        self._model = robot.model
        self._config = config
        self._dir = Path(data_dir) / "recordings" / robot.id
        self._events = events
        self._lock = threading.Lock()
        self._session: _Session | None = None
        # Set at the shutdown's first act without taking `_lock` (ruling 191(b)); read by `start`.
        self._refusing_starts = threading.Event()
        self._mark_interrupted()

    # ------------------------------------------------------------------ reader thread

    def offer(self, view: FeedbackView) -> None:
        """Hand one valid packet to the recorder. Never blocks and does no I/O."""
        session = self._session
        if session is None or not session.accepting:
            return
        if session.first_t_rx_ns is None:
            session.first_t_rx_ns = view.t_rx_ns
        if len(session.queue) >= QUEUE_CAPACITY:
            session.dropped_rows += 1
            return
        session.queue.append(view)

    # ------------------------------------------------------------------ control

    def refuse_starts(self) -> None:
        """Make ``start`` refuse with ``shutting_down`` (BOARD.md rulings 187(b), 191(b), 193(b)).
        The flag is set without waiting for ``_lock``, which ``start`` holds over its disk writes.
        ``start`` reads it under that lock when it begins and again just before it publishes, so a
        recording is either published before ``close`` at the shutdown's step 6 and stopped there
        (``close`` takes the same lock), or never started and its files removed. It does not mean
        that none is published after this call returns."""
        self._refusing_starts.set()

    def start(self, *, label: str | None = None) -> RecordingInfo:
        """Start a recording; raises ``RecordingError`` (``already_recording``, ``disk_low``,
        ``shutting_down``)."""
        if label is not None and _LABEL_PATTERN.fullmatch(label) is None:
            raise RecordingError(
                "invalid_request", "A label may use letters, digits, - and _ (1 to 32 characters)."
            )
        with self._lock:
            if self._refusing_starts.is_set():
                raise RecordingError("shutting_down", "The dashboard server is stopping.")
            if self._session is not None:
                raise RecordingError("already_recording", "A recording is already running.")
            self._dir.mkdir(parents=True, exist_ok=True)
            if self._free_mib() < self._config.min_free_mb:
                raise RecordingError(
                    "disk_low",
                    f"Less than {self._config.min_free_mb} MB of disk space is free, so "
                    "recording was not started.",
                )
            started = datetime.now(UTC)
            name, csv_path = self._free_name(started, label)
            session = _Session(name=name, csv_path=csv_path, label=label, started=started)
            try:
                handle = csv_path.open("x", encoding="utf-8", newline="\n")
            except OSError as exc:  # nothing of ours was made, so nothing is removed
                raise StorageError(f"could not create {csv_path.name}: {exc}", csv_path) from exc
            session.handle = handle
            try:
                handle.write(_HEADER + "\n")
                handle.flush()
                self._write_meta(session, status="recording", stop_reason=None, stopped=None)
            except OSError as exc:
                self._discard_unpublished(session)
                raise StorageError(f"could not create {csv_path.name}: {exc}", csv_path) from exc
            except BaseException:  # StorageError from the meta's write, or anything else
                self._discard_unpublished(session)
                raise
            if self._refusing_starts.is_set():
                # The shutdown began while the files were made: never publish (ruling 191(b)).
                self._discard_unpublished(session)
                raise RecordingError("shutting_down", "The dashboard server is stopping.")
            try:
                thread = threading.Thread(
                    target=self._writer_main,
                    args=(session,),
                    name=f"cr3-recorder-{self._robot_id}",
                    daemon=True,
                )
                session.thread = thread
                self._session = session
                thread.start()
            except BaseException:  # e.g. no thread can be started: nothing was published
                self._session = None
                self._discard_unpublished(session)
                raise
            info = self._info_of(session)
        self._publish("started", info)
        return info

    def stop(self, *, reason: str = "operator") -> RecordingInfo:
        """Stop the recording and return its final record; ``not_recording`` if none runs."""
        with self._lock:
            session = self._session
            if session is None:
                raise RecordingError("not_recording", "No recording is running.")
            if not session.stop_requested.is_set():
                session.stop_reason = reason
                session.stop_requested.set()
            thread = session.thread
        if thread is not None:
            thread.join(_JOIN_TIMEOUT_S)
        final = session.final
        if final is None:
            raise RecordingError("not_recording", "The recording did not finish in time.")
        return final

    def active(self) -> RecordingInfo | None:
        """The recording in progress, or ``None``."""
        session = self._session
        if session is None:
            return None
        return self._info_of(session)

    def list(self) -> tuple[RecordingInfo, ...]:
        """Every recording of this robot, newest first, including the active one."""
        active = self.active()
        found: dict[str, RecordingInfo] = {}
        if self._dir.is_dir():
            for meta_path in self._dir.glob("*.meta.json"):
                info = self._read_meta(meta_path)
                if info is not None:
                    found[info.name] = info
        if active is not None:
            found[active.name] = active
        return tuple(sorted(found.values(), key=lambda i: (i.started_utc, i.name), reverse=True))

    def delete(self, name: str) -> None:
        """Delete a finished recording (the CSV and its meta file)."""
        if _NAME_PATTERN.fullmatch(name) is None:
            raise RecordingError("not_found", "There is no recording with that name.")
        session = self._session
        if session is not None and session.name == name:
            raise RecordingError("already_recording", "That recording is still running.")
        csv_path = self._dir / name
        meta_path = csv_path.with_name(name[: -len(".csv")] + ".meta.json")
        if not csv_path.exists() and not meta_path.exists():
            raise RecordingError("not_found", "There is no recording with that name.")
        for path in (csv_path, meta_path):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                raise StorageError(f"could not delete {path.name}: {exc}", path) from exc

    def close(self) -> None:
        """Stop any recording with reason ``shutdown``."""
        with contextlib.suppress(RecordingError):
            self.stop(reason="shutdown")

    # ------------------------------------------------------------------ writer thread

    def _writer_main(self, session: _Session) -> None:
        reason: str | None = None
        handle = session.handle
        if handle is None:
            raise RuntimeError("the recording file was not opened")
        next_flush = time.perf_counter() + _FLUSH_PERIOD_S
        next_check = time.perf_counter() + _CHECK_PERIOD_S
        next_warn = time.perf_counter() + _WARN_PERIOD_S
        warned_dropped = 0
        try:
            while not session.stop_requested.is_set():
                if not self._write_batch(session, handle):
                    _sleep_unless_stopped(session.stop_requested, _WRITER_POLL_S)
                now = time.perf_counter()
                if now >= next_flush:
                    handle.flush()
                    next_flush = now + _FLUSH_PERIOD_S
                if now >= next_warn:
                    next_warn = now + _WARN_PERIOD_S
                    dropped = session.dropped_rows
                    if dropped != warned_dropped:
                        warned_dropped = dropped
                        self._publish("dropping", self._info_of(session), level="warning")
                if now >= next_check:
                    next_check = now + _CHECK_PERIOD_S
                    reason = self._check_limits(session)
                    if reason is not None:
                        break
            session.accepting = False
            while self._write_batch(session, handle):
                pass
        except Exception:  # noqa: BLE001 - any failure must end the recording, not the thread
            _log.exception("The recorder of %s failed.", self._robot_id)
            reason = "error"
        finally:
            session.accepting = False
            if reason is None:
                reason = session.stop_reason
            self._finalise(session, handle, reason)

    def _write_batch(self, session: _Session, handle: IO[str]) -> bool:
        """Write what is queued. Returns whether anything was written."""
        queue = session.queue
        first_t_rx_ns = session.first_t_rx_ns
        lines: list[str] = []
        first_seq = last_seq = None
        count = 0
        while count < 500:
            try:
                view = queue.popleft()
            except IndexError:
                break
            if first_t_rx_ns is None:  # cannot happen: offer sets it before queueing
                first_t_rx_ns = view.t_rx_ns
            lines.append(format_row(view, first_t_rx_ns))
            if first_seq is None:
                first_seq = view.packet_seq
            last_seq = view.packet_seq
            count += 1
        if not lines:
            return False
        handle.write("\n".join(lines) + "\n")
        session.rows += count
        if session.first_seq is None:
            session.first_seq = first_seq
        session.last_seq = last_seq
        return True

    def _check_limits(self, session: _Session) -> str | None:
        elapsed_s = (time.perf_counter_ns() - session.started_ns) / _NS_PER_S
        if elapsed_s >= self._config.max_duration_s:
            return "max_duration"
        if self._free_mib() < self._config.min_free_mb:
            return "disk_low"
        return None

    def _finalise(self, session: _Session, handle: IO[str], reason: str) -> None:
        stopped = datetime.now(UTC)
        failed = False
        try:
            handle.flush()
        except OSError:
            failed = True
        try:
            handle.close()
        except OSError as exc:
            failed = True
            _log.warning("The recording file %s could not be closed: %s", session.csv_path, exc)
        if failed and reason != "error":
            reason = "error"
        try:
            self._write_meta(session, status="complete", stop_reason=reason, stopped=stopped)
        except StorageError:
            _log.exception("The meta file of %s could not be written.", session.name)
        duration_s = (time.perf_counter_ns() - session.started_ns) / _NS_PER_S
        info = RecordingInfo(
            name=session.name,
            path=str(session.csv_path.resolve()),
            robot_id=self._robot_id,
            label=session.label,
            status="complete",
            stop_reason=reason,
            started_utc=session.started.strftime(_UTC_FORMAT),
            stopped_utc=stopped.strftime(_UTC_FORMAT),
            duration_s=duration_s,
            rows=session.rows,
            dropped_rows=session.dropped_rows,
            size_bytes=self._size_of(session.csv_path),
        )
        session.final = info
        with self._lock:
            if self._session is session:
                self._session = None
        self._publish("stopped", info, level="info" if reason != "error" else "warning")

    # ------------------------------------------------------------------ helpers

    def _publish(self, what: str, info: RecordingInfo, *, level: str = "info") -> None:
        messages = {
            "started": "Recording started.",
            "stopped": "Recording stopped.",
            "dropping": "The recording is dropping rows because the disk is too slow.",
            "interrupted": "A recording was interrupted by a restart.",
        }
        try:
            self._events.publish(
                kind="recording",
                message=messages[what],
                robot_id=self._robot_id,
                level=level,  # type: ignore[arg-type]
                data={"what": what, "recording": info.to_json()},
            )
        except Exception:  # noqa: BLE001 - an event problem never stops the recorder
            _log.exception("Could not publish a recording event.")

    def _free_mib(self) -> float:
        return shutil.disk_usage(self._dir).free / _MIB

    def _discard_unpublished(self, session: _Session) -> None:
        """Close the handle, then remove what a start that failed or was refused made. Under
        ``_lock``; no retry and no wait. The CSV goes first. If it cannot be removed the meta
        file stays (made whole if the failed start never wrote it): a CSV with its meta says
        ``recording`` and is listed ``interrupted`` at the next start-up, whereas a CSV without a
        meta file is listed by nothing. If the CSV went and the meta file cannot be removed, the
        CSV is made again with its header, since a meta file without its CSV is not a recording."""
        if session.handle is not None:
            with contextlib.suppress(OSError):
                session.handle.close()
            session.handle = None
        try:
            session.csv_path.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning(
                "Could not remove %s of a recording start that failed: %s", session.csv_path, exc
            )
            if not session.meta_path.exists():
                try:
                    self._write_meta(session, status="recording", stop_reason=None, stopped=None)
                except StorageError:
                    _log.warning("Could not list %s either.", session.csv_path.name)
            return
        try:
            session.meta_path.unlink(missing_ok=True)
        except OSError as exc:
            _log.warning(
                "Could not remove %s of a recording start that failed: %s", session.meta_path, exc
            )
            try:
                with session.csv_path.open("x", encoding="utf-8", newline="\n") as restored:
                    restored.write(_HEADER + "\n")
            except OSError:
                _log.warning("Could not restore %s.", session.csv_path.name)

    def _free_name(self, started: datetime, label: str | None) -> tuple[str, Path]:
        moment = started
        while True:
            stamp = moment.strftime(_STAMP_FORMAT)
            suffix = f"-{label}" if label else ""
            name = f"rec-{stamp}-{self._robot_id}{suffix}.csv"
            path = self._dir / name
            if not path.exists():
                return name, path
            moment += timedelta(seconds=1)

    def _write_meta(
        self, session: _Session, *, status: str, stop_reason: str | None, stopped: datetime | None
    ) -> None:
        complete = status != "recording"
        document = {
            "format_version": META_FORMAT_VERSION,
            "kind": "cr3-dashboard recording",
            "csv_format_version": CSV_FORMAT_VERSION,
            "name": session.name,
            "robot_id": self._robot_id,
            "model": self._model,
            "label": session.label,
            "server_version": backend.__version__,
            "started_utc": session.started.strftime(_UTC_FORMAT),
            "stopped_utc": stopped.strftime(_UTC_FORMAT) if stopped else None,
            "status": status,
            "stop_reason": stop_reason,
            "rows": session.rows if complete else None,
            "dropped_rows": session.dropped_rows,
            "first_packet_seq": session.first_seq if complete else None,
            "last_packet_seq": session.last_seq if complete else None,
            "columns": [{"name": name, "unit": unit} for name, unit in CSV_COLUMNS],
        }
        write_atomic(session.meta_path, _dump(document))

    @staticmethod
    def _size_of(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def _info_of(self, session: _Session) -> RecordingInfo:
        return RecordingInfo(
            name=session.name,
            path=str(session.csv_path.resolve()),
            robot_id=self._robot_id,
            label=session.label,
            status="recording",
            stop_reason=None,
            started_utc=session.started.strftime(_UTC_FORMAT),
            stopped_utc=None,
            duration_s=(time.perf_counter_ns() - session.started_ns) / _NS_PER_S,
            rows=session.rows,
            dropped_rows=session.dropped_rows,
            size_bytes=self._size_of(session.csv_path),
        )

    def _read_meta(self, meta_path: Path) -> RecordingInfo | None:
        try:
            document = json.loads(meta_path.read_text(encoding="utf-8"))
            name = str(document["name"])
            started_utc = str(document["started_utc"])
            stopped_utc = document.get("stopped_utc")
            duration_s: float | None = None
            if stopped_utc is not None:
                duration_s = (
                    datetime.strptime(stopped_utc, _UTC_FORMAT).replace(tzinfo=UTC)
                    - datetime.strptime(started_utc, _UTC_FORMAT).replace(tzinfo=UTC)
                ).total_seconds()
            csv_path = self._dir / name
            return RecordingInfo(
                name=name,
                path=str(csv_path.resolve()),
                robot_id=str(document["robot_id"]),
                label=document.get("label"),
                status=str(document["status"]),
                stop_reason=document.get("stop_reason"),
                started_utc=started_utc,
                stopped_utc=stopped_utc,
                duration_s=duration_s,
                rows=document.get("rows"),
                dropped_rows=int(document.get("dropped_rows", 0)),
                size_bytes=self._size_of(csv_path),
            )
        except OSError, ValueError, KeyError, TypeError:
            _log.warning("Skipping the unreadable recording meta file %s.", meta_path.name)
            return None

    def _mark_interrupted(self) -> None:
        """At start-up: a meta file still saying ``recording`` becomes ``interrupted``."""
        if not self._dir.is_dir():
            return
        for meta_path in sorted(self._dir.glob("*.meta.json")):
            try:
                document = json.loads(meta_path.read_text(encoding="utf-8"))
                if document.get("status") != "recording":
                    continue
                document["status"] = "interrupted"
                document["rows"] = None
                write_atomic(meta_path, _dump(document))
            except OSError, ValueError, StorageError:
                _log.warning("Could not mark %s as interrupted.", meta_path.name)
                continue
            info = self._read_meta(meta_path)
            if info is not None:
                self._publish("interrupted", info, level="warning")


def _dump(document: dict[str, Any]) -> bytes:
    return (json.dumps(document, indent=1, ensure_ascii=True) + "\n").encode("ascii")
