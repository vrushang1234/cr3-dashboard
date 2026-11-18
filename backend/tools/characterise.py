"""Turn a characterisation run into a motion calibration: ``python -m backend.tools.characterise``.

Specified in ``docs/architecture/motion.md`` sections 16 and 18 and
``docs/tasks/M5-phase3-motion.md`` 7.3. ``report`` reads the motion records of a diagnostics zip
and writes a calibration document beside it; ``apply`` stores that document as
``data/state/motion-calibration.json``. This tool never connects to any robot and sends nothing
to one. It only reads a zip and writes files.

Record layout assumed (the specification names only some of the fields): one JSON object per
line of ``robots/<id>/motion_records.jsonl``, with ``kind``, ``joint`` (1 to 6), ``direction``
(1 or -1), ``speed_fraction``, ``end_reason``, ``cruise_s`` and the fields of ``motion.md`` 16.
A joint, direction or fraction may also sit in a nested ``request`` mapping.
"""

import argparse
import json
import math
import sys
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from backend.core.config import Config, RobotConfig, load_config, resolve_data_dir
from backend.core.errors import ConfigError, StorageError
from backend.core.storage import write_versioned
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
    server_running,
)

__all__ = ["calibration_path", "derive_values", "main"]

FORMAT_VERSION: Final = 1
CALIBRATION_KIND: Final = "motion-calibration"
FRACTIONS: Final[tuple[float, ...]] = (0.05, 0.25, 0.5, 1.0)
JOINTS: Final[tuple[int, ...]] = (1, 2, 3, 4, 5, 6)
DIRECTIONS: Final[tuple[int, ...]] = (1, -1)
MIN_CRUISE_S: Final = 1.0
_FRACTION_TOL: Final = 1e-6
_HEARTBEAT_ALLOWED_TRAVEL_DEG: Final = 8.0
_DEFAULT_JOINT_CAP_DEG_S: Final = 36.0
_RECORDS_MEMBER: Final = "motion_records.jsonl"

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


def calibration_path(data_dir: Path) -> Path:
    """``<data dir>/state/motion-calibration.json``."""
    return Path(data_dir) / "state" / "motion-calibration.json"


def _clamp(value: float, lower: float, upper: float) -> float:
    return min(max(value, lower), upper)


def derive_values(
    *, tau_s: float, settle_s: float, d_cap_deg: float, v_cap_deg_s: float
) -> dict[str, float]:
    """The derived parameters of ``motion.md`` 16, each clamped to its bounds."""
    track = _clamp(2.0 * tau_s, *_TRACK_BOUNDS)
    guard_lag = _clamp(3.0 * tau_s, track + 0.05, 0.50)
    settle = _clamp(2.0 * settle_s, *_SETTLE_BOUNDS)
    stop_planned = _clamp(0.5 + settle, 1.0, 2.5)
    heartbeat = _clamp(
        1000.0 * (_HEARTBEAT_ALLOWED_TRAVEL_DEG - d_cap_deg) / v_cap_deg_s, *_HEARTBEAT_BOUNDS
    )
    return {
        "TRACK_LAG_S": track,
        "GUARD_LAG_S": guard_lag,
        "SETTLE_TIMEOUT_S": settle,
        "STOP_PLANNED_TIMEOUT_S": stop_planned,
        "HEARTBEAT_TIMEOUT_MS": heartbeat,
    }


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


def _find_robot(config: Config, robot_id: str) -> RobotConfig | None:
    for robot in config.robots:
        if robot.id == robot_id:
            return robot
    return None


def _report(options: argparse.Namespace) -> int:
    zip_path: Path = options.zip
    records = _read_records(zip_path, options.robot)
    if isinstance(records, str):
        say(records)
        return EXIT_FAILED
    loaded = _load_config(options.config)
    robot = _find_robot(loaded[0], options.robot) if loaded is not None else None
    v_cap = (
        loaded[0].limits.joint_speed_cap_deg_s if loaded is not None else _DEFAULT_JOINT_CAP_DEG_S
    )
    covered, missing = _analyse(records)
    say(f"Characterisation of robot {options.robot} from {zip_path.name}: {len(records)} records.")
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
    measured = _measured(covered, v_cap)
    values: dict[str, float] | None = None
    if measured is not None:
        values = derive_values(**measured)
        say(
            f"Measured: tau {measured['tau_s']:.3f} s, settle {measured['settle_s']:.3f} s, "
            f"stop distance at full speed {measured['d_cap_deg']:.2f} deg, "
            f"joint cap {v_cap:g} deg/s."
        )
        say("Derived values (clamped to their bounds):")
        for name in _VALUE_KEYS:
            say(f"  {name} = {values[name]:.3f}")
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


def _validate_document(document: Any, robot: RobotConfig) -> str | None:
    """None when ``document`` may be applied to ``robot``, else the reason it may not."""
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
    robot = _find_robot(config, options.robot)
    if robot is None:
        say(f'There is no robot "{options.robot}" in config.yaml.')
        return EXIT_FAILED
    try:
        document = json.loads(Path(options.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        say(f"{options.file} cannot be read as a calibration document: {exc}.")
        return EXIT_FAILED
    problem = _validate_document(document, robot)
    if problem is not None:
        say(problem)
        say("Nothing was changed.")
        return EXIT_FAILED
    info = server_running(data_dir)
    if info is not None:
        say(running_message(info))
        say("Stop the dashboard first. The change takes effect when it is started again.")
        return EXIT_RUNNING
    if not sys.stdin.isatty():
        say("This command must be typed at the PC.")
        return EXIT_FAILED
    say(f"Robot {robot.id} at {robot.address.host}")
    say("This replaces the provisional thresholds with the values measured on this robot:")
    for name in _VALUE_KEYS:
        say(f"  {name} = {float(document['values'][name]):.3f}")
    say("The dashboard reads them the next time it is started. This tool does not touch the robot.")
    confirmation = f"{robot.id} calibration"
    say(f'Type "{confirmation}" to confirm:')
    sys.stdout.flush()
    if sys.stdin.readline().rstrip("\r\n") != confirmation:
        say("Not confirmed. Nothing was changed.")
        return EXIT_FAILED
    stored = {**document, "applied_utc": _utc_now()}
    target = calibration_path(data_dir)
    try:
        backup = write_versioned(
            target, stored, kind=CALIBRATION_KIND, data_dir=data_dir, backup=True
        )
    except (StorageError, OSError) as exc:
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
