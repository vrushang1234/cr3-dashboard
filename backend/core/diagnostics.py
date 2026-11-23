"""Diagnostics export: one zip for the whole server (core.md 12).

``export_diagnostics`` runs on a worker thread of the web layer, never on a control thread. Each
member is collected on its own: one that fails is listed in ``manifest.json`` under ``errors``,
its traceback goes to ``internal_error.txt``, and the other members are still written. The zip is
built in memory and written with the atomic write of ``backend.core.storage``, so it appears only
under its final name.

The export is Python work of a second and more on a full day's logs and motion records, and it
shares the interpreter with the control threads. So it is done in pieces: an ``InterpreterPacer``
(``backend.core.pacing``) is called between lines, rows and events and gives the interpreter back
for a moment after each millisecond of work (BOARD.md ruling 160(c), T7.12c). A log line without
``client_id`` in it is copied as it is: the server wrote it in the form a redaction would write it
again.

Client ids are secrets (BOARD.md, rulings after the Phase 1 and 2 review, ruling 5): every key
ending in ``client_id`` in the events, the operations, the state snapshot and the server log is
written as null. Labels stay.
"""

from __future__ import annotations

import dataclasses
import enum
import io
import json
import platform
import re
import subprocess
import traceback
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import backend
from backend.core.pacing import InterpreterPacer
from backend.core.platform_support import interpreter_settings, process_priority
from backend.core.points import points_path
from backend.core.procstat import ProcessSampler
from backend.core.storage import write_atomic

if TYPE_CHECKING:
    from backend.core.registry import DeviceRegistry
    from backend.core.snapshot import RobotSnapshot

__all__ = [
    "DiagnosticsContext",
    "RawPacketRecord",
    "RobotDiagnostics",
    "RobotDiagnosticsRows",
    "Rows",
    "export_diagnostics",
]

_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"
_UTC_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_STATUS_BYTES: Final = slice(1008, 1040)
_NS_PER_MS: Final = 1_000_000
_EVENT_PAGE: Final = 1000
_GIT_TIMEOUT_S: Final = 3.0
_SCALARS: Final = frozenset({str, int, float, bool, type(None)})
_CLIENT_ID: Final = b"client_id"
# The log's own form (``backend.core.logs``): compact and ASCII.
_LOG_ENCODER: Final = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class RawPacketRecord:
    """One entry of the raw packet ring (core.md 4.3 step 5): the packet bytes and their times."""

    packet_seq: int
    t_rx_ns: int  # raw time.perf_counter_ns()
    lag_ms: float
    data: bytes  # the 1440 bytes as received


@dataclass(frozen=True, slots=True)
class RobotDiagnostics:
    """Copies of one robot's diagnostic rings (core.md 12), returned by ``diagnostics_view()``.

    Every ``*_ns`` value is a raw ``time.perf_counter_ns()`` reading; the exporter subtracts the
    server start. The mappings hold plain JSON values only.
    """

    exchanges: tuple[Mapping[str, Any], ...]  # oldest first; transcript keys plus origin and port
    state_history: tuple[Mapping[str, Any], ...]  # last 500: t_ns, from, to, reason
    feedback_ring: tuple[RawPacketRecord, ...]  # up to 250, oldest first
    timing: Mapping[str, Any]  # the timing statistics of core.md 13.3 since server start
    # M4 section 7.1: the last 20 changes of enable_status with packet bytes 1008-1039
    # (t_ns, packet_seq, robot_mode, enable_status, status_bytes_hex), oldest first.
    status_bytes: tuple[Mapping[str, Any], ...] = ()
    # M4 section 7.1: the last 200 finished operations (id, kind, origin, client_id, start_ns,
    # end_ns, outcome, code), oldest first.
    operations: tuple[Mapping[str, Any], ...] = ()
    # motion.md 18 (M5), present only for a robot whose motion capabilities are granted
    # (``motion_health`` None otherwise): the tick ring, the last 200 motion records, the motion
    # health record, and the kept plans without their samples plus the last refused plan.
    motion_tail: tuple[Mapping[str, Any], ...] = ()
    motion_records: tuple[Mapping[str, Any], ...] = ()
    motion_health: Mapping[str, Any] | None = None
    plans: tuple[Mapping[str, Any], ...] = ()
    # M6 section 8.3, present only for a robot with an end effector configured: the view, the
    # master index, the stale indices, the failure counts, whether Connect was pressed in this
    # run, the stored confirmation and the last 100 gripper exchanges with their durations.
    end_effector: Mapping[str, Any] | None = None


class Rows:
    """Rows made one at a time as they are iterated; iterable more than once (T7.12i).

    ``source`` returns what was copied by reference under a lock (or reads a file a line at a
    time) and ``make`` turns one entry into its plain mapping. The export writes each row and
    drops it before the next is made, so it keeps no thousands of new mappings alive: such
    survivors are what the collector traverses, and beside an export that kept them its young
    collections of 15,000 to 25,000 objects took 2.5 to 6.6 ms each, every one a stall of every
    thread.
    """

    __slots__ = ("_make", "_source")

    def __init__(
        self,
        source: Callable[[], Iterable[Any]],
        make: Callable[[Any], Mapping[str, Any]] = dict,
    ) -> None:
        self._source = source
        self._make = make

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        make = self._make
        for item in self._source():
            yield make(item)


@dataclass(frozen=True, slots=True)
class RobotDiagnosticsRows:
    """``RobotDiagnostics`` with its long fields as ``Rows``, returned by ``diagnostics_rows()``
    for the export; ``diagnostics_view()`` is this, materialised."""

    exchanges: Iterable[Mapping[str, Any]]
    state_history: Iterable[Mapping[str, Any]]
    feedback_ring: tuple[RawPacketRecord, ...]
    timing: Mapping[str, Any]
    status_bytes: Iterable[Mapping[str, Any]] = ()
    operations: Iterable[Mapping[str, Any]] = ()
    motion_tail: Iterable[Mapping[str, Any]] = ()
    motion_records: Iterable[Mapping[str, Any]] = ()
    motion_health: Mapping[str, Any] | None = None
    plans: tuple[Mapping[str, Any], ...] = ()
    end_effector: Mapping[str, Any] | None = None

    def materialised(self) -> RobotDiagnostics:
        """Every row made now, as tuples."""
        return RobotDiagnostics(
            exchanges=tuple(self.exchanges),
            state_history=tuple(self.state_history),
            feedback_ring=self.feedback_ring,
            timing=self.timing,
            status_bytes=tuple(self.status_bytes),
            operations=tuple(self.operations),
            motion_tail=tuple(self.motion_tail),
            motion_records=tuple(self.motion_records),
            motion_health=self.motion_health,
            plans=self.plans,
            end_effector=self.end_effector,
        )


@dataclass(frozen=True, slots=True)
class DiagnosticsContext:
    """What only the web layer knows, handed in as plain values (core.md 12)."""

    config: Mapping[str, Any]  # the validated configuration as JSON, as in use
    ui_build: Mapping[str, Any] | None  # the served build-info.json
    instance_id: str
    sim: bool
    descriptors: Mapping[str, Mapping[str, Any]]  # robot id -> RobotDescriptor as JSON
    server_start_ns: int  # time.perf_counter_ns() at server start
    robot_state_json: Callable[[RobotSnapshot], Mapping[str, Any]]  # snapshot -> API RobotState
    # The server's process figures as ``server/process.json`` (M7 12.2); None: one sample now.
    process_json: Callable[[], Mapping[str, Any]] | None = None


def _plain(value: Any) -> Any:
    """``json.dumps`` default for the records of ``backend.core``."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=str)
    if isinstance(value, tuple | list):
        return list(value)
    if isinstance(value, bytes | bytearray):
        return bytes(value).hex()
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime(_UTC_FORMAT)
    return str(value)


def _dumps(value: Any, *, indent: int | None = 1) -> str:
    return json.dumps(value, ensure_ascii=True, default=_plain, indent=indent)


def _no_pause() -> None:
    return None


def _jsonl(rows: Any, pace: Callable[[], None] = _no_pause) -> str:
    """One line per row; ``pace`` is called after each."""
    parts: list[str] = []
    for row in rows:
        parts.append(_dumps(row, indent=None) + "\n")
        pace()
    return "".join(parts)


def _redact(value: Any) -> Any:
    """``value`` with every mapping key ending in ``client_id`` set to None, at any depth."""
    kind = type(value)
    if kind in _SCALARS:
        return value
    if kind is dict or isinstance(value, Mapping):
        return {
            key: None if str(key).endswith("client_id") else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, tuple | list):
        return [_redact(item) for item in value]
    return value


def _redact_log(data: bytes, pace: Callable[[], None] = _no_pause) -> bytes:
    """A JSON-lines log with ``_redact`` applied to each line; a line that is not JSON is kept.

    A line without ``client_id`` in it has no key to blank, and the server wrote it in the form
    ``_LOG_ENCODER`` writes, so it is kept byte for byte without being parsed. The lines are
    taken one at a time (the log's line end is ``\\n``, ``core.md`` 11): splitting a 10 MB file in
    one call keeps the interpreter for about 8 ms.
    """
    lines: list[bytes] = []
    for line in io.BytesIO(data):
        pace()
        if _CLIENT_ID not in line:
            lines.append(line)
            continue
        try:
            record = json.loads(line)
        except ValueError:
            lines.append(line)
            continue
        text = _LOG_ENCODER.encode(_redact(record))
        lines.append(text.encode("ascii") + (b"\n" if line.endswith(b"\n") else b""))
    return b"".join(lines)


def _relative_ns(row: Mapping[str, Any], start_ns: int) -> dict[str, Any]:
    result = dict(row)
    for key, value in row.items():
        if key.endswith("_ns") and isinstance(value, int) and not isinstance(value, bool):
            result[key] = value - start_ns
    return result


def _git_commit(root: Path) -> str | None:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    text = done.stdout.strip()
    return text if done.returncode == 0 and len(text) >= 7 else None


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _latest_selftest(data_dir: Path) -> Any:
    files = sorted((data_dir / "selftest").glob("selftest-*.json"))
    return _read_json(files[-1]) if files else None


def _events(registry: DeviceRegistry, start_ns: int, pace: Callable[[], None] = _no_pause) -> str:
    def rows() -> Iterator[dict[str, Any]]:
        after = 0
        bus = registry.events
        while True:
            batch, _ = bus.since(after, limit=_EVENT_PAGE)
            if not batch:
                return
            for event in batch:
                yield {
                    "seq": event.seq,
                    "t_ms": (event.t_ns - start_ns) / _NS_PER_MS,
                    "utc": event.utc.astimezone(UTC).strftime(_UTC_FORMAT),
                    "robot_id": event.robot_id,
                    "level": event.level,
                    "kind": event.kind,
                    "message": event.message,
                    "data": _redact(event.data),
                }
            after = batch[-1].seq

    return _jsonl(rows(), pace)


def _robot_members(
    robot_id: str,
    registry: DeviceRegistry,
    data_dir: Path,
    context: DiagnosticsContext,
    emit: Callable[[str, Callable[[], str | bytes]], None],
    pace: Callable[[], None] = _no_pause,
) -> None:
    """Add the ``robots/<id>/`` members. Each is collected through ``emit`` on its own."""
    prefix = f"robots/{robot_id}/"
    start_ns = context.server_start_ns
    holder: dict[str, Any] = {}

    def snap() -> RobotSnapshot:
        if "snap" not in holder:
            holder["snap"] = registry.unit(robot_id).snapshot()
        return holder["snap"]

    def diag() -> RobotDiagnosticsRows:
        if "diag" not in holder:
            holder["diag"] = registry.unit(robot_id).diagnostics_rows()
        return holder["diag"]

    def descriptor() -> str:
        return _dumps(context.descriptors[robot_id])

    def snapshot_json() -> str:
        snapshot = snap()
        ring = diag().feedback_ring
        state = _redact(context.robot_state_json(snapshot))
        packet = snapshot.feedback.packet if snapshot.feedback is not None else None
        state["packet"] = _plain_packet(packet)
        state["status_bytes_hex"] = ring[-1].data[_STATUS_BYTES].hex() if ring else None
        return _dumps(state)

    def exchanges() -> str:
        return _jsonl((_relative_ns(row, start_ns) for row in diag().exchanges), pace)

    def history() -> str:
        return _jsonl((_relative_ns(row, start_ns) for row in diag().state_history), pace)

    def tail_bin() -> bytes:
        return b"".join(record.data for record in diag().feedback_ring)

    def tail_json() -> str:
        packets = [
            [record.packet_seq, record.t_rx_ns - start_ns, record.lag_ms]
            for record in diag().feedback_ring
        ]
        return _dumps({"format_version": 1, "packets": packets}, indent=None)

    def health() -> str:
        snapshot = snap()
        links = {
            link.port: link
            for link in (snapshot.dashboard, snapshot.feedback_link, snapshot.motion_link)
        }
        return _dumps({"health": snapshot.health, "links": links, "timing": diag().timing})

    def recordings() -> str:
        directory = data_dir / "recordings" / robot_id
        metas = []
        for path in sorted(directory.glob("*.meta.json")):
            metas.append(_read_json(path))
            pace()
        return _dumps(metas)

    def status_bytes() -> str:
        return _jsonl((_relative_ns(row, start_ns) for row in diag().status_bytes), pace)

    def operations() -> str:
        return _jsonl((_redact(_relative_ns(row, start_ns)) for row in diag().operations), pace)

    emit(prefix + "descriptor.json", descriptor)
    emit(prefix + "snapshot.json", snapshot_json)
    emit(prefix + "exchanges.jsonl", exchanges)
    emit(prefix + "state_history.jsonl", history)
    emit(prefix + "feedback_tail.bin", tail_bin)
    emit(prefix + "feedback_tail.json", tail_json)
    emit(prefix + "health.json", health)
    emit(prefix + "recordings.json", recordings)
    emit(prefix + "status_bytes.jsonl", status_bytes)
    emit(prefix + "operations.jsonl", operations)
    for path in _reset_check_files(data_dir, robot_id):
        emit(
            prefix + "reset-check/" + path.name, lambda path=path: path.read_text(encoding="utf-8")
        )
    try:
        has_end_effector = diag().end_effector is not None
    except Exception:  # noqa: BLE001 - the members above already report the failure
        has_end_effector = False
    if has_end_effector:

        def end_effector() -> str:
            data = dict(diag().end_effector or {})
            view = data.get("view")
            if isinstance(view, Mapping):
                data["view"] = _relative_ns(view, start_ns)
            return _dumps(data)

        emit(prefix + "end_effector.json", end_effector)
    try:
        has_motion = diag().motion_health is not None
    except Exception:  # noqa: BLE001 - the members above already report the failure
        has_motion = False
    if not has_motion:
        return

    def motion_tail() -> str:
        return _jsonl((_relative_ns(row, start_ns) for row in diag().motion_tail), pace)

    def motion_records() -> str:
        rows = diag().motion_records
        return _jsonl((_redact(_relative_ns(row, start_ns)) for row in rows), pace)

    def motion_health() -> str:
        return _dumps(_redact(diag().motion_health))

    def plans() -> str:
        return _jsonl((_redact(_relative_ns(row, start_ns)) for row in diag().plans), pace)

    emit(prefix + "motion_tail.jsonl", motion_tail)
    emit(prefix + "motion_records.jsonl", motion_records)
    emit(prefix + "motion_health.json", motion_health)
    emit(prefix + "plans.jsonl", plans)


def _reset_check_files(data_dir: Path, robot_id: str) -> list[Path]:
    """This robot's ``data/reset-check/<id>-<UTC time>.json`` files (tools.md 9), oldest first."""
    pattern = re.compile(re.escape(robot_id) + r"-\d{8}T\d{6}Z\.json")
    directory = data_dir / "reset-check"
    try:
        return sorted(
            path for path in directory.iterdir() if pattern.fullmatch(path.name) and path.is_file()
        )
    except OSError:
        return []


def _plain_packet(packet: Any) -> dict[str, Any] | None:
    """Every ``FeedbackPacket`` field by name."""
    if packet is None:
        return None
    return {f.name: getattr(packet, f.name) for f in dataclasses.fields(packet)}


def export_diagnostics(
    registry: DeviceRegistry,
    *,
    data_dir: Path,
    context: DiagnosticsContext,
    note: str | None,
) -> Path:
    """Write ``data/diagnostics/dashboard-<time>.zip`` and return its path."""
    data_dir = Path(data_dir)
    created = datetime.now(UTC)
    start_ns = context.server_start_ns
    contents: dict[str, str | bytes] = {}
    errors: list[dict[str, str]] = []
    tracebacks: list[str] = []
    pace = InterpreterPacer()

    def emit(name: str, produce: Callable[[], str | bytes]) -> None:
        try:
            contents[name] = produce()
        except Exception as exc:  # noqa: BLE001 - a failing member must not stop the export
            errors.append({"member": name, "error": f"{type(exc).__name__}: {exc}"})
            tracebacks.append(f"--- {name}\n{traceback.format_exc()}")

    def optional_log(name: str) -> None:
        path = data_dir / "logs" / name
        if path.is_file():
            emit(f"logs/{name}", lambda: _redact_log(path.read_bytes(), pace))

    robot_ids = tuple(registry.robot_ids)
    emit("config.json", lambda: _dumps(context.config))
    emit("phase_lock.json", lambda: _dumps(_phase_lock(data_dir)))
    emit("events.jsonl", lambda: _events(registry, start_ns, pace))
    emit("selftest.json", lambda: _dumps(_latest_selftest(data_dir)))
    emit("server/process.json", lambda: _dumps(_process_figures(context), indent=None))
    emit("points.json", lambda: _points_copy(data_dir, sim=context.sim))
    optional_log("server.jsonl")
    optional_log("server.jsonl.1")
    for robot_id in robot_ids:
        _robot_members(robot_id, registry, data_dir, context, emit, pace)

    git_commit = _git_commit(Path(__file__).resolve().parents[2])

    members = sorted(contents)
    if tracebacks:
        members.append("internal_error.txt")
    members.append("manifest.json")
    manifest = {
        "format_version": 1,
        "tool": {"name": "cr3-dashboard server", "version": backend.__version__},
        "created_utc": created.strftime(_UTC_FORMAT),
        "instance_id": context.instance_id,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "process_priority": process_priority(),
            "interpreter": interpreter_settings(),
        },
        "git_commit": git_commit,
        "ui_build": context.ui_build,
        "sim": context.sim,
        "note": note,
        "robots": list(robot_ids),
        "members": members,
        "errors": errors,
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _dumps(manifest).encode("ascii"))
        for name in sorted(contents):
            content = contents[name]
            archive.writestr(
                name, content if isinstance(content, bytes) else content.encode("ascii")
            )
        if tracebacks:
            archive.writestr("internal_error.txt", "\n".join(tracebacks).encode("utf-8"))

    directory = data_dir / "diagnostics"
    directory.mkdir(parents=True, exist_ok=True)
    moment = created
    while True:
        path = directory / f"dashboard-{moment.strftime(_STAMP_FORMAT)}.zip"
        if not path.exists():
            break
        moment += timedelta(seconds=1)
    write_atomic(path, buffer.getvalue())
    _announce(registry, path, created)
    return path


def _process_figures(context: DiagnosticsContext) -> Mapping[str, Any]:
    """The server's process figures: the sampler's ring, or, without one, a single sample."""
    if context.process_json is not None:
        return context.process_json()
    return ProcessSampler(start_ns=context.server_start_ns).document()


def _points_copy(data_dir: Path, *, sim: bool) -> bytes:
    """``points.json`` (M6 section 8.3): the points file in use, simulated or real, byte for
    byte, or ``null`` when there is none."""
    path = points_path(data_dir, simulated=sim)
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b"null"


def _phase_lock(data_dir: Path) -> Any:
    path = data_dir / "state" / "phase-lock.json"
    return _read_json(path) if path.exists() else None


def _announce(registry: DeviceRegistry, path: Path, created: datetime) -> None:
    registry.events.publish(
        kind="diagnostics",
        message="Diagnostics file written.",
        data={
            "file": {
                "name": path.name,
                "path": str(path.resolve()),
                "size_bytes": path.stat().st_size,
                "created_utc": created.strftime(_UTC_FORMAT),
            }
        },
    )
