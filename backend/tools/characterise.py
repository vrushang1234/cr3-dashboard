"""Turn a characterisation run into a motion calibration: ``python -m backend.tools.characterise``.

Specified in ``docs/architecture/motion.md`` sections 16 and 18 and
``docs/tasks/M5-phase3-motion.md`` 7.3. ``report`` reads the motion records of a diagnostics zip
and writes a calibration document beside it; ``apply`` stores that document as the robot's own
``data/state/motion-calibration/<robot_id>.json`` through
``backend.core.calibration.write_calibration``, the only writer of that file (BOARD.md ruling 62).
This tool never connects to any robot and sends nothing to one. It only reads a zip and writes
files.

Record layout assumed (the specification names only some of the fields): one JSON object per
line of ``robots/<id>/motion_records.jsonl``, with ``kind``, ``joint`` (1 to 6), ``direction``
(1 or -1), ``speed_fraction``, ``end_reason``, ``cruise_s`` and the fields of ``motion.md`` 16.
A joint, direction or fraction may also sit in a nested ``request`` mapping. Since ruling 94 a
record also carries ``recorded_utc``, ``host``, ``simulated``, ``server_instance_id``,
``joint_speed_cap_deg_s``, ``tool_reach_mm`` and ``payload``; ``report`` uses only the records
that the real robot produced in one deliberate session (``_select``). The document records the
payload and the tool reach of those records beside their cap (BOARD.md ruling 117(c)), and
``apply`` refuses a document whose setup is missing or is not the configuration's.
"""

import argparse
import json
import math
import sys
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from backend.core.calibration import (
    calibration_path,
    configured_setup,
    measured_setup,
    setup_matches,
    setup_problem,
    setup_words,
    write_calibration,
)
from backend.core.config import Config, RobotConfig, load_config, resolve_data_dir
from backend.core.errors import ConfigError, StorageError
from backend.session.instance_lock import InstanceLocks
from backend.tools._common import (
    EXIT_CONFIG,
    EXIT_FAILED,
    EXIT_OK,
    EXIT_RUNNING,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    guard,
    running_message,
    say,
)
from backend.tools._robots import find_robot

__all__ = ["calibration_path", "derive_values", "main"]

FORMAT_VERSION: Final = 1
FRACTIONS: Final[tuple[float, ...]] = (0.05, 0.25, 0.5, 1.0)
JOINTS: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6)
DIRECTIONS: Final[tuple[int, ...]] = (1, -1)
MIN_CRUISE_S: Final = 1.0
_FRACTION_TOL: Final = 1e-6
_HEARTBEAT_ALLOWED_TRAVEL_DEG: Final = 8.0
_DEFAULT_JOINT_CAP_DEG_S: Final = 36.0
_RECORDS_MEMBER: Final = "motion_records.jsonl"
_SETUP_KEYS: Final = ("joint_speed_cap_deg_s", "tool_reach_mm", "payload")
_NEW_KEYS: Final = ("host", "simulated", "server_instance_id", *_SETUP_KEYS)
_SPEED_TOL_DEG_S: Final = 1e-6

_TRACK_BOUNDS: Final = (0.05, 0.40)
_SETTLE_BOUNDS: Final = (0.5, 2.0)
_HEARTBEAT_BOUNDS: Final = (200.0, 300.0)
_MEASURED_KEYS: Final = ("tau_s", "settle_s", "d_cap_deg", "v_cap_deg_s")
_VALUE_KEYS: Final = (
    "TRACK_LAG_S",
    "GUARD_LAG_S",
    "SETTLE_TIMEOUT_S",
    "STOP_PLANNED_TIMEOUT_S",
    "HEARTBEAT_TIMEOUT_MS",
)
_REQUIRED_NUMBERS: Final = ("lag_s", "stop_time_s", "stop_distance_deg", "settle_time_s")

Cell = tuple[int, int, float]  # (joint, direction, fraction)


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def _derive(
    *, tau_s: float, settle_s: float, d_cap_deg: float, v_cap_deg_s: float
) -> tuple[dict[str, float], dict[str, float]]:
    """The derived parameters of ``motion.md`` 16, each clamped, and the raw values of those
    that the clamp changed."""
    raw_heartbeat = 1000.0 * (_HEARTBEAT_ALLOWED_TRAVEL_DEG - d_cap_deg) / v_cap_deg_s
    track = _clamp(2.0 * tau_s, *_TRACK_BOUNDS)
    guard_lag = _clamp(3.0 * tau_s, track + 0.05, 0.50)
    settle = _clamp(2.0 * settle_s, *_SETTLE_BOUNDS)
    stop_planned = _clamp(0.5 + settle, 1.0, 2.5)
    heartbeat = _clamp(raw_heartbeat, *_HEARTBEAT_BOUNDS)
    values = {
        "TRACK_LAG_S": track,
        "GUARD_LAG_S": guard_lag,
        "SETTLE_TIMEOUT_S": settle,
        "STOP_PLANNED_TIMEOUT_S": stop_planned,
        "HEARTBEAT_TIMEOUT_MS": heartbeat,
    }
    raw = {
        "TRACK_LAG_S": 2.0 * tau_s,
        "GUARD_LAG_S": 3.0 * tau_s,
        "SETTLE_TIMEOUT_S": 2.0 * settle_s,
        "STOP_PLANNED_TIMEOUT_S": 0.5 + settle,
        "HEARTBEAT_TIMEOUT_MS": raw_heartbeat,
    }
    return values, {name: raw[name] for name in _VALUE_KEYS if abs(raw[name] - values[name]) > 1e-9}


def derive_values(
    *, tau_s: float, settle_s: float, d_cap_deg: float, v_cap_deg_s: float
) -> dict[str, float]:
    """The derived parameters of ``motion.md`` 16, each clamped to its bounds."""
    return _derive(tau_s=tau_s, settle_s=settle_s, d_cap_deg=d_cap_deg, v_cap_deg_s=v_cap_deg_s)[0]


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _field(record: Mapping[str, Any], name: str) -> Any:
    if name in record:
        return record[name]
    request = record.get("request")
    if isinstance(request, Mapping):
        return request.get(name)
    return None


def _cell_of(record: Mapping[str, Any]) -> Cell | None:
    joint = _field(record, "joint")
    direction = _field(record, "direction")
    fraction = _number(_field(record, "speed_fraction"))
    if isinstance(joint, bool) or joint not in JOINTS or fraction is None:
        return None
    if isinstance(direction, bool) or direction not in DIRECTIONS:
        return None
    for wanted in FRACTIONS:
        if abs(fraction - wanted) <= _FRACTION_TOL:
            return int(joint), int(direction), wanted
    return None


def _usable(record: Mapping[str, Any]) -> tuple[Cell, dict[str, float]] | None:
    """The cell of a record and its numbers, if it is a released joint jog with all its values."""
    if record.get("kind") != "joint_jog" or record.get("end_reason") != "released":
        return None
    cell = _cell_of(record)
    if cell is None:
        return None
    cruise = _number(record.get("cruise_s"))
    if cruise is None or cruise < MIN_CRUISE_S:
        return None
    numbers: dict[str, float] = {}
    for name in _REQUIRED_NUMBERS:
        number = _number(record.get(name))
        if number is None:
            return None
        numbers[name] = number
    return cell, numbers


def _cell_name(cell: Cell) -> str:
    joint, direction, fraction = cell
    return f"J{joint} {'+' if direction > 0 else '-'} at {fraction:g}"


def _read_records(zip_path: Path, robot_id: str) -> list[Mapping[str, Any]] | str:
    member = f"robots/{robot_id}/{_RECORDS_MEMBER}"
    try:
        with zipfile.ZipFile(zip_path) as archive:
            if member not in set(archive.namelist()):
                return f"{zip_path.name} has no {member}."
            text = archive.read(member).decode("utf-8", errors="replace")
    except (OSError, zipfile.BadZipFile) as exc:
        return f"{zip_path} cannot be read as a diagnostics zip: {exc}."
    records: list[Mapping[str, Any]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(row, dict):
            records.append(row)
    return records


def _time(value: Any) -> datetime | None:
    """A UTC time written as ISO 8601 (``Z`` or an offset; no offset means UTC), else None."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _since(text: str) -> datetime:
    moment = _time(text)
    if moment is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a UTC time such as 2026-01-31T14:05:00Z")
    return moment


def _same(first: Any, second: Any) -> bool:
    first_number, second_number = _number(first), _number(second)
    if first_number is not None and second_number is not None:
        return math.isclose(first_number, second_number, rel_tol=1e-9, abs_tol=1e-9)
    return bool(first == second)


def _setup(record: Mapping[str, Any]) -> tuple[Any, ...]:
    """The cap, reach and payload in force when a record was made."""
    return tuple(record.get(name) for name in _SETUP_KEYS)


@dataclass(slots=True)
class _Selection:
    """The records a calibration is made from, and an account of those left out."""

    records: list[Mapping[str, Any]] = field(default_factory=list)
    left_out: dict[str, int] = field(default_factory=dict)
    run: str | None = None
    first_utc: str | None = None
    last_utc: str | None = None
    v_cap_deg_s: float | None = None
    since: datetime | None = None

    def drop(self, reason: str) -> None:
        self.left_out[reason] = self.left_out.get(reason, 0) + 1


_Dated = tuple[datetime | None, Mapping[str, Any]]


def _select(
    records: Sequence[Mapping[str, Any]], *, host: str | None, since: datetime | None
) -> _Selection:
    """Keep only the records of one deliberate session of the real robot (ruling 94).

    A record is left out when it lacks the fields of ruling 94(a), was simulated, was made at
    another host than ``host``, was ended by the core already (``superseded_by_core``), is of an
    aborted motion, or has a ``fault`` (also when it ended ``released``).
    Of those that remain, only the records with the cap, reach and payload of the newest one are
    kept; then, by default, only those of the newest server run, or with ``since`` every one
    made at or after it.
    """
    result = _Selection(since=since)
    base: list[_Dated] = []
    for record in records:
        if any(record.get(key) is None for key in _NEW_KEYS) or not isinstance(
            record.get("simulated"), bool
        ):
            result.drop(
                "without the fields that name the robot, run and setup (an older record format)"
            )
        elif record["simulated"]:
            result.drop("made on the simulator")
        elif record["host"] != host:
            result.drop("made at another host than the configuration's")
        elif record.get("superseded_by_core") is True:
            result.drop("that the core had already ended (the loop's late record)")
        elif record.get("end_reason") == "aborted" or record.get("aborted") is True:
            result.drop("of an aborted motion")
        elif record.get("fault") is not None:
            result.drop("that ended in a fault")
        else:
            base.append((_time(record.get("recorded_utc")), record))
    if not base:
        return result
    # The file is appended in order: the newest run is that of the LAST record that remains, not
    # of the one with the latest clock time (the clock may have been set back).
    newest_record = base[-1][1]
    setup = _setup(newest_record)
    same: list[_Dated] = []
    for dated in base:
        if all(_same(a, b) for a, b in zip(_setup(dated[1]), setup, strict=True)):
            same.append(dated)
        else:
            result.drop("made with another joint speed cap, tool reach or payload than the newest")
    chosen: list[Mapping[str, Any]] = []
    if since is None:
        run = newest_record["server_instance_id"]
        for _, record in same:
            if record["server_instance_id"] == run:
                chosen.append(record)
            else:
                result.drop("of an older server run")
    else:
        for moment, record in same:
            if moment is not None and moment >= since:
                chosen.append(record)
            else:
                result.drop("made before --since, or without a usable time")
    result.records = chosen
    if chosen:
        result.run = ", ".join(sorted({str(record["server_instance_id"]) for record in chosen}))
        stamps = sorted(str(record.get("recorded_utc")) for record in chosen)
        result.first_utc, result.last_utc = stamps[0], stamps[-1]
        result.v_cap_deg_s = _number(newest_record.get("joint_speed_cap_deg_s"))
    return result


def _print_account(selection: _Selection, total: int) -> None:
    """Say which records were used and how many were left out, and why."""
    if selection.records:
        what = (
            f"every record made at or after {selection.since:%Y-%m-%dT%H:%M:%SZ}"
            if selection.since is not None
            else "the newest server run that has any"
        )
        say(
            f"Used: {len(selection.records)} of {total} records, {what} (server run(s) "
            f"{selection.run}, {selection.first_utc} to {selection.last_utc})."
        )
    else:
        say(f"Used: none of the {total} records.")
    for reason, count in selection.left_out.items():
        say(f"Left out: {count} {'record' if count == 1 else 'records'} {reason}.")


def _analyse(
    records: Sequence[Mapping[str, Any]],
) -> tuple[dict[Cell, list[dict[str, float]]], list[Cell]]:
    covered: dict[Cell, list[dict[str, float]]] = {}
    for record in records:
        usable = _usable(record)
        if usable is not None:
            covered.setdefault(usable[0], []).append(usable[1])
    missing = [
        (joint, direction, fraction)
        for joint in JOINTS
        for direction in DIRECTIONS
        for fraction in FRACTIONS
        if (joint, direction, fraction) not in covered
    ]
    return covered, missing


def _measured(
    covered: Mapping[Cell, Sequence[Mapping[str, float]]], v_cap_deg_s: float
) -> dict[str, float] | None:
    rows = [row for cell_rows in covered.values() for row in cell_rows]
    if not rows:
        return None
    full = [row for cell, cell_rows in covered.items() if cell[2] == 1.0 for row in cell_rows]
    return {
        "tau_s": max(row["lag_s"] for row in rows),
        "settle_s": max(row["settle_time_s"] for row in rows),
        "d_cap_deg": max((row["stop_distance_deg"] for row in full), default=0.0),
        "v_cap_deg_s": v_cap_deg_s,
    }


def _print_table(covered: Mapping[Cell, Sequence[Mapping[str, float]]]) -> None:
    say("Joint Dir Fraction Runs lag_s  stop_time_s stop_dist_deg settle_time_s")
    for joint in JOINTS:
        for direction in DIRECTIONS:
            for fraction in FRACTIONS:
                rows = covered.get((joint, direction, fraction), [])
                sign = "+" if direction > 0 else "-"
                label = f"J{joint}    {sign}   {fraction:<8g} {len(rows):<4}"
                if not rows:
                    say(f"{label} missing")
                    continue
                say(
                    f"{label} {max(r['lag_s'] for r in rows):<6.3f} "
                    f"{max(r['stop_time_s'] for r in rows):<11.3f} "
                    f"{max(r['stop_distance_deg'] for r in rows):<13.2f} "
                    f"{max(r['settle_time_s'] for r in rows):.3f}"
                )


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_config(path: Path | None) -> tuple[Config, Path] | None:
    config_path = path if path is not None else REPOSITORY_ROOT / "config.yaml"
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        for problem in exc.problems:
            say(problem)
        return None
    return config, resolve_data_dir(config, REPOSITORY_ROOT)


def _setup_of(record: Mapping[str, Any]) -> dict[str, Any]:
    """The payload and tool reach of a selected record, as the document records them."""
    setup = {"payload": record.get("payload"), "tool_reach_mm": record.get("tool_reach_mm")}
    found = measured_setup(setup)
    if found is None:
        return setup  # copied as found; apply and the loader refuse it
    return {
        "payload": {"mass_kg": found.mass_kg, "center_mm": list(found.center_mm)},
        "tool_reach_mm": found.tool_reach_mm,
    }


def _report(options: argparse.Namespace) -> int:
    zip_path: Path = options.zip
    records = _read_records(zip_path, options.robot)
    if isinstance(records, str):
        say(records)
        return EXIT_FAILED
    loaded = _load_config(options.config)
    robot = find_robot(loaded[0], options.robot) if loaded is not None else None
    selection = _select(
        records, host=robot.address.host if robot is not None else None, since=options.since
    )
    configured_cap = (
        loaded[0].limits.joint_speed_cap_deg_s if loaded is not None else _DEFAULT_JOINT_CAP_DEG_S
    )
    # The arm was measured at the cap of the records, which may be lower than the configured one.
    v_cap = selection.v_cap_deg_s if selection.v_cap_deg_s is not None else configured_cap
    covered, missing = _analyse(selection.records)
    say(f"Characterisation of robot {options.robot} from {zip_path.name}: {len(records)} records.")
    _print_account(selection, len(records))
    _print_table(covered)
    complete = not missing
    if complete:
        say(f"Coverage: complete, all {len(JOINTS) * len(DIRECTIONS) * len(FRACTIONS)} cells.")
    else:
        say(f"Coverage: INCOMPLETE, {len(missing)} cell(s) have no usable record:")
        for cell in missing:
            say(
                f"  {_cell_name(cell)}: needs a released joint jog with at least "
                f"{MIN_CRUISE_S:g} s at cruise."
            )
    measured: dict[str, Any] | None = _measured(covered, v_cap)
    values: dict[str, float] | None = None
    if measured is not None:
        values, clamped = _derive(**measured)
        say(
            f"Measured: tau {measured['tau_s']:.3f} s, settle {measured['settle_s']:.3f} s, "
            f"stop distance at full speed {measured['d_cap_deg']:.2f} deg, "
            f"joint cap {v_cap:g} deg/s."
        )
        say("Derived values (clamped to their bounds):")
        for name in _VALUE_KEYS:
            say(f"  {name} = {values[name]:.3f}")
        if clamped:
            say(
                "Clamped: "
                + ", ".join(
                    f"{name} ({clamped[name]:.3f} -> {values[name]:.3f})" for name in clamped
                )
                + "."
            )
        if (
            "HEARTBEAT_TIMEOUT_MS" in clamped
            and clamped["HEARTBEAT_TIMEOUT_MS"] < values["HEARTBEAT_TIMEOUT_MS"]
        ):
            travel = (
                measured["d_cap_deg"]
                + measured["v_cap_deg_s"] * values["HEARTBEAT_TIMEOUT_MS"] / 1000.0
            )
            say(
                f"The {_HEARTBEAT_ALLOWED_TRAVEL_DEG:g}-degree rule cannot be met at this cap: "
                f"with the shortest heartbeat timeout the arm can travel {travel:.1f} deg."
            )
        if v_cap < configured_cap - _SPEED_TOL_DEG_S:
            say(
                f"The records were measured at {v_cap:g} deg/s, below the configured cap of "
                f"{configured_cap:g} deg/s: apply will refuse this document."
            )
        # Ruling 117(c): every selected record has the same setup (_select); the newest one's is
        # recorded. The derivation above used the four measured numbers only.
        measured.update(_setup_of(selection.records[-1]))
        setup = measured_setup(measured)
        if setup is None:
            say("Setup: the records do not give a usable payload and tool reach.")
        else:
            say(f"Setup: {setup_words(setup, joiner=',')}.")
        if robot is not None and (
            setup is None or not setup_matches(setup, configured_setup(robot))
        ):
            say(
                "The records were made with another payload or tool reach than the configuration "
                "has: apply will refuse this document."
            )
    if loaded is None:
        say("config.yaml could not be used, so no calibration document was written.")
        say("Give --config PATH or fix config.yaml, then run report again.")
        return EXIT_CONFIG
    if robot is None:
        say(f'There is no robot "{options.robot}" in the configuration; no document written.')
        return EXIT_FAILED
    if measured is None or values is None:
        say("No usable record at all; no calibration document was written.")
        return EXIT_FAILED
    document: dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "robot_id": robot.id,
        "host": robot.address.host,
        "created_utc": _utc_now(),
        "source_zip": zip_path.name,
        "coverage": {"complete": complete, "missing": [list(cell) for cell in missing]},
        "measured": measured,
        "values": values,
    }
    target = zip_path.with_name(f"{zip_path.stem}.motion-calibration.json")
    try:
        target.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
    except OSError as exc:
        say(f"The calibration document could not be written: {exc}.")
        return EXIT_FAILED
    say(f"Calibration document written: {target}")
    if complete:
        say(
            f"To use it, stop the dashboard and run: characterise apply {target} --robot {robot.id}"
        )
        return EXIT_OK
    say("It cannot be applied: repeat the missing jogs, save diagnostics and run report again.")
    return EXIT_FAILED


def _validate_document(
    document: Any, robot: RobotConfig, *, joint_speed_cap_deg_s: float, file_name: str
) -> str | None:
    """None when ``document`` (the file ``file_name``) may be applied to ``robot``, else the
    reason it may not."""
    if not isinstance(document, dict) or document.get("format_version") != FORMAT_VERSION:
        return "The file is not a motion calibration of format version 1."
    if document.get("robot_id") != robot.id or document.get("host") != robot.address.host:
        return (
            f"The file is for robot {document.get('robot_id')!r} at {document.get('host')!r}, "
            f"not {robot.id} at {robot.address.host}."
        )
    coverage = document.get("coverage")
    if not isinstance(coverage, dict) or coverage.get("complete") is not True:
        return "The file's coverage is incomplete. Repeat the missing jogs and run report again."
    measured = document.get("measured")
    values = document.get("values")
    if not isinstance(measured, dict) or not isinstance(values, dict):
        return "The file has no measured or derived values."
    taken = [_number(measured.get(key)) for key in _MEASURED_KEYS]
    derived = [_number(values.get(key)) for key in _VALUE_KEYS]
    if any(number is None for number in (*taken, *derived)):
        return "The file has a missing or non-numeric value."
    tau, settle, d_cap, v_cap = (number or 0.0 for number in taken)
    if v_cap <= 0.0 or tau < 0.0 or settle < 0.0 or d_cap < 0.0:
        return "The file has an out-of-range measurement."
    if v_cap < joint_speed_cap_deg_s - _SPEED_TOL_DEG_S:
        return (
            f"The file was measured at a joint speed cap of {v_cap:g} deg/s, below the configured "
            f"{joint_speed_cap_deg_s:g} deg/s: the arm was not measured at the speed now allowed. "
            "Measure again at the configured cap."
        )
    # Ruling 117(c): the payload and the tool reach it was measured with must be the configured.
    setup = setup_problem(file_name, measured, robot)
    if setup is not None:
        return setup
    expected = derive_values(tau_s=tau, settle_s=settle, d_cap_deg=d_cap, v_cap_deg_s=v_cap)
    for key, number in zip(_VALUE_KEYS, derived, strict=True):
        if abs(expected[key] - (number or 0.0)) > 1e-6:
            return f"{key} is outside its bounds or does not follow from the measurements."
    return None


def _apply(options: argparse.Namespace) -> int:
    loaded = _load_config(options.config)
    if loaded is None:
        say("Fix config.yaml (or run scripts\\setup.bat), then try again.")
        return EXIT_CONFIG
    config, data_dir = loaded
    robot = find_robot(config, options.robot)
    if robot is None:
        say(f'There is no robot "{options.robot}" in config.yaml.')
        return EXIT_FAILED
    try:
        document = json.loads(Path(options.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        say(f"{options.file} cannot be read as a calibration document: {exc}.")
        return EXIT_FAILED
    problem = _validate_document(
        document,
        robot,
        joint_speed_cap_deg_s=config.limits.joint_speed_cap_deg_s,
        file_name=Path(options.file).name,
    )
    if problem is not None:
        say(problem)
        say("Nothing was changed.")
        return EXIT_FAILED
    # The checkout lock and the robot lock keep a server from starting while this runs, and
    # refuse to run while one is running (the same two locks the server takes).
    locks = InstanceLocks(data_dir, need_robot_lock=True)
    holder = locks.acquire()
    if holder is not None:
        say(running_message(holder))
        say("Stop the dashboard first. The change takes effect when it is started again.")
        return EXIT_RUNNING
    try:
        return _confirm_and_store(robot, data_dir, document)
    finally:
        locks.release()


def _confirm_and_store(robot: RobotConfig, data_dir: Path, document: Mapping[str, Any]) -> int:
    """Ask for the confirmation and store the document. The locks are held."""
    if not sys.stdin.isatty():
        say("This command must be typed at the PC.")
        return EXIT_FAILED
    say(f"Robot {robot.id} at {robot.address.host}")
    say("This replaces the provisional thresholds with the values measured on this robot:")
    for name in _VALUE_KEYS:
        say(f"  {name} = {float(document['values'][name]):.3f}")
    setup = measured_setup(document["measured"])
    if setup is not None:  # always so after _validate_document
        say(f"  Measured with {setup_words(setup)}.")
    say("The dashboard reads them the next time it is started. This tool does not touch the robot.")
    confirmation = f"{robot.id} calibration"
    say(f'Type "{confirmation}" to confirm:')
    sys.stdout.flush()
    if sys.stdin.readline().rstrip("\r\n") != confirmation:
        say("Not confirmed. Nothing was changed.")
        return EXIT_FAILED
    stored = {**document, "applied_utc": _utc_now()}
    try:
        target, backup = write_calibration(data_dir, stored)
    except (StorageError, OSError, ValueError) as exc:
        say(f"The calibration could not be written: {exc}. Nothing was changed.")
        return EXIT_FAILED
    if backup is not None:
        say(f"The previous calibration is kept at {backup}.")
    say(f"Calibration for {robot.id} stored at {target}. Start the dashboard to use it.")
    return EXIT_OK


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.characterise",
        description="Turn the motion records of a diagnostics zip into a motion calibration.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="check coverage, print the table, write a document")
    report.add_argument("zip", type=Path, metavar="ZIP")
    report.add_argument("--robot", required=True, metavar="ID")
    report.add_argument("--config", type=Path, default=None, metavar="PATH")
    report.add_argument(
        "--since",
        type=_since,
        default=None,
        metavar="UTC_TIME",
        help="use every usable record made at or after this time (default: the newest server run)",
    )
    apply = commands.add_parser("apply", help="store a calibration document for the server")
    apply.add_argument("file", type=Path, metavar="FILE")
    apply.add_argument("--robot", required=True, metavar="ID")
    apply.add_argument("--config", type=Path, default=None, metavar="PATH")
    return parser


def _characterise(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    if options.command == "report":
        return _report(options)
    return _apply(options)


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the characterisation tool and return its exit code (``tools.md`` 1)."""
    del run
    return guard("characterise", lambda: _characterise(argv))


if __name__ == "__main__":
    raise SystemExit(main())
