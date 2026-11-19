"""Check what ``ResetRobot()`` does to an arm at rest: ``python -m backend.tools.reset_check``.

Specified in ``docs/architecture/tools.md`` section 9 (BOARD.md rulings 74 and 80). The tool
sends exactly one command that changes the robot, ``ResetRobot()``, after a typed confirmation;
apart from that it sends ``GetErrorID()`` and reads the feedback port. It never enables,
disables, clears an error or moves anything.
"""

import argparse
import itertools
import json
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from backend import __version__
from backend.core.config import Config, RobotConfig
from backend.core.storage import write_atomic
from backend.core.tracker import FeedbackTracker, is_fresh, rest_reached
from backend.robot.dashboard import ControlDashboard, ReadOnlyDashboard
from backend.robot.errors import (
    ConnectFailed,
    ProtocolError,
    ReplyTimeout,
    RobotError,
)
from backend.robot.feedback import FeedbackPacket, decode
from backend.robot.modes import robot_mode_name
from backend.robot.transport import Exchange, PacketStream, TextChannel
from backend.robot.wire import ErrorIds, reset_robot_command
from backend.session.instance_lock import InstanceLocks
from backend.session.phase_lock import load_phase_lock, passed_level
from backend.tools._common import (
    EXIT_FAILED,
    EXIT_INTERRUPTED,
    EXIT_OK,
    EXIT_RUNNING,
    Runner,
    check_python,
    guard,
    running_message,
    say,
)
from backend.tools._robots import find_robot, load_tool_config, unreadable_phase_lock_lines

__all__ = ["main"]

FORMAT_VERSION: Final = 1
COMMAND: Final = reset_robot_command()
_CONNECT_TIMEOUT_S: Final = 3.0
_PRE_OBSERVE_S: Final = 1.0
_OBSERVE_S: Final = 3.0
_POLL_S: Final = 0.002
_MODE_DISABLED: Final = 4
_MODE_ENABLED_IDLE: Final = 5
_HOLD_LIMIT_DEG: Final = 0.05
_LAST_WINDOW_S: Final = 0.5
_GAP_LIMIT_MS: Final = 100.0
_NS_PER_S: Final = 1_000_000_000
_NS_PER_MS: Final = 1_000_000
_REPLY_JOIN_S: Final = 3.0
_READER_JOIN_S: Final = 2.0

_CONFIRM_REMINDER: Final = (
    "This sends ResetRobot() to the robot once. Keep a hand at the emergency stop. "
    "Nobody is near the arm."
)


@dataclass(frozen=True, slots=True)
class _Sample:
    """One feedback packet: receive time, controller clock (ms), mode and joint angles (deg)."""

    t_ns: int
    controller_ms: int
    mode: int
    angles_deg: tuple[float, ...]


class _Feed:
    """The feedback port, read by a thread of its own, and everything read from it so far.

    The thread only reads the port and stamps each packet with ``perf_counter_ns`` as it is
    received; it never waits on the dashboard connection and does no file work. The main thread
    never drains the port, so its own waiting (a slow ``GetErrorID()`` reply, the typed
    confirmation) can never show up as silence on the port.
    """

    def __init__(self, stream: PacketStream) -> None:
        self._stream = stream
        self._lock = threading.Lock()
        self._samples: list[_Sample] = []
        self._tracker = FeedbackTracker()
        self._last_view: Any = None
        self._failure: str | None = None
        self._stopping = False
        self._thread = threading.Thread(target=self._read, name="reset-check-feedback", daemon=True)

    @property
    def failure(self) -> str | None:
        """Why the reader stopped before it was told to (the connection closed, a socket error)."""
        with self._lock:
            return self._failure

    def start(self) -> None:
        """Start reading the port."""
        self._thread.start()

    def stop(self) -> None:
        """Stop the reader and wait for it, sleeping in short steps."""
        self._stopping = True
        if self._thread.is_alive():
            _joined(self._thread, _READER_JOIN_S)

    def reset(self) -> None:
        """Forget everything read: a new observation starts."""
        with self._lock:
            self._samples = []
            self._tracker = FeedbackTracker()
            self._last_view = None

    def samples(self) -> list[_Sample]:
        """The packets received since the last ``reset``, oldest first."""
        with self._lock:
            return list(self._samples)

    def rest_state(self) -> tuple[Any, int | None]:
        """The newest tracker view and the time the arm came to rest (None: it has not)."""
        with self._lock:
            return self._last_view, self._tracker.rest_since_ns

    def _read(self) -> None:
        try:
            while not self._stopping:
                # One chunk per call, so every packet carries the time of its own chunk.
                chunks, packets = self._stream.drain(max_s=0.0)
                if not chunks:
                    time.sleep(_POLL_S)
                    continue
                t_ns = chunks[-1].t_ns
                for raw in packets:
                    try:
                        packet: FeedbackPacket = decode(raw)
                    except ProtocolError:
                        continue
                    with self._lock:
                        self._last_view = self._tracker.accept(packet, t_ns)
                        self._samples.append(
                            _Sample(
                                t_ns,
                                packet.timestamp_ms,
                                packet.robot_mode,
                                tuple(packet.q_actual_deg),
                            )
                        )
        except Exception as exc:  # noqa: BLE001 - reported as a failed R05 and a refusal
            with self._lock:
                self._failure = f"the feedback port failed: {exc}"

    @staticmethod
    def run_until(deadline_ns: int) -> None:
        """Sleep to the absolute ``perf_counter_ns`` deadline."""
        while True:
            remaining_s = (deadline_ns - time.perf_counter_ns()) / _NS_PER_S
            if remaining_s <= 0:
                return
            time.sleep(min(_POLL_S, remaining_s))


@dataclass(frozen=True, slots=True)
class _Check:
    id: str
    status: str
    text: str


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _utc_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.reset_check",
        description="Send ResetRobot() once to an arm at rest and record what the robot does.",
    )
    parser.add_argument("--robot", required=True, metavar="ID")
    parser.add_argument("--config", type=Path, default=None, metavar="PATH")
    return parser


def _connect_reason(exc: ConnectFailed) -> str:
    if exc.reason == "refused":
        return f"port {exc.port} refused the connection"
    if exc.reason == "timeout":
        return f"no answer on port {exc.port} within {_CONNECT_TIMEOUT_S:g} s"
    return f"could not connect to port {exc.port}"


def _alarm_text(errors: ErrorIds) -> str:
    parts = [f"controller {list(errors.controller)}"] if errors.controller else []
    parts.extend(f"J{n} {list(ids)}" for n, ids in enumerate(errors.servo, start=1) if ids)
    return ", ".join(parts)


def _errors_json(errors: ErrorIds | None) -> Any:
    if errors is None:
        return None
    return {
        "controller": list(errors.controller),
        "servo": [list(ids) for ids in errors.servo],
    }


def _read_errors(dashboard: ReadOnlyDashboard) -> tuple[ErrorIds | None, str]:
    """``GetErrorID()``: the ids, or None and why they could not be read."""
    try:
        return dashboard.get_error_ids(), ""
    except RobotError as exc:
        return None, f"GetErrorID() failed: {exc}"


def _rest_problems(feed: _Feed, modes_seen: set[int]) -> list[str]:
    """Why the arm is not at rest and quiet after an observation (empty: it is)."""
    problems: list[str] = []
    now_ns = time.perf_counter_ns()
    if not feed.samples():
        return ["no feedback packets arrived" + (f" ({feed.failure})" if feed.failure else "")]
    last_view, rest_since_ns = feed.rest_state()
    if not is_fresh(last_view, now_ns):
        problems.append("feedback is not fresh")
    problems.extend(
        f"robot mode {mode} ({robot_mode_name(mode)})"
        for mode in sorted(modes_seen)
        if mode not in (_MODE_DISABLED, _MODE_ENABLED_IDLE)
    )
    if not rest_reached(rest_since_ns, now_ns):
        problems.append("the arm is moving or has not been still for 200 ms")
    return problems


def _observe_at_rest(feed: _Feed, dashboard: ReadOnlyDashboard) -> list[str]:
    """Observe for 1.0 s and read the alarms; the problems found (empty: at rest, no alarm)."""
    feed.reset()
    feed.run_until(time.perf_counter_ns() + round(_PRE_OBSERVE_S * _NS_PER_S))
    problems = _rest_problems(feed, {sample.mode for sample in feed.samples()})
    errors, why = _read_errors(dashboard)
    if errors is None:
        problems.append(why)
    elif not errors.is_empty:
        problems.append(f"alarms {_alarm_text(errors)}")
    return problems


def _refusal_found(problems: Sequence[str]) -> str:
    return (
        "The arm must be at rest, with no alarm, disabled or enabled and idle. "
        f"Found: {'; '.join(problems)}. Nothing was sent."
    )


@dataclass(slots=True)
class _Reply:
    """What the thread that wrote ``ResetRobot()`` saw."""

    exchanges: list[Exchange] = field(default_factory=list)
    error: Exception | None = None
    finished: bool = False


def _send_reset(channel: TextChannel, outcome: _Reply) -> None:
    """Write ``ResetRobot()`` once and wait for its reply. This is the only place it is sent."""
    try:
        ControlDashboard(channel, extra_commands=frozenset({"resetrobot"})).send(COMMAND)
    except Exception as exc:  # noqa: BLE001 - reported as the failed R01 check
        outcome.error = exc
    finally:
        outcome.finished = True


def _command_checks(
    *,
    outcome: _Reply,
    before: _Sample,
    after: Sequence[_Sample],
    series: Sequence[_Sample],
    feed_failure: str | None,
    t_write_ns: int,
    end_ns: int,
    errors: ErrorIds | None,
    errors_why: str,
) -> tuple[list[_Check], dict[str, Any]]:
    """Checks R01 to R05 and the measurements the result file records."""
    checks: list[_Check] = []
    exchange = outcome.exchanges[0]
    error = outcome.error
    raw = exchange.reply
    error_id: int | None = None
    parts = raw.split(",", 1)
    if parts and parts[0].strip().lstrip("-").isdigit():
        error_id = int(parts[0])
    if error is None and "resetrobot" in raw.lower() and error_id == 0:
        checks.append(_Check("R01", "PASS", f"The reply names ResetRobot with ErrorID 0: {raw}"))
    elif isinstance(error, ReplyTimeout):
        checks.append(_Check("R01", "FAIL", f"no reply within {error.timeout_s:g} s"))
    else:
        checks.append(_Check("R01", "FAIL", f"Unexpected reply: {raw!r}"))
    reply_time_ms = (exchange.t_done_ns - exchange.t_send_ns) / _NS_PER_MS

    largest = 0.0
    largest_joint = 1
    for sample in after:
        for joint, (now_deg, was_deg) in enumerate(
            zip(sample.angles_deg, before.angles_deg, strict=True), start=1
        ):
            move = abs(now_deg - was_deg)
            if move != move:  # NaN is never a held position
                move = float("inf")
            if not move <= largest:
                largest, largest_joint = move, joint
    if not after:
        checks.append(_Check("R02", "FAIL", "no feedback arrived after the command"))
    elif largest > _HOLD_LIMIT_DEG:
        checks.append(
            _Check(
                "R02",
                "FAIL",
                f"J{largest_joint} moved {largest:.3f} deg from its angle before the command.",
            )
        )
    else:
        checks.append(
            _Check("R02", "PASS", f"The arm held its position (largest move {largest:.3f} deg).")
        )

    modes_seen: list[dict[str, Any]] = []
    for sample in after:
        if all(item["mode"] != sample.mode for item in modes_seen):
            modes_seen.append(
                {"mode": sample.mode, "first_ms": round((sample.t_ns - t_write_ns) / _NS_PER_MS, 1)}
            )
    last_window = [s for s in after if s.t_ns >= end_ns - round(_LAST_WINDOW_S * _NS_PER_S)]
    mode_after = after[-1].mode if after else None
    listed = ", ".join(f"{item['mode']} ({robot_mode_name(item['mode'])})" for item in modes_seen)
    if not last_window or any(s.mode != before.mode for s in last_window):
        checks.append(
            _Check(
                "R03",
                "FAIL",
                f"The mode was {before.mode} before the command and ends as {mode_after}. "
                f"Modes seen: {listed or 'none'}.",
            )
        )
    elif any(item["mode"] != before.mode for item in modes_seen):
        checks.append(
            _Check("R03", "WARN", f"The mode changed and returned to {before.mode}: {listed}.")
        )
    else:
        checks.append(_Check("R03", "PASS", f"The mode stayed {before.mode}."))

    if errors is None:
        checks.append(_Check("R04", "FAIL", errors_why or "GetErrorID() was not read."))
    elif errors.is_empty:
        checks.append(_Check("R04", "PASS", "GetErrorID() lists no error after the command."))
    else:
        checks.append(_Check("R04", "FAIL", f"Alarms after the command: {_alarm_text(errors)}."))

    # Two clocks, both from the last packet before the write to the end of the observation. The
    # receive clock (stamped by the reader thread) includes the silence up to the end; the
    # controller clock catches packets that were held and then delivered late.
    received = [before, *series]
    stamps_ns = [*(s.t_ns for s in received), max(end_ns, received[-1].t_ns)]
    receive_gap_ms = max((b - a) / _NS_PER_MS for a, b in itertools.pairwise(stamps_ns))
    controller_gap_ms = max(
        (float(b - a) for a, b in itertools.pairwise(s.controller_ms for s in received)),
        default=0.0,
    )
    if feed_failure is not None:
        checks.append(_Check("R05", "FAIL", f"Feedback could not be watched: {feed_failure}."))
    elif receive_gap_ms > _GAP_LIMIT_MS or controller_gap_ms > _GAP_LIMIT_MS:
        said: list[str] = []
        if receive_gap_ms > _GAP_LIMIT_MS:
            said.append(f"{receive_gap_ms:.0f} ms between packets received")
        if controller_gap_ms > _GAP_LIMIT_MS:
            said.append(f"{controller_gap_ms:.0f} ms between the controller's timestamps")
        checks.append(
            _Check("R05", "FAIL", f"Feedback stopped: {' and '.join(said)} (limit 100 ms).")
        )
    else:
        checks.append(
            _Check(
                "R05",
                "PASS",
                f"Feedback kept arriving (longest gap {receive_gap_ms:.0f} ms received, "
                f"{controller_gap_ms:.0f} ms on the controller's clock).",
            )
        )
    facts = {
        "reply_raw": raw,
        "reply_error_id": error_id,
        "reply_time_ms": round(reply_time_ms, 1),
        "modes_seen": modes_seen,
        "mode_after": mode_after,
        "largest_move_deg": round(largest, 6),
        "largest_move_joint": largest_joint,
        "longest_feedback_gap_ms": round(receive_gap_ms, 1),
        "longest_controller_gap_ms": round(controller_gap_ms, 1),
    }
    return checks, facts


def _write_result(data_dir: Path, robot_id: str, document: dict[str, Any]) -> Path | None:
    directory = data_dir / "reset-check"
    path = directory / f"{robot_id}-{_utc_stamp()}.json"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        text = json.dumps(document, indent=2) + "\n"
        write_atomic(path, text.encode("ascii"))
    except OSError as exc:
        say(f"The result file could not be written: {exc}.")
        return None
    return path


def _refuse_gates(config: Config, data_dir: Path, robot_id: str) -> RobotConfig | int:
    """Refusals 1 and 2 of tools.md 9; the robot, or the exit code."""
    robot = find_robot(config, robot_id)
    if robot is None:
        say(f'There is no robot "{robot_id}" in config.yaml.')
        return EXIT_FAILED
    lock = load_phase_lock(data_dir)
    if not lock.readable:
        for line in unreadable_phase_lock_lines(lock, data_dir):
            say(line)
        return EXIT_FAILED
    level = passed_level(lock, robot)
    if level is None or level < 2:
        say(f"ResetRobot cannot be checked on {robot_id} before Phase 2 has passed there.")
        return EXIT_FAILED
    return robot


def _joined(thread: threading.Thread, timeout_s: float) -> None:
    deadline_ns = time.perf_counter_ns() + round(timeout_s * _NS_PER_S)
    while thread.is_alive() and time.perf_counter_ns() < deadline_ns:
        time.sleep(_POLL_S)


def _connected(
    robot: RobotConfig, observer_log: list[Exchange]
) -> tuple[TextChannel, PacketStream] | None:
    """Connect both ports or say why not (nothing is sent)."""
    address = robot.address
    channel = TextChannel(
        address.host,
        address.dashboard_port,
        connect_timeout_s=_CONNECT_TIMEOUT_S,
        observer=observer_log.append,
    )
    stream = PacketStream(address.host, address.feedback_port, connect_timeout_s=_CONNECT_TIMEOUT_S)
    reasons: list[str] = []
    for opener in (channel.connect, stream.connect):
        try:
            opener()
        except ConnectFailed as exc:
            reasons.append(_connect_reason(exc))
    if reasons:
        channel.close()
        stream.close()
        say(f"Cannot reach the robot at {address.host}: {'; '.join(reasons)}. Nothing was sent.")
        return None
    return channel, stream


def _run(robot: RobotConfig, data_dir: Path) -> int:
    """Refusals 4 to 7 and the run itself. The checkout lock and the robot lock are held."""
    if not sys.stdin.isatty():
        say("This command must be typed at the PC.")
        return EXIT_FAILED
    exchanges: list[Exchange] = []
    connection = _connected(robot, exchanges)
    if connection is None:
        return EXIT_FAILED
    channel, stream = connection
    try:
        return _after_connect(robot, data_dir, channel, stream, exchanges)
    finally:
        channel.close()
        stream.close()


def _after_connect(
    robot: RobotConfig,
    data_dir: Path,
    channel: TextChannel,
    stream: PacketStream,
    exchanges: list[Exchange],
) -> int:
    reader = ReadOnlyDashboard(channel)
    feed = _Feed(stream)
    feed.start()
    try:
        return _confirmed_run(robot, data_dir, channel, reader, feed, exchanges)
    finally:
        feed.stop()


def _confirmed_run(
    robot: RobotConfig,
    data_dir: Path,
    channel: TextChannel,
    reader: ReadOnlyDashboard,
    feed: _Feed,
    exchanges: list[Exchange],
) -> int:
    problems = _observe_at_rest(feed, reader)
    if problems:
        say(_refusal_found(problems))
        return EXIT_FAILED
    shown = feed.samples()[-1]
    enabled = shown.mode == _MODE_ENABLED_IDLE
    say(f"Robot {robot.id} at {robot.address.host}")
    say(f"The arm is {'enabled' if enabled else 'disabled'} (mode {shown.mode}).")
    say("Joint angles (deg): " + ", ".join(f"{angle:.3f}" for angle in shown.angles_deg))
    say(_CONFIRM_REMINDER)
    expected = f"{robot.id} reset"
    say(f'Type "{expected}" to confirm:')
    sys.stdout.flush()
    if sys.stdin.readline().rstrip("\r\n") != expected:
        say("Not confirmed. Nothing was sent.")
        return EXIT_FAILED

    # The operator may have taken a while: the arm must still be at rest when the command goes.
    problems = _observe_at_rest(feed, reader)
    if problems:
        say(_refusal_found(problems))
        return EXIT_FAILED
    return _write_and_record(robot, data_dir, channel, reader, feed, exchanges)


def _write_and_record(
    robot: RobotConfig,
    data_dir: Path,
    channel: TextChannel,
    reader: ReadOnlyDashboard,
    feed: _Feed,
    exchanges: list[Exchange],
) -> int:
    """Write ``ResetRobot()`` and record what follows.

    From the start of the write to the writing of the result file this is one block: Ctrl+C is
    noted (``interrupted``) and never skips a step, so once the command is written the file is.
    """
    before = feed.samples()[-1]  # the newest packet the reader thread has, right before the write
    started_utc = _utc_iso()
    outcome = _Reply()
    exchanges.clear()
    start_ns = time.perf_counter_ns()
    thread = threading.Thread(target=_send_reset, args=(channel, outcome), daemon=True)
    thread.start()
    end_ns = start_ns + round(_OBSERVE_S * _NS_PER_S)
    interrupted = False
    try:
        feed.run_until(end_ns)
    except KeyboardInterrupt:
        interrupted = True
        end_ns = time.perf_counter_ns()
    while True:  # the reader thread is stopped and joined here, whatever interrupts
        try:
            feed.stop()
            break
        except KeyboardInterrupt:
            interrupted = True
    deadline_ns = time.perf_counter_ns() + round(_REPLY_JOIN_S * _NS_PER_S)
    while True:  # an interrupt during the wait is noted and the wait goes on to its deadline
        try:
            _joined(thread, max(0.0, (deadline_ns - time.perf_counter_ns()) / _NS_PER_S))
            break
        except KeyboardInterrupt:
            interrupted = True
    unknown = not exchanges and not outcome.finished
    if unknown:
        # The thread that writes the command has not finished: the write may have gone out.
        exchanges.append(
            Exchange(
                seq=1,
                command=COMMAND,
                outcome="timeout",
                reply="",
                stale="",
                t_send_ns=start_ns,
                t_done_ns=time.perf_counter_ns(),
            )
        )
    elif not exchanges or exchanges[0].outcome == "send_failed":
        say("The command ResetRobot() could not be written. Nothing was sent.")
        return EXIT_FAILED
    outcome.exchanges = exchanges
    t_write_ns = exchanges[0].t_send_ns
    received = feed.samples()
    after = [s for s in received if s.t_ns >= t_write_ns]
    series = [s for s in received if s.t_ns > before.t_ns]
    errors: ErrorIds | None = None
    why = "GetErrorID() was not read: the reply to ResetRobot() was still pending"
    if outcome.finished:
        try:
            errors, why = _read_errors(reader)
        except KeyboardInterrupt:
            interrupted = True
            why = "GetErrorID() was not read: interrupted"
    checks, facts = _command_checks(
        outcome=outcome,
        before=before,
        after=after,
        series=series,
        feed_failure=feed.failure,
        t_write_ns=t_write_ns,
        end_ns=end_ns,
        errors=errors,
        errors_why=why,
    )
    if unknown:
        checks[0] = _Check("R01", "FAIL", "The command may have been sent; no reply.")
        facts["reply_time_ms"] = None
    path: Path | None = None
    for _attempt in range(3):
        document: dict[str, Any] = {
            "format_version": FORMAT_VERSION,
            "robot_id": robot.id,
            "host": robot.address.host,
            "server_version": __version__,
            "started_utc": started_utc,
            "mode_before": before.mode,
            "enabled_before": before.mode == _MODE_ENABLED_IDLE,
            "angles_before_deg": list(before.angles_deg),
            "command": COMMAND,
            "sent": "unknown" if unknown else "yes",
            **facts,
            "errors_after": _errors_json(errors),
            "observation_s": round((end_ns - start_ns) / _NS_PER_S, 3),
            "interrupted": interrupted,
            "checks": [{"id": c.id, "status": c.status, "text": c.text} for c in checks],
        }
        try:
            path = _write_result(data_dir, robot.id, document)
            break
        except KeyboardInterrupt:
            interrupted = True
    # The file is written; only now is anything printed (a held-up console cannot lose it).
    if unknown:
        say(f"The command ResetRobot() may have been sent to {robot.id}.")
    else:
        say(f"The command ResetRobot() was sent once to {robot.id}.")
    for check in checks:
        say(f"[{check.status}] {check.id} {check.text}")
    if path is not None:
        say(f"Result file: {path}")
    failed = sum(1 for check in checks if check.status == "FAIL")
    warned = sum(1 for check in checks if check.status == "WARN")
    if interrupted:
        say("Interrupted: the observation was cut short.")
        return EXIT_INTERRUPTED
    if failed:
        say(
            f"Result: FAIL  ({failed} failed, {warned} warning(s)). The fault paths of Phase 3 "
            "cannot be relied on as specified on this robot. Stop the Phase 3 test and report "
            "the result file."
        )
        return EXIT_FAILED
    say(f"Result: PASS  (0 failed, {warned} warning(s))")
    return EXIT_OK


def _reset_check(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    loaded = load_tool_config(options.config)
    if isinstance(loaded, int):
        return loaded
    config, data_dir = loaded
    gate = _refuse_gates(config, data_dir, options.robot)
    if isinstance(gate, int):
        return gate
    # Holding the checkout lock and the robot lock keeps a server from starting meanwhile, and
    # refuses to run while one is running (the same two locks the server takes).
    locks = InstanceLocks(data_dir, need_robot_lock=True)
    holder = locks.acquire()
    if holder is not None:
        say(running_message(holder))
        say("Stop the dashboard first.")
        return EXIT_RUNNING
    try:
        return _run(gate, data_dir)
    finally:
        locks.release()


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the tool and return its exit code (``tools.md`` 1 and 9). ``run`` is unused: this
    tool starts no other program."""
    del run
    return guard("reset_check", lambda: _reset_check(argv))


if __name__ == "__main__":
    raise SystemExit(main())
