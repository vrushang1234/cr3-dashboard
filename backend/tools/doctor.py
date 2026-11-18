"""Check the installation and say what to fix: ``python -m backend.tools.doctor``.

Specified in ``docs/architecture/tools.md`` section 5. It changes nothing. With a robot to check
it sends ``RobotMode()`` and nothing else, and never opens the motion port.
"""

import argparse
import importlib.metadata
import json
import os
import re
import shutil
import sys
import time
import uuid
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from backend import __version__
from backend.core.config import Config, RobotConfig, load_config, resolve_data_dir
from backend.core.errors import ConfigError
from backend.core.models import ROBOT_MODELS
from backend.core.platform_support import process_priority
from backend.robot.dashboard import ReadOnlyDashboard
from backend.robot.errors import (
    ConnectFailed,
    ConnectionClosed,
    NotInTcpMode,
    ReplyTimeout,
    RobotError,
)
from backend.robot.feedback import decode
from backend.robot.modes import robot_mode_name, robot_type_name
from backend.robot.transport import PacketStream, TextChannel
from backend.session.instance_lock import ServerInfo
from backend.session.phase_lock import load_phase_lock, passed_level
from backend.tools._common import (
    EXIT_FAILED,
    EXIT_OK,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    default_data_dir,
    default_runner,
    guard,
    health_ok,
    in_repository_venv,
    level_text,
    port_free,
    run_capture,
    say,
    server_running,
)
from backend.tools.ui_build import build_problem, read_current_build

__all__ = ["main"]

Status = Literal["PASS", "WARN", "FAIL", "INFO", "SKIP"]

MIN_FREE_BYTES: Final = 2 * 1024**3
HEALTH_TIMEOUT_S: Final = 2.0
CONNECT_TIMEOUT_S: Final = 3.0
STATUS_PACKET_WAIT_S: Final = 1.0
DEFAULT_PORT: Final = 8000


@dataclass(frozen=True, slots=True)
class Check:
    """One result. ``message`` may hold several lines (one per robot, for example)."""

    id: str
    title: str
    status: Status
    message: str


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.doctor",
        description="Check the installation and say what to fix. It changes nothing.",
    )
    parser.add_argument("--config", type=Path, default=None, metavar="PATH")
    parser.add_argument("--no-robot", action="store_true", help="do not contact any robot")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    return parser


# ----------------------------------------------------------------------------- D01 to D03


def _d01() -> Check:
    version = ".".join(str(part) for part in tuple(sys.version_info[:3]))
    if tuple(sys.version_info[:2]) != (3, 14):
        return Check(
            "D01", "Python", "FAIL", f"Python {version} is in use, not 3.14. Run the setup script."
        )
    if not in_repository_venv():
        return Check(
            "D01",
            "Python",
            "FAIL",
            f"Python {version} is not the one in the repository's .venv. Run the setup script.",
        )
    return Check("D01", "Python", "PASS", f"Python {version} from the repository's .venv.")


def _marker_applies(marker: str) -> bool:
    """A tiny evaluator for ``sys_platform``, ``platform_system`` and ``os_name`` markers."""
    values = {
        "sys_platform": sys.platform,
        "platform_system": {"win32": "Windows", "darwin": "Darwin"}.get(sys.platform, "Linux"),
        "os_name": os.name,
    }

    def clause(text: str) -> bool:
        found = re.fullmatch(r"\s*(\w+)\s*(==|!=)\s*['\"]([^'\"]*)['\"]\s*", text)
        if found is None or found.group(1) not in values:
            return True
        equal = values[found.group(1)] == found.group(3)
        return equal if found.group(2) == "==" else not equal

    return any(all(clause(part) for part in group.split(" and ")) for group in marker.split(" or "))


def _lock_requirements(root: Path) -> list[tuple[str, str]]:
    """``(name, version)`` of every pin of ``requirements.lock`` that applies here."""
    text = (root / "requirements.lock").read_text(encoding="utf-8")
    pins: list[tuple[str, str]] = []
    for line in text.splitlines():
        found = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)\s*(?:;([^\\]*))?", line)
        if found is None:
            continue
        marker = (found.group(3) or "").strip()
        if marker and not _marker_applies(marker):
            continue
        pins.append((found.group(1), found.group(2)))
    return pins


def _d02(root: Path) -> Check:
    try:
        pins = _lock_requirements(root)
    except OSError:
        return Check(
            "D02", "Packages", "FAIL", "requirements.lock cannot be read. Run the update script."
        )
    differing: list[str] = []
    for name, wanted in pins:
        try:
            installed = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            differing.append(f"{name} {wanted} is not installed")
            continue
        if installed != wanted:
            differing.append(f"{name} is {installed}, not {wanted}")
    if differing:
        shown = "; ".join(differing[:3])
        return Check(
            "D02",
            "Packages",
            "FAIL",
            f"{len(differing)} package(s) differ: {shown}. Run the setup script.",
        )
    return Check("D02", "Packages", "PASS", f"All {len(pins)} pinned packages are installed.")


def _git_facts(root: Path, run: Runner) -> tuple[str | None, str | None, bool]:
    """(commit, tag if HEAD is exactly a tag, tracked files modified); commit None without git."""
    code, text = run_capture(run, ["git", "rev-parse", "HEAD"], root)
    commit = text.strip() if code == 0 and text.strip() else None
    if commit is None:
        return None, None, False
    tag_code, tag_text = run_capture(
        run, ["git", "describe", "--tags", "--exact-match", "HEAD"], root
    )
    tag = tag_text.strip() if tag_code == 0 and tag_text.strip() else None
    _, status_text = run_capture(
        run, ["git", "status", "--porcelain", "--untracked-files=no"], root
    )
    return commit, tag, bool(status_text.strip())


def _d03(commit: str | None, tag: str | None, modified: bool) -> Check:
    if commit is None:
        return Check(
            "D03",
            "Version",
            "WARN",
            f"Server version {__version__}. git is missing or this is not a git checkout.",
        )
    message = f"Server version {__version__}, commit {commit[:12]}"
    if tag:
        message += f", tag {tag}"
    if modified:
        return Check("D03", "Version", "WARN", f"{message}. Tracked files are modified.")
    return Check("D03", "Version", "INFO", f"{message}.")


# ----------------------------------------------------------------------------- D04 to D05


def _node_major(root: Path) -> str | None:
    try:
        text = (root / "frontend" / ".nvmrc").read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.search(r"\d+", text)
    return found.group(0) if found else None


def _d04(root: Path, run: Runner, *, ui_ok: bool) -> Check:
    failure: Status = "WARN" if ui_ok else "FAIL"
    major = _node_major(root)
    if major is None:
        return Check("D04", "Node.js", failure, "frontend/.nvmrc cannot be read.")
    advice = f"Install Node.js {major} from nodejs.org for your own account."
    code, text = run_capture(run, ["node", "--version"], root)
    if code != 0:
        return Check("D04", "Node.js", failure, f"node was not found. {advice}")
    found = re.search(r"\d+", text)
    if found is not None and found.group(0) != major:
        return Check(
            "D04", "Node.js", failure, f"{text.strip()} is installed, not {major}. {advice}"
        )
    npm_code, _ = run_capture(run, ["npm", "--version"], root)
    if npm_code != 0:
        return Check("D04", "Node.js", failure, f"npm did not run. {advice}")
    return Check("D04", "Node.js", "PASS", f"{text.strip() or major}.")


def _d05(root: Path, data_dir: Path, head: str | None) -> Check:
    problem = build_problem(root, data_dir, head_commit=head)
    if problem is not None:
        return Check(
            "D05",
            "User interface build",
            "FAIL",
            f"The user interface is missing or out of date ({problem}) Run the update script.",
        )
    build = read_current_build(data_dir)
    name = build.build_id if build is not None else "?"
    return Check("D05", "User interface build", "PASS", f"Build {name} matches this server.")


# ----------------------------------------------------------------------------- D06 to D11


def _d06(config_path: Path) -> tuple[Check, Config | None]:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        lines = [*exc.problems, "Fix config.yaml (or run the setup script to create it)."]
        return Check("D06", "Configuration", "FAIL", "\n".join(lines)), None
    lines = [f"{config_path.name} is valid."]
    for robot in config.robots:
        lines.append(f"{robot.id}: {robot.model} at {robot.address.host}")
    return Check("D06", "Configuration", "INFO", "\n".join(lines)), config


def _nearest_existing(path: Path) -> Path:
    candidate = path
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    return candidate


def _d07(data_dir: Path) -> Check:
    anchor = _nearest_existing(data_dir)
    existing = data_dir.exists()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        probe = data_dir / f".doctor-{uuid.uuid4().hex[:8]}.tmp"
        probe.write_bytes(b"x")
        probe.unlink()
    except OSError as exc:
        return Check(
            "D07",
            "Data directory",
            "FAIL",
            f"{data_dir} cannot be written: {exc.strerror or exc}.",
        )
    try:
        free = shutil.disk_usage(anchor).free
    except OSError:
        return Check(
            "D07", "Data directory", "WARN", f"The free space at {data_dir} cannot be read."
        )
    free_gb = free / 1024**3
    state = "can be written" if existing else "does not exist yet and can be created"
    if free < MIN_FREE_BYTES:
        return Check(
            "D07",
            "Data directory",
            "WARN",
            f"{data_dir} {state}, but only {free_gb:.1f} GB are free.",
        )
    return Check("D07", "Data directory", "PASS", f"{data_dir} {state}; {free_gb:.1f} GB free.")


def _d08(data_dir: Path) -> tuple[Check, bool]:
    info = server_running(data_dir)
    if info is None:
        return Check("D08", "Server", "INFO", "not running"), False
    if info.port and health_ok(info.port, HEALTH_TIMEOUT_S):
        return (
            Check(
                "D08",
                "Server",
                "INFO",
                f"running (process {info.pid}, port {info.port}, version {info.server_version})",
            ),
            True,
        )
    return (
        Check(
            "D08",
            "Server",
            "FAIL",
            f"The checkout is locked by a server (process {info.pid}, port {info.port}) that does "
            "not answer. Close its window, or end the process, then try again.",
        ),
        True,
    )


def _d15(config: Config | None, info: ServerInfo | None) -> Check:
    """The configured priority class and, if a server is running, the one it really has."""
    if config is None:
        return Check("D15", "Process priority", "SKIP", "Skipped because D06 did not pass.")
    setting = config.server.process_priority
    if sys.platform != "win32":
        return Check("D15", "Process priority", "INFO", f"{setting}; not applicable on this system")
    if info is None or not info.pid:
        return Check("D15", "Process priority", "INFO", f"{setting}; the server is not running")
    in_force = process_priority(info.pid)
    if in_force == setting:
        return Check("D15", "Process priority", "PASS", f"{in_force} (in force in the server)")
    return Check(
        "D15",
        "Process priority",
        "WARN",
        f"The setting is {setting}, but the server runs at {in_force}. "
        "Restart the server to apply the setting.",
    )


def _d09(port: int, *, running: bool) -> Check:
    if running:
        return Check("D09", "Port", "PASS", f"Port {port} is used by the running dashboard.")
    if port_free(port):
        return Check("D09", "Port", "PASS", f"127.0.0.1:{port} can be used.")
    return Check(
        "D09",
        "Port",
        "FAIL",
        f"Port {port} is in use by another program. Close it, or set server.port in config.yaml.",
    )


def _d10(data_dir: Path, config: Config | None) -> Check:
    lock = load_phase_lock(data_dir)
    if not lock.readable:
        return Check(
            "D10",
            "Phase lock",
            "FAIL",
            f"{lock.problem} Every robot is locked until it is repaired. "
            "Run the phase tool (status) to see why.",
        )
    if config is None:
        return Check("D10", "Phase lock", "PASS", "The phase-lock file is absent or valid.")
    lines = ["The phase-lock file is absent or valid."]
    lines.extend(f"{robot.id}: {level_text(passed_level(lock, robot))}" for robot in config.robots)
    return Check("D10", "Phase lock", "PASS", "\n".join(lines))


def _d11() -> Check:
    resolution_s = time.get_clock_info("perf_counter").resolution
    worst_over_ms = 0.0
    for _ in range(200):
        started = time.perf_counter()
        time.sleep(0.010)
        worst_over_ms = max(worst_over_ms, (time.perf_counter() - started - 0.010) * 1000.0)
    if resolution_s > 1e-6:
        return Check(
            "D11",
            "Timer",
            "WARN",
            f"The clock resolution is {resolution_s:g} s, not 1 us or better.",
        )
    if worst_over_ms > 5.0:
        return Check(
            "D11",
            "Timer",
            "WARN",
            f"A 10 ms sleep overshot by {worst_over_ms:.1f} ms (limit 5 ms). Close other programs.",
        )
    return Check(
        "D11",
        "Timer",
        "PASS",
        f"Resolution {resolution_s:g} s; worst sleep overshoot {worst_over_ms:.1f} ms.",
    )


# ----------------------------------------------------------------------------- D12 to D14


def _connect_message(exc: ConnectFailed, host: str, port: int) -> str:
    if exc.reason == "refused":
        return (
            f"The robot at {host} refused a connection on port {port}. Check that the robot is "
            "powered on and has finished starting."
        )
    if exc.reason == "timeout":
        return (
            f"No answer from {host} on port {port} within 3 seconds. Check the network cable, that "
            "this PC has a 192.168.5.x address, and that the robot is powered on."
        )
    return f"Could not connect to {host}:{port}: {exc}."


_NOT_TCP = (
    "In DobotStudio Pro switch the robot to TCP/IP secondary development mode, close "
    "DobotStudio Pro, and run this again."
)


def _mode_message(channel: TextChannel) -> tuple[Status, str]:
    dashboard = ReadOnlyDashboard(channel, reply_timeout_s=2.0)
    try:
        mode = dashboard.robot_mode()
    except NotInTcpMode as exc:
        if exc.form == "closed":
            return "FAIL", (
                "The robot accepted the connection and closed it without answering. It is not in "
                f"TCP/IP mode, or another program has control. {_NOT_TCP}"
            )
        return (
            "FAIL",
            f"The robot answered that it is not in TCP mode or is still starting. {_NOT_TCP}",
        )
    except ReplyTimeout as exc:
        if not exc.partial:
            return "FAIL", "The robot did not answer within 2 seconds."
        return "FAIL", f"The robot's answer could not be understood: {exc}."
    except ConnectionClosed as exc:
        return "FAIL", f"The robot's answer could not be understood: {exc}."
    except RobotError as exc:
        return "FAIL", f"The robot's answer could not be understood: {str(exc).rstrip('.')}."
    if not 1 <= mode <= 11:
        return "FAIL", f"The robot reported mode {mode}, which is not a known mode."
    return "PASS", f"The robot is in TCP/IP mode. Robot mode {mode} ({robot_mode_name(mode)})."


def _packet_message(stream: PacketStream, robot: RobotConfig) -> tuple[Status, str]:
    port = stream.port
    deadline = time.perf_counter() + STATUS_PACKET_WAIT_S
    received_bytes = 0
    packet: bytes | None = None
    try:
        while packet is None:
            remaining_s = deadline - time.perf_counter()
            if remaining_s <= 0:
                break
            got = stream.receive(remaining_s)
            if got is None:
                continue
            chunk, packets = got
            received_bytes += len(chunk.data)
            if packets:
                packet = packets[0]
    except ConnectionClosed:
        return "FAIL", (
            "The robot closed the status connection after 0 packets. Close DobotStudio Pro and "
            "any other program connected to the robot, then run this again."
        )
    if packet is None:
        if received_bytes == 0:
            return "FAIL", (
                f"Port {port} accepted the connection but sent nothing. Close DobotStudio Pro and "
                "any other program connected to the robot, then run this again."
            )
        return "FAIL", (
            f"Received {received_bytes} bytes but no valid status packet. The packet format is "
            "not the one this software expects."
        )
    robot_type = decode(packet).robot_type
    expected = ROBOT_MODELS[robot.model].robot_type
    if robot_type != expected:
        return "FAIL", (
            f"The robot reports type {robot_type} ({robot_type_name(robot_type)}); {expected} "
            f"({robot_type_name(expected)}) was expected. This software is configured for a "
            "different robot."
        )
    return (
        "PASS",
        f"A valid status packet arrived. Robot type {robot_type} ({robot_type_name(robot_type)}).",
    )


def _worst(statuses: Sequence[Status]) -> Status:
    if "FAIL" in statuses:
        return "FAIL"
    if "WARN" in statuses:
        return "WARN"
    return "PASS"


def _robot_checks(config: Config) -> tuple[Check, Check, Check]:
    """D12, D13 and D14 for every robot. Only ``RobotMode()`` is sent; sockets are closed."""
    d12: list[tuple[Status, str]] = []
    d13: list[tuple[Status, str]] = []
    d14: list[tuple[Status, str]] = []
    for robot in config.robots:
        address = robot.address
        label = f"{robot.id}: "
        with ExitStack() as stack:
            channel = TextChannel(
                address.host, address.dashboard_port, connect_timeout_s=CONNECT_TIMEOUT_S
            )
            stream = PacketStream(
                address.host, address.feedback_port, connect_timeout_s=CONNECT_TIMEOUT_S
            )
            stack.callback(channel.close)
            stack.callback(stream.close)
            problems: list[str] = []
            dashboard_ok = stream_ok = True
            try:
                channel.connect()
            except ConnectFailed as exc:
                dashboard_ok = False
                problems.append(_connect_message(exc, address.host, address.dashboard_port))
            try:
                stream.connect()
            except ConnectFailed as exc:
                stream_ok = False
                problems.append(_connect_message(exc, address.host, address.feedback_port))
            if problems:
                d12.append(("FAIL", label + " ".join(problems)))
            else:
                d12.append(
                    (
                        "PASS",
                        (
                            f"{label}ports {address.dashboard_port} and "
                            f"{address.feedback_port} at {address.host} accept connections."
                        ),
                    )
                )
            if dashboard_ok:
                status, message = _mode_message(channel)
                d13.append((status, label + message))
            else:
                d13.append(("SKIP", f"{label}skipped because D12 did not pass."))
            if stream_ok:
                status, message = _packet_message(stream, robot)
                d14.append((status, label + message))
            else:
                d14.append(("SKIP", f"{label}skipped because D12 did not pass."))

    def combine(check_id: str, title: str, rows: list[tuple[Status, str]]) -> Check:
        statuses = [status for status, _ in rows]
        status: Status = "SKIP" if all(item == "SKIP" for item in statuses) else _worst(statuses)
        return Check(check_id, title, status, "\n".join(message for _, message in rows))

    return (
        combine("D12", "Robot connection", d12),
        combine("D13", "TCP mode", d13),
        combine("D14", "Status packets", d14),
    )


# ----------------------------------------------------------------------------- output


def _verdict(checks: Sequence[Check]) -> str:
    if any(check.status == "FAIL" for check in checks):
        return "FAIL"
    if any(check.status == "WARN" for check in checks):
        return "PASS_WITH_WARNINGS"
    return "PASS"


def _print_checks(checks: Sequence[Check]) -> None:
    for check in checks:
        first, *rest = check.message.split("\n")
        say(f"[{check.status}] {check.id} {check.title}: {first}")
        for line in rest:
            say(f"      {line}")
    failed = sum(1 for check in checks if check.status == "FAIL")
    warned = sum(1 for check in checks if check.status == "WARN")
    say(f"Result: {_verdict(checks)}  ({failed} failed, {warned} warning(s))")


def _print_json(checks: Sequence[Check]) -> None:
    document = {
        "format_version": 1,
        "verdict": _verdict(checks),
        "checks": [
            {"id": c.id, "title": c.title, "status": c.status, "message": c.message} for c in checks
        ],
    }
    say(json.dumps(document, ensure_ascii=True))


def _doctor(argv: Sequence[str] | None, run: Runner) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    root = REPOSITORY_ROOT
    config_path: Path = options.config if options.config is not None else root / "config.yaml"

    d06, config = _d06(config_path)
    data_dir = resolve_data_dir(config, root) if config is not None else default_data_dir()
    port = config.server.port if config is not None else DEFAULT_PORT
    commit, tag, modified = _git_facts(root, run)
    d05 = _d05(root, data_dir, commit)
    d08, running = _d08(data_dir)

    checks = [
        _d01(),
        _d02(root),
        _d03(commit, tag, modified),
        _d04(root, run, ui_ok=d05.status == "PASS"),
        d05,
        d06,
        _d07(data_dir),
        d08,
        _d09(port, running=running),
        _d10(data_dir, config),
        _d11(),
    ]
    skip_reason: str | None = None
    if options.no_robot:
        skip_reason = "Skipped with --no-robot."
    elif config is None:
        skip_reason = "Skipped because D06 did not pass."
    elif running:
        skip_reason = "The dashboard is connected to the robot; look at its status there."
    if skip_reason is not None or config is None:
        reason = skip_reason or "Skipped."
        checks.extend(
            Check(check_id, title, "SKIP", reason)
            for check_id, title in (
                ("D12", "Robot connection"),
                ("D13", "TCP mode"),
                ("D14", "Status packets"),
            )
        )
    else:
        checks.extend(_robot_checks(config))
    checks.append(_d15(config, server_running(data_dir)))

    if options.json:
        _print_json(checks)
    else:
        _print_checks(checks)
    return EXIT_FAILED if any(check.status == "FAIL" for check in checks) else EXIT_OK


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the doctor and return its exit code (``tools.md`` 1 and 5)."""
    runner = run if run is not None else default_runner
    return guard("doctor", lambda: _doctor(argv, runner))


if __name__ == "__main__":
    raise SystemExit(main())
