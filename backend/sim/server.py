"""Listeners, connection handlers and the feedback ticker of the fake robot."""

from __future__ import annotations

import contextlib
import math
import os
import random
import select
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from backend.sim.commands import (
    UNMODELLED_DASHBOARD,
    CloseConnection,
    Dispatcher,
    ServoJArgs,
    command_name,
    extract_commands,
    format_echo,
    parse_servoj,
    split_args,
)
from backend.sim.faults import EchoStyle, Faults, MultiClientPolicy, ServoJReply, TcpModeFault
from backend.sim.gripper import Gripper, NoReply
from backend.sim.kinematics import ArmModel
from backend.sim.packet import PACKET_SIZE, build_packet
from backend.sim.records import FakeRobotConfig, FeedbackSample, PortName, ReceivedCommand
from backend.sim.state import RobotState

__all__ = ["RobotServer"]

_DEMO_PERIODS_S = (11.0, 13.0, 17.0, 19.0, 23.0, 29.0)
_DEMO_AMPLITUDE_DEG = 5.0
_PORTS: tuple[PortName, ...] = ("dashboard", "motion", "feedback")
_POLL_S = 0.1
_SLEEP_SLICE_S = 0.02
_MOTION_POLL_S = 0.02
_READER_GRACE_S = 0.05  # the most `_prune_closed` waits for a connection's own thread
_NOT_TCP_MODE_BODY = "not tcp mode or system is starting"


# a silence of the feedback stream at least this long (s) is listed in the snapshot
_SILENCE_RECORD_S = 0.1
# the seed of the draws of `feedback_jitter_s`: every instance draws the same sequence
_JITTER_SEED = 179
# how many feedback ticks `feedback_samples()` keeps (about 8 s at the default period)
_SAMPLE_RECORD = 1024


def _turn_about_z(
    quaternion: tuple[float, float, float, float], angle_deg: float
) -> tuple[float, float, float, float]:
    """The orientation `quaternion` (w, x, y, z) turned about its own z axis by `angle_deg`."""
    if angle_deg == 0.0:
        return quaternion
    half = math.radians(angle_deg) / 2.0
    w, x, y, z = quaternion
    c, s = math.cos(half), math.sin(half)
    # q * (c, 0, 0, s): a rotation about the tool's z axis is applied on the right
    out = (w * c - z * s, x * c + y * s, y * c - x * s, z * c + w * s)
    return out if out[0] >= 0.0 else (-out[0], -out[1], -out[2], -out[3])


@dataclass(eq=False, slots=True)
class _Sample:
    """A tick's entry in the record of `feedback_samples()`; `released_ns` is set once, under
    the server lock, when the packet is handed to the connections."""

    tick: int
    timestamp_ms: int
    sampled_ns: int
    dragging: bool
    enabled: bool
    powered: bool
    alarm: bool
    released_ns: int | None = None


@dataclass(eq=False)
class _Conn:
    sock: socket.socket
    port: PortName
    conn_id: int
    closed: bool = False
    packets: int = 0  # feedback: ticks seen since the connection was registered
    last_tx_s: float = 0.0  # feedback: perf_counter at the registration, then at each write
    writes: int = 0  # feedback: writes made to this connection
    held: list[bytes] = field(default_factory=list)  # feedback: packets held for the first write
    # Held by whoever reads the socket: the connection's own thread around each `recv`, or
    # `_prune_closed` around its look for a closed peer. See `_peer_closed`.
    read_lock: threading.Lock = field(default_factory=threading.Lock)


class _Listener:
    def __init__(self, name: PortName, host: str, port: int) -> None:
        self.name = name
        self.host = host
        self.port = port
        self.sock: socket.socket | None = None
        self.total = 0
        self.conns: list[_Conn] = []

    def open(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
            sock.listen(32)
            sock.settimeout(_POLL_S)
        except OSError:
            sock.close()
            raise
        self.port = sock.getsockname()[1]
        self.sock = sock


def _shutdown_close(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()


def _peer_closed(sock: socket.socket) -> bool:
    """True if the client has closed or reset its end (without consuming any data).

    Only for a socket that no other thread is reading at this moment (the caller holds the
    connection's `read_lock`). `select` saying "readable" and the peek after it are two steps: if
    the connection's own thread took the data in between, the peek would wait for the next data
    or the socket's timeout (0.1 s on the dashboard port), and it once did so inside
    `FakeRobot.snapshot()`, under the state lock, which froze the simulated arm and its feedback
    for that long.
    """
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        if not readable:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError, InterruptedError, TimeoutError:
        return False
    except OSError, ValueError:
        return True


class RobotServer:
    """The three listeners, their connections and the feedback ticker of one fake robot."""

    def __init__(
        self,
        config: FakeRobotConfig,
        state: RobotState,
        model: ArmModel,
        faults: Faults,
    ) -> None:
        self._config = config
        self._state = state
        self._model = model
        self._faults = faults
        self._stop = threading.Event()
        self._lock = threading.RLock()  # connections, counters, recorded commands
        self._tick_lock = threading.Lock()  # serialises ticks against feedback registration
        self._listeners = {
            "dashboard": _Listener("dashboard", config.host, config.dashboard_port),
            "motion": _Listener("motion", config.host, config.motion_port),
            "feedback": _Listener("feedback", config.host, config.feedback_port),
        }
        self._threads: list[threading.Thread] = []
        self._received: list[ReceivedCommand] = []
        self._unmodelled: list[str] = []
        self._packets_sent = 0
        # ServoJ bookkeeping (M5), under `_lock`; a command in `_servo_pending` has arrived but
        # takes effect only at its due time (`follower_delay_s`)
        self._servoj_total = 0
        self._last_servoj_ns: int | None = None
        self._servoj_accepted = 0
        self._servoj_ignored = 0
        self._last_servoj_outcome = ""
        self._servo_pending: deque[tuple[float, ServoJArgs]] = deque()
        self._servo_last_due_s = 0.0
        self._feedback_silences: deque[tuple[int, float, int, str]] = deque(maxlen=64)
        self._samples: deque[_Sample] = deque(maxlen=_SAMPLE_RECORD)  # under `_lock`
        self._jitter = random.Random(_JITTER_SEED)  # the tick thread's only
        self._started = False
        self._clock_start_ms = 0
        self._frozen_timestamp_ms: int | None = None
        self._last_timestamp_ms = 0
        self._last_packet: bytes | None = None
        self._repeated_packet: bytes | None = None
        self._timestamp_offset_ms = 0
        self._demo_started_k: int | None = None
        self._next_k = 0
        self.gripper = Gripper(config, faults)
        self._dispatcher = Dispatcher(
            state,
            model,
            faults,
            self._sleep,
            gripper=self.gripper,
            time_scale=config.time_scale,
            studio_speed_ratio=config.studio_speed_ratio,
            stopped=self._stop.is_set,
        )

    # -- public ------------------------------------------------------------------------------

    def port_of(self, name: PortName) -> int:
        return self._listeners[name].port

    def start(self) -> None:
        if self._started:
            raise RuntimeError("the fake robot is already started")
        if self._config.clock_start_ms is None:
            self._clock_start_ms = int(datetime.now(UTC).timestamp() * 1000)
        else:
            self._clock_start_ms = self._config.clock_start_ms
        try:
            for listener in self._listeners.values():
                listener.open()
        except OSError:
            self._close_listeners()
            raise
        self._started = True
        label = self._listeners["dashboard"].port
        for name in _PORTS:
            self._spawn(self._accept_loop, f"fake-robot-{label}-accept-{name}", name)
        self._spawn(self._tick_loop, f"fake-robot-{label}-ticker")

    def stop(self) -> None:
        self._stop.set()
        self._close_listeners()
        deadline = time.perf_counter() + 2.0
        while True:
            with self._lock:  # a connection or thread can still appear from an accept in progress
                alive = [
                    t for t in self._threads if t.is_alive() and t is not threading.current_thread()
                ]
                conns = [c for listener in self._listeners.values() for c in listener.conns]
            for conn in conns:
                self._close_conn(conn)
            if not alive or time.perf_counter() >= deadline:
                break
            for thread in alive:
                thread.join(max(0.0, deadline - time.perf_counter()))
        # Whatever happened above, no socket may be left for the garbage collector to close.
        self._close_listeners()
        with self._lock:
            leftovers = [c for listener in self._listeners.values() for c in listener.conns]
        for conn in leftovers:
            self._close_conn(conn)
        self._started = False

    def set_listening(self, port: PortName, listening: bool) -> None:
        listener = self._listeners[port]
        with self._lock:
            if listening:
                if listener.sock is None:
                    listener.open()
            elif listener.sock is not None:
                sock, listener.sock = listener.sock, None
                _shutdown_close(sock)

    def drop_connections(self, port: PortName, connection_id: int | None = None) -> None:
        with self._lock:
            conns = list(self._listeners[port].conns)
        for conn in conns:
            if connection_id is not None and conn.conn_id != connection_id:
                continue
            self._close_conn(conn)

    def received(self) -> tuple[ReceivedCommand, ...]:
        with self._lock:
            return tuple(self._received)

    def clear_received(self) -> None:
        with self._lock:
            self._received.clear()

    def _prune_closed(self) -> None:
        """Forget connections whose client has already hung up."""
        with self._lock:
            conns = [c for listener in self._listeners.values() for c in listener.conns]
        for conn in conns:
            if conn.closed:
                continue
            if conn.read_lock.acquire(blocking=False):
                try:
                    closed = _peer_closed(conn.sock)
                finally:
                    conn.read_lock.release()
                if closed:
                    self._close_conn(conn)
            else:
                self._let_reader_see_a_close(conn)

    def _let_reader_see_a_close(self, conn: _Conn) -> None:
        """The connection's own thread is in `recv` and notices a closed peer by itself. If
        something is waiting on the socket (data, or the end of the stream), give that thread a
        moment to take it, so that a caller asking right after a client hung up gets the answer
        it would have got from the look itself. Never reads the socket; bounded."""
        deadline = time.perf_counter() + _READER_GRACE_S
        while not conn.closed and time.perf_counter() < deadline:
            try:
                readable, _, _ = select.select([conn.sock], [], [], 0)
            except OSError, ValueError:
                return  # the socket was closed under us: its thread is closing the connection
            if not readable:
                return
            time.sleep(0.0005)

    def connections_open(self) -> dict[str, int]:
        self._prune_closed()
        with self._lock:
            return {n: len(listener.conns) for n, listener in self._listeners.items()}

    def connections_total(self) -> dict[str, int]:
        with self._lock:
            return {n: listener.total for n, listener in self._listeners.items()}

    def packets_sent_total(self) -> int:
        with self._lock:
            return self._packets_sent

    def feedback_silences(self) -> tuple[tuple[int, float, int, str], ...]:
        with self._lock:
            return tuple(self._feedback_silences)

    def feedback_samples(self) -> tuple[FeedbackSample, ...]:
        with self._lock:
            return tuple(
                FeedbackSample(
                    tick=s.tick,
                    timestamp_ms=s.timestamp_ms,
                    sampled_ns=s.sampled_ns,
                    released_ns=s.released_ns,
                    dragging=s.dragging,
                    enabled=s.enabled,
                    powered=s.powered,
                    alarm=s.alarm,
                )
                for s in self._samples
            )

    def servo_stats(self) -> tuple[int, int | None, int, int, str]:
        """(total, last time_ns, accepted, ignored, last outcome) of the ServoJ commands."""
        with self._lock:
            return (
                self._servoj_total,
                self._last_servoj_ns,
                self._servoj_accepted,
                self._servoj_ignored,
                self._last_servoj_outcome,
            )

    def unmodelled(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._unmodelled)

    # -- plumbing ----------------------------------------------------------------------------

    def _sleep(self, seconds: float) -> None:
        """Sleep `seconds` (ends early if the robot stops), in `time.sleep` slices."""
        self._sleep_until(time.perf_counter() + seconds)

    def _sleep_until(self, deadline: float) -> bool:
        """Sleep to the `perf_counter` deadline; True if the robot was stopped first.

        `Event.wait` rounds to about 15 ms on Windows, so it is not used for pacing.
        """
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0.0:
                return self._stop.is_set()
            if self._stop.is_set():
                return True
            time.sleep(min(remaining, _SLEEP_SLICE_S))

    def _spawn(self, target: Callable[..., None], name: str, *args: object) -> None:
        thread = threading.Thread(target=target, args=args, name=name, daemon=True)
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)
            thread.start()  # under the lock: stop() never sees a listed thread that is not started

    def _close_listeners(self) -> None:
        with self._lock:
            for listener in self._listeners.values():
                if listener.sock is not None:
                    sock, listener.sock = listener.sock, None
                    _shutdown_close(sock)

    def _note_silence(self, conn: _Conn, now_s: float, ended_by: str) -> None:
        """List a feedback connection's silence so far if it is long (the caller holds the lock)."""
        silence_s = now_s - conn.last_tx_s
        if conn.port == "feedback" and silence_s >= _SILENCE_RECORD_S:
            self._feedback_silences.append((conn.conn_id, silence_s, conn.writes, ended_by))

    def _close_conn(self, conn: _Conn) -> None:
        with self._lock:
            first = not conn.closed
            if first:
                self._note_silence(conn, time.perf_counter(), "close")
            conn.closed = True
            conns = self._listeners[conn.port].conns
            if conn in conns:
                conns.remove(conn)
        _shutdown_close(conn.sock)
        if first and conn.port == "dashboard" and self._faults.modbus_masters_freed_on_disconnect:
            # BOARD.md ruling 129(j): the masters this connection created go with it.
            for index in self._state.free_masters_of(conn.conn_id):
                self.gripper.master_closed(index)

    # -- accepting ---------------------------------------------------------------------------

    def _accept_loop(self, name: PortName) -> None:
        listener = self._listeners[name]
        while not self._stop.is_set():
            sock = listener.sock
            if sock is None:
                self._stop.wait(0.02)
                continue
            try:
                conn_sock, _ = sock.accept()
            except TimeoutError, BlockingIOError, InterruptedError:
                continue
            except OSError:
                self._stop.wait(0.01)
                continue
            try:
                self._on_accept(name, conn_sock)
            except OSError:
                _shutdown_close(conn_sock)

    def _policy(self, name: PortName) -> MultiClientPolicy:
        if name == "dashboard":
            return self._faults.dashboard_multi_client
        if name == "feedback":
            return self._faults.feedback_multi_client
        return MultiClientPolicy.ALLOW

    def _on_accept(self, name: PortName, sock: socket.socket) -> None:
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        listener = self._listeners[name]
        if self._stop.is_set():
            _shutdown_close(sock)
            return
        self._prune_closed()
        with self._lock:
            listener.total += 1
            conn = _Conn(sock=sock, port=name, conn_id=listener.total)
            if name == "dashboard" and self._faults.tcp_mode is TcpModeFault.CLOSE_ON_CONNECT:
                conn.closed = True
                _shutdown_close(sock)
                return
            policy = self._policy(name)
            if policy is MultiClientPolicy.CLOSE_NEW and listener.conns:
                conn.closed = True
                _shutdown_close(sock)
                return
            older = list(listener.conns) if policy is MultiClientPolicy.DROP_OLD else []
        for old in older:
            self._close_conn(old)
        if name == "feedback":
            self._register_feedback(conn)
            return
        with self._lock:
            listener.conns.append(conn)
        label = self._listeners["dashboard"].port
        self._spawn(self._serve_text, f"fake-robot-{label}-{name}-{conn.conn_id}", conn)

    # -- text ports ----------------------------------------------------------------------------

    def _serve_text(self, conn: _Conn) -> None:
        buffer = bytearray()
        try:
            conn.sock.settimeout(_MOTION_POLL_S if conn.port == "motion" else _POLL_S)
            while not self._stop.is_set() and not conn.closed:
                if conn.port == "motion" and self._faults.motion_no_read:
                    # the port stops reading: the client's send buffer fills
                    if self._sleep_until(time.perf_counter() + _MOTION_POLL_S):
                        break
                    continue
                try:
                    with conn.read_lock:
                        data = conn.sock.recv(4096)
                except TimeoutError:
                    continue
                if not data:
                    break
                buffer += data
                commands, overflow = extract_commands(buffer)
                keep_open = True
                for text in commands:
                    if not self._handle_command(conn, text):
                        keep_open = False
                        break
                if not keep_open or overflow:
                    break
        except OSError:
            pass  # the connection was closed under us (stop, drop_connections)
        finally:
            self._close_conn(conn)

    def _record(self, conn: _Conn, text: str, name: str) -> None:
        port = "motion" if conn.port == "motion" else "dashboard"
        with self._lock:
            self._received.append(
                ReceivedCommand(
                    port=port,
                    connection_id=conn.conn_id,
                    text=text,
                    name=name,
                    time_ns=time.perf_counter_ns(),
                )
            )

    def _handle_command(self, conn: _Conn, text: str) -> bool:
        """Process one complete command. Returns False when the connection must be closed."""
        name = command_name(text)
        if conn.port == "motion" and name == "servoj":
            return self._handle_servoj(conn, text, name)
        self._record(conn, text, name)
        if conn.port == "motion":
            with self._lock:
                if name not in self._unmodelled:
                    self._unmodelled.append(name)
            return True
        faults = self._faults
        echo = format_echo(text, normalised=faults.echo_style is EchoStyle.NORMALISED)
        mode = faults.tcp_mode
        if mode is TcpModeFault.CLOSE_ON_CONNECT:
            return False
        if mode is TcpModeFault.ERROR_REPLY:
            reply = f"-2,{{{_NOT_TCP_MODE_BODY}}},{echo};".encode("latin-1", "replace")
            return self._send(conn, reply + faults.reply_suffix)
        if mode is TcpModeFault.ERROR_REPLY_BARE:
            return self._send(conn, f"-2,{{{_NOT_TCP_MODE_BODY}}}".encode("latin-1"))
        if name in faults.silent_commands or "*" in faults.silent_commands:
            return True
        if (
            name in faults.close_on_commands or "*" in faults.close_on_commands
        ) and faults.take_close_on_command():
            return False
        delays = faults.reply_delay_by_command
        delay = faults.reply_delay_s + delays.get(name, 0.0) + delays.get("*", 0.0)
        if delay > 0.0 and self._sleep_until(time.perf_counter() + delay):
            return False
        if faults.reply_trickle_interval_s > 0.0:
            # bytes that never complete a reply: one byte per interval until the connection
            # ends, the fault is cleared or the fake robot stops
            while faults.reply_trickle_interval_s > 0.0 and not conn.closed:
                if not self._send(conn, b"x"):
                    return False
                if self._sleep_until(time.perf_counter() + faults.reply_trickle_interval_s):
                    return False
            return True
        raw = faults.raw_reply_by_command
        if name in raw or "*" in raw:
            return self._send(conn, raw[name] if name in raw else raw["*"])
        forced = faults.error_id_by_command
        if name in forced or "*" in forced:
            error_id = forced[name] if name in forced else forced["*"]
            reply = f"{error_id},{{}},{echo};".encode("latin-1", "replace")
            return self._send(conn, reply + faults.reply_suffix)
        if self._dispatcher.knows(name):
            try:
                error_id, body = self._dispatcher.execute(name, split_args(text), conn.conn_id)
            except CloseConnection:
                return False
            except NoReply:
                return True
        else:
            error_id, body = -10000, ""
            if name in UNMODELLED_DASHBOARD:
                with self._lock:
                    if name not in self._unmodelled:
                        self._unmodelled.append(name)
        reply = f"{error_id},{{{body}}},{echo};".encode("latin-1", "replace")
        return self._send(conn, reply + faults.reply_suffix)

    def _handle_servoj(self, conn: _Conn, text: str, name: str) -> bool:
        """A ServoJ on the motion port (fake-robot.md 7). The record, the counters and the
        follower's state change under one hold of the state lock and the server lock, so a test
        that has seen the command in `received()` finds the counters and the target consistent."""
        faults = self._faults
        time_ns = time.perf_counter_ns()
        now_s = time.perf_counter()
        error_id = 0
        fault_error = False
        with self._state.lock, self._lock:
            self._received.append(
                ReceivedCommand(
                    port="motion",
                    connection_id=conn.conn_id,
                    text=text,
                    name=name,
                    time_ns=time_ns,
                )
            )
            self._servoj_total += 1
            self._last_servoj_ns = time_ns
            number = faults.next_servoj_call_number()
            after = faults.servoj_error_after
            count = faults.servoj_error_count
            if after is not None and number >= after and (count is None or number < after + count):
                error_id = -1
                fault_error = True
                self._last_servoj_outcome = "fault_error"
            else:
                parsed = parse_servoj(split_args(text))
                if isinstance(parsed, int):
                    error_id = parsed
                    self._last_servoj_outcome = "rejected"
                else:
                    due_s = max(now_s + max(0.0, faults.follower_delay_s), self._servo_last_due_s)
                    self._servo_last_due_s = due_s
                    self._servo_pending.append((due_s, parsed))
            self._drain_servo(now_s)
        if faults.servoj_reply is ServoJReply.NONE and not fault_error:
            return True
        echo = format_echo(text, normalised=faults.echo_style is EchoStyle.NORMALISED)
        reply = f"{error_id},{{}},{echo};".encode("latin-1", "replace")
        delay_s = faults.servoj_error_reply_delay_s
        if fault_error and delay_s > 0.0:
            self._spawn(
                self._send_later, f"fake-robot-late-reply-{conn.conn_id}", conn, reply, delay_s
            )
            return True
        return self._send(conn, reply)

    def _send_later(self, conn: _Conn, data: bytes, delay_s: float) -> None:
        """Send `data` on `conn` `delay_s` after now, unless the robot stops or the connection
        has closed first (`servoj_error_reply_delay_s`)."""
        if self._sleep_until(time.perf_counter() + delay_s) or conn.closed:
            return
        self._send(conn, data)

    def send_unsolicited(self, port: PortName, data: bytes) -> int:
        """Write `data` as it is to every open connection on the text port `port`; returns how
        many connections it was written to."""
        with self._lock:
            conns = [c for c in self._listeners[port].conns if not c.closed]
        return sum(1 for conn in conns if self._send(conn, data))

    def _drain_servo(self, now_s: float) -> None:
        """Let every delayed ServoJ whose time has come take effect (callers hold the state lock
        and the server lock)."""
        while self._servo_pending and self._servo_pending[0][0] <= now_s:
            _, args = self._servo_pending.popleft()
            outcome = self._state.apply_servo(
                args.joints_deg,
                args.t_s,
                speed_limit_deg_s=self._config.servo_speed_limit_deg_s,
                now_s=now_s,
            )
            if outcome == "accepted":
                self._servoj_accepted += 1
            elif outcome == "ignored":
                self._servoj_ignored += 1
            self._last_servoj_outcome = outcome

    @staticmethod
    def _send(conn: _Conn, data: bytes) -> bool:
        try:
            conn.sock.sendall(data)
        except OSError:
            return False
        return True

    # -- feedback ------------------------------------------------------------------------------

    def _register_feedback(self, conn: _Conn) -> None:
        listener = self._listeners["feedback"]
        with self._tick_lock:
            if not self._faults.feedback_silent:
                junk = self._faults.feedback_junk_prefix_bytes
                if junk > 0:
                    conn.sock.settimeout(1.0)
                    conn.sock.sendall(b"\x55" * junk)
            conn.sock.setblocking(False)
            with self._lock:
                conn.last_tx_s = time.perf_counter()
                listener.conns.append(conn)

    def _tick_loop(self) -> None:
        period_s = self._config.feedback_period_s
        t0 = time.perf_counter()
        k = 0
        previous_pose: tuple[float, ...] | None = None
        # (send time, packet, its sample record), in tick order
        pending: deque[tuple[float, bytes, _Sample]] = deque()
        last_due = 0.0
        pause_until: float | None = None
        while not self._stop.is_set():
            next_tick = t0 + k * period_s
            next_due = pending[0][0] if pending else next_tick
            if self._sleep_until(min(next_tick, next_due)):
                break
            now = time.perf_counter()
            if now >= next_tick:
                with self._tick_lock:
                    previous_pose, packet, sample = self._tick(k, period_s, previous_pose)
                k += 1
                faults = self._faults
                if pause_until is None and faults.feedback_pause_s > 0.0:
                    pause_until = now + faults.feedback_pause_s
                # `feedback_delay_s` (and `feedback_jitter_s`) count from the moment the
                # packet's state was read; a packet never overtakes an earlier one
                delay_s = max(0.0, faults.feedback_delay_s)
                jitter_s = faults.feedback_jitter_s
                if jitter_s > 0.0:
                    delay_s += self._jitter.uniform(0.0, jitter_s)
                sampled_s = sample.sampled_ns / 1e9
                due = max(sampled_s + delay_s, last_due, pause_until or 0.0)
                pending.append((due, packet, sample))
                last_due = due
            batch: list[bytes] = []
            released: list[_Sample] = []
            while pending and pending[0][0] <= time.perf_counter():
                _, packet, sample = pending.popleft()
                batch.append(packet)
                released.append(sample)
            if batch:
                with self._tick_lock:  # a backlog goes out in one write, "at once"
                    released_ns = time.perf_counter_ns()
                    with self._lock:
                        for sample in released:
                            sample.released_ns = released_ns
                    self._broadcast(batch)
            if pause_until is not None and not pending and time.perf_counter() >= pause_until:
                pause_until = None
                self._faults.feedback_pause_s = 0.0

    def set_demo_motion(self, enabled: bool) -> None:
        """Start or stop the demo motion (fake-robot.md T2.6); stopping zeroes the speeds."""
        with self._state.lock:
            if enabled:
                if self._demo_started_k is None:
                    self._demo_started_k = self._next_k
            else:
                self._demo_started_k = None
                self._state.speeds_deg_s = (0.0,) * 6

    def _apply_demo_speeds(self, k: int, period_s: float) -> None:
        """Joint j follows base + 5 deg * sin(2 pi t / T_j): set the mean speed over this tick."""
        started = self._demo_started_k or 0
        t_s = (k - started) * period_s
        speeds = tuple(
            _DEMO_AMPLITUDE_DEG
            * (math.sin(2 * math.pi * (t_s + period_s) / p) - math.sin(2 * math.pi * t_s / p))
            / period_s
            for p in _DEMO_PERIODS_S
        )
        self._state.set_joint_speeds(speeds)

    def _tick(
        self, k: int, period_s: float, previous_pose: tuple[float, ...] | None
    ) -> tuple[tuple[float, ...], bytes, _Sample]:
        state = self._state
        self._next_k = k + 1
        self.gripper.settle()
        if self._demo_started_k is not None:
            self._apply_demo_speeds(k, period_s)
        with state.lock:
            state.settle()
            now_s = time.perf_counter()
            with self._lock:
                self._drain_servo(now_s)
            faults = self._faults
            if not state.follow(
                period_s,
                tau_factor=faults.follower_tau_factor,
                frozen=faults.follower_frozen,
                ignores_stop_hold=faults.follower_ignores_stop_hold,
                now_s=now_s,
            ):
                state.advance(period_s)
            state.tick = k
            joints = state.joints_deg
            target_joints = state.servo_target_deg or joints
            speeds = state.speeds_deg_s
            mode = state.mode(drag_reported=not self._faults.drag_mode_not_reported)
            user_index = state.user_index
            tool_index = state.tool_index
            user = state.user_frames[user_index]
            tool = state.tool_frames[tool_index]
            enabled = state.enabled
            powered = state.powered
            dragging = state.dragging
            moving = any(s != 0.0 for s in speeds)
            alarm = bool(state.controller_alarms or any(state.servo_alarms))
            di, do = state.digital_inputs, state.digital_outputs
            ratio = state.speed_ratio
            payload = state.payload
            queue_running, paused = state.queue_running, state.paused
            sampled_ns = time.perf_counter_ns()
        reported = (0.0,) * 4 if self._faults.payload_not_reported else payload
        pose = self._model.fk(joints, tool=tool, user=user).as_tuple()
        if previous_pose is None:
            tcp_speed = (0.0,) * 6
        else:
            tcp_speed = tuple(
                (c - p) / period_s if i < 3 else (((c - p) + 180.0) % 360.0 - 180.0) / period_s
                for i, (c, p) in enumerate(zip(pose, previous_pose, strict=True))
            )
        if self._config.quaternion_populated:
            quat = _turn_about_z(
                self._model.fk_quaternion(joints, tool=tool, user=user),
                self._faults.quaternion_offset_deg,
            )
        else:
            quat = (0.0, 0.0, 0.0, 0.0)
        jump_ms = self._faults.feedback_timestamp_jump_ms
        if jump_ms:
            self._timestamp_offset_ms += jump_ms
            self._faults.feedback_timestamp_jump_ms = 0
        timestamp_ms = self._clock_start_ms + round(k * period_s * 1000) + self._timestamp_offset_ms
        if self._faults.feedback_timestamp_frozen:
            if self._frozen_timestamp_ms is None:
                self._frozen_timestamp_ms = self._last_timestamp_ms or timestamp_ms
            timestamp_ms = self._frozen_timestamp_ms
        else:
            self._frozen_timestamp_ms = None
        self._last_timestamp_ms = timestamp_ms
        sample = _Sample(k, timestamp_ms, sampled_ns, dragging, enabled, powered, alarm)
        with self._lock:
            self._samples.append(sample)
        values = {
            "digital_inputs": di,
            "digital_outputs": do,
            "robot_mode": mode,
            "timestamp_ms": timestamp_ms,
            "speed_scaling": ratio,
            "v_main": 24.0,
            "v_robot": 48.0,
            "i_robot": 1.0,
            "q_target_deg": target_joints,
            "q_actual_deg": joints,
            "qd_target_deg_s": speeds,
            "qd_actual_deg_s": speeds,
            "tool_vector_actual": pose,
            "tool_vector_target": pose,
            "tcp_speed_actual": tcp_speed,
            "tcp_speed_target": tcp_speed,
            "motor_temperatures": (35.0,) * 6,
            "joint_modes": (8.0,) * 6,
            "v_actual": (48.0,) * 6,
            "hand_type": (1, 1, -1, 1),
            "user_index": user_index,
            "tool_index": tool_index,
            "run_queued_cmd": int(queue_running),
            "pause_cmd_flag": int(paused),
            "velocity_ratio": 51,
            "acceleration_ratio": 52,
            "jerk_ratio": 53,
            "xyz_velocity_ratio": 54,
            "r_velocity_ratio": 55,
            "xyz_acceleration_ratio": 56,
            "r_acceleration_ratio": 57,
            "xyz_jerk_ratio": 58,
            "r_jerk_ratio": 59,
            "brake_status": 0x3F if (enabled or dragging) else 0x00,
            "enable_status": int(enabled),
            "drag_status": int(dragging),
            "running_status": int(enabled and moving),
            "error_status": int(alarm),
            "jog_status": 0,
            "robot_type": self._config.robot_type,
            "load_kg": reported[0],
            "center_x_mm": reported[1],
            "center_y_mm": reported[2],
            "center_z_mm": reported[3],
            "user_frame": user.as_tuple(),
            "tool_frame": tool.as_tuple(),
            "target_quaternion": quat,
            "actual_quaternion": quat,
        }
        if self._faults.feedback_field_overrides:
            values.update(self._faults.feedback_field_overrides)
        packet = build_packet(values)
        if self._faults.feedback_repeat:
            if self._repeated_packet is None:
                self._repeated_packet = self._last_packet or packet
            return pose, self._repeated_packet, sample
        self._repeated_packet = None
        self._last_packet = packet
        return pose, packet, sample

    def _broadcast(self, packets: list[bytes]) -> None:
        faults = self._faults
        if faults.feedback_silent:
            return
        with self._lock:
            conns = list(self._listeners["feedback"].conns)
        for conn in conns:
            chunks: list[bytes] = []
            for packet in packets:
                conn.packets += 1
                limit = faults.feedback_stop_after_packets
                if limit is not None and conn.packets > limit:
                    continue
                data = packet
                bad_size = faults.feedback_bad_size_every
                corrupt = faults.feedback_corrupt_every
                make_bad_size = bool(bad_size) and conn.packets % (bad_size or 1) == 0
                make_corrupt = bool(corrupt) and conn.packets % (corrupt or 1) == 0
                if make_bad_size or make_corrupt:
                    buf = bytearray(packet)
                    if make_bad_size:
                        struct.pack_into("<H", buf, 0, PACKET_SIZE + 1)
                    if make_corrupt:
                        struct.pack_into("<Q", buf, 48, 0)
                    data = bytes(buf)
                chunks.append(data)
            hold_s = faults.feedback_first_packet_hold_s
            if conn.writes == 0 and hold_s > 0.0 and time.perf_counter() < conn.last_tx_s + hold_s:
                conn.held.extend(chunks)  # the connection's first write is not due yet
                continue
            if conn.held:
                chunks = [*conn.held, *chunks]
                conn.held.clear()
            if not chunks:
                continue
            data = b"".join(chunks)
            # Count under the lock that `packets_sent_total` takes, and before the bytes can be
            # read: a client that has received N packets must find the total at N or more.
            with self._lock:
                self._packets_sent += len(chunks)
                write_s = time.perf_counter()
                try:
                    sent = conn.sock.send(data)
                except OSError:  # includes BlockingIOError: a full buffer closes the connection
                    self._packets_sent -= len(chunks)
                    self._close_conn(conn)
                    continue
                if sent != len(data):
                    self._packets_sent -= len(chunks)
                    self._close_conn(conn)
                    continue
                self._note_silence(conn, write_s, "write")
                conn.last_tx_s = write_s
                conn.writes += 1
