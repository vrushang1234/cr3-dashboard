"""Sockets: the request/reply text channel and the feedback packet stream.

``TextChannel`` serves ports 29999 and 30003 (protocol.md section 3); ``PacketStream`` serves
port 30004 (protocol.md section 6). Neither is thread-safe; one thread owns each object.
"""

import logging
import socket
import string
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal, NoReturn

from backend.robot.errors import ConnectFailed, ConnectionClosed, MalformedReply, ReplyTimeout
from backend.robot.feedback import Resynchroniser
from backend.robot.wire import MAX_FRAME_BYTES, TERMINATOR

__all__ = ["Exchange", "PacketStream", "ReceivedChunk", "TextChannel"]

_log = logging.getLogger("cr3.robot.transport")

_RECV_BYTES: Final[int] = 65536
_WHITESPACE_BYTES: Final[bytes] = string.whitespace.encode("ascii")
_MAX_STALE_BYTES: Final[int] = 1 << 20
_CLOSED_ERRORS: Final[tuple[type[OSError], ...]] = (
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
)


@dataclass(frozen=True, slots=True)
class Exchange:
    """One request on a text channel and how it ended."""

    seq: int  # 1, 2, 3 ... per channel object
    command: str
    outcome: Literal["reply", "timeout", "closed", "send_failed"]
    reply: str  # the frame, or whatever had arrived; Latin-1 decoded; no ';'
    stale: str  # bytes discarded before sending; Latin-1 decoded
    t_send_ns: int  # time.perf_counter_ns()
    t_done_ns: int


@dataclass(frozen=True, slots=True)
class ReceivedChunk:
    """One ``recv`` on the feedback stream."""

    t_ns: int  # time.perf_counter_ns() when recv returned
    data: bytes


def _open_socket(host: str, port: int, connect_timeout_s: float) -> socket.socket:
    """Open a TCP connection with ``TCP_NODELAY`` set, or raise ``ConnectFailed``."""
    try:
        sock = socket.create_connection((host, port), timeout=connect_timeout_s)
    except ConnectionRefusedError as exc:
        raise ConnectFailed(
            f"{host}:{port} refused the connection.", host=host, port=port, reason="refused"
        ) from exc
    except TimeoutError as exc:
        raise ConnectFailed(
            f"No answer from {host}:{port} within {connect_timeout_s:g} s.",
            host=host,
            port=port,
            reason="timeout",
        ) from exc
    except OSError as exc:
        reason = exc.strerror or str(exc) or "unknown error"
        raise ConnectFailed(
            f"Could not connect to {host}:{port}: {reason}.",
            host=host,
            port=port,
            reason="unreachable",
        ) from exc
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        _log.debug("could not set TCP_NODELAY on %s:%d", host, port)
    return sock


def _close_quietly(sock: socket.socket | None) -> None:
    """Close a socket, ignoring every OSError."""
    if sock is None:
        return
    try:
        sock.close()
    except OSError:
        _log.debug("error while closing a socket", exc_info=True)


def _latin1(data: bytes | bytearray) -> str:
    """Decode bytes so that every byte maps to one character."""
    return bytes(data).decode("latin-1")


class TextChannel:
    """A request/reply connection to a dashboard-style text port.

    One request is outstanding at a time. Every failure of ``request`` closes the channel.
    """

    def __init__(
        self,
        host: str,
        port: int,
        *,
        connect_timeout_s: float = 3.0,
        observer: Callable[[Exchange], None] | None = None,
    ) -> None:
        """Remember the address; nothing is opened until ``connect``."""
        self._host = host
        self._port = port
        self._connect_timeout_s = connect_timeout_s
        self._observer = observer
        self._sock: socket.socket | None = None
        self._rx = bytearray()
        self._requests_sent = 0
        self._seq = 0

    @property
    def host(self) -> str:
        """The controller address."""
        return self._host

    @property
    def port(self) -> int:
        """The TCP port."""
        return self._port

    @property
    def is_connected(self) -> bool:
        """True while the socket is open."""
        return self._sock is not None

    @property
    def requests_sent(self) -> int:
        """``request()`` calls since the last successful ``connect()``."""
        return self._requests_sent

    def connect(self) -> None:
        """Open the connection (timeout ``connect_timeout_s``). No-op if already connected.

        Raises ``ConnectFailed``.
        """
        if self._sock is not None:
            return
        self._sock = _open_socket(self._host, self._port, self._connect_timeout_s)
        self._rx = bytearray()
        self._requests_sent = 0
        _log.info(
            "connected to %s:%d",
            self._host,
            self._port,
            extra={"host": self._host, "port": self._port},
        )

    def close(self) -> None:
        """Close the connection. Idempotent; never raises."""
        sock = self._sock
        self._sock = None
        self._rx = bytearray()
        if sock is not None:
            _close_quietly(sock)
            _log.info(
                "closed connection to %s:%d",
                self._host,
                self._port,
                extra={"host": self._host, "port": self._port},
            )

    def __enter__(self) -> TextChannel:
        """Connect and return the channel."""
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the channel."""
        self.close()

    def _finish(
        self,
        command: str,
        outcome: Literal["reply", "timeout", "closed", "send_failed"],
        reply: str,
        stale: str,
        t_send_ns: int,
    ) -> None:
        """Log the exchange and tell the observer, exactly once per request."""
        t_done_ns = time.perf_counter_ns()
        self._seq += 1
        exchange = Exchange(
            seq=self._seq,
            command=command,
            outcome=outcome,
            reply=reply,
            stale=stale,
            t_send_ns=t_send_ns,
            t_done_ns=t_done_ns,
        )
        duration_ms = (t_done_ns - t_send_ns) / 1e6
        _log.debug(
            "%s:%d %s -> %s %s (%.3f ms)",
            self._host,
            self._port,
            ascii(command),
            outcome,
            ascii(reply),
            duration_ms,
            extra={
                "host": self._host,
                "port": self._port,
                "command": command,
                "outcome": outcome,
                "reply": reply,
                "duration_ms": duration_ms,
            },
        )
        if self._observer is not None:
            self._observer(exchange)

    def _read_stale(self, sock: socket.socket) -> tuple[bytes, bool]:
        """Read, without blocking, every byte already waiting. Returns (bytes, peer_closed)."""
        stale = bytearray(self._rx)
        self._rx = bytearray()
        closed = False
        sock.settimeout(0.0)
        try:
            while len(stale) < _MAX_STALE_BYTES:
                data = sock.recv(_RECV_BYTES)
                if not data:
                    closed = True
                    break
                stale += data
        except BlockingIOError, InterruptedError, TimeoutError:
            pass
        except OSError:
            closed = True
        return bytes(stale), closed

    def request(self, command: str, *, timeout_s: float = 2.0) -> str:
        """Send ``command`` and return its reply frame (text before ``;``, Latin-1, stripped).

        Bytes already waiting are discarded first. The deadline is ``timeout_s`` seconds after
        the send. Raises ``ValueError`` (non-ASCII command, nothing sent), ``ConnectionClosed``,
        ``ReplyTimeout`` or ``MalformedReply``; the channel closes itself on each of the last
        three.
        """
        try:
            payload = command.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("a command must be ASCII text") from exc
        sock = self._sock
        if sock is None:
            t_ns = time.perf_counter_ns()
            self._finish(command, "send_failed", "", "", t_ns)
            raise ConnectionClosed(
                f"Cannot send {command} to {self._host}:{self._port}: not connected.",
                host=self._host,
                port=self._port,
                sent=False,
            )
        self._requests_sent += 1

        stale_bytes, peer_closed = self._read_stale(sock)
        stale = _latin1(stale_bytes)
        if peer_closed:
            t_ns = time.perf_counter_ns()
            self.close()
            self._finish(command, "send_failed", "", stale, t_ns)
            raise ConnectionClosed(
                f"{self._host}:{self._port} closed the connection before {command} was sent.",
                host=self._host,
                port=self._port,
                partial=stale_bytes,
                sent=False,
            )

        t_send_ns = time.perf_counter_ns()
        try:
            sock.settimeout(max(timeout_s, 0.001))
            sock.sendall(payload)
        except OSError as exc:
            self.close()
            self._finish(command, "send_failed", "", stale, t_send_ns)
            raise ConnectionClosed(
                f"Could not send {command} to {self._host}:{self._port}.",
                host=self._host,
                port=self._port,
                sent=False,
            ) from exc

        deadline = time.perf_counter() + timeout_s
        late_receive_done = False
        buffer = bytearray()
        while True:
            if buffer:
                stripped = buffer.lstrip(_WHITESPACE_BYTES)
                if len(stripped) != len(buffer):
                    buffer = bytearray(stripped)
            index = buffer.find(TERMINATOR)
            if index >= 0:
                frame = _latin1(buffer[:index]).strip(string.whitespace)
                self._rx = buffer[index + 1 :]
                self._finish(command, "reply", frame, stale, t_send_ns)
                return frame
            if len(buffer) > MAX_FRAME_BYTES:
                text = _latin1(buffer)
                self.close()
                self._finish(command, "reply", text, stale, t_send_ns)
                raise MalformedReply(
                    f"The reply to {command} from {self._host}:{self._port} is longer than "
                    f"{MAX_FRAME_BYTES} bytes without a terminator.",
                    text=text,
                )
            # Once the deadline has passed, one receive that does not wait decides: the limit
            # measures the robot's silence, not this thread's own delay (BOARD.md ruling 28).
            # It takes everything already waiting; if that holds no frame, the reply is late.
            remaining_s = deadline - time.perf_counter()
            if remaining_s <= 0 and late_receive_done:
                self._fail_timeout(command, buffer, stale, t_send_ns, timeout_s)
            late_receive_done = remaining_s <= 0
            try:
                sock.settimeout(max(remaining_s, 0.0))
                data = sock.recv(_RECV_BYTES)
            except TimeoutError, BlockingIOError, InterruptedError:
                self._fail_timeout(command, buffer, stale, t_send_ns, timeout_s)
            except OSError as exc:
                self._fail_closed(command, buffer, stale, t_send_ns, exc)
            if not data:
                self._fail_closed(command, buffer, stale, t_send_ns, None)
            buffer += data

    def _fail_timeout(
        self, command: str, buffer: bytearray, stale: str, t_send_ns: int, timeout_s: float
    ) -> NoReturn:
        """Close, record and raise ``ReplyTimeout`` with the bytes received so far."""
        partial = bytes(buffer)
        self.close()
        self._finish(command, "timeout", _latin1(partial), stale, t_send_ns)
        raise ReplyTimeout(
            f"No reply to {command} from {self._host}:{self._port} within {timeout_s:g} s.",
            host=self._host,
            port=self._port,
            timeout_s=timeout_s,
            partial=partial,
        )

    def _fail_closed(
        self,
        command: str,
        buffer: bytearray,
        stale: str,
        t_send_ns: int,
        cause: OSError | None,
    ) -> NoReturn:
        """Close, record and raise ``ConnectionClosed`` with the bytes received so far."""
        partial = bytes(buffer)
        self.close()
        self._finish(command, "closed", _latin1(partial), stale, t_send_ns)
        error = ConnectionClosed(
            f"{self._host}:{self._port} closed the connection while waiting for the reply "
            f"to {command}.",
            host=self._host,
            port=self._port,
            partial=partial,
        )
        if cause is not None:
            raise error from cause
        raise error


class PacketStream:
    """A connection to the feedback port; cuts the stream into valid 1440-byte packets."""

    def __init__(self, host: str, port: int, *, connect_timeout_s: float = 3.0) -> None:
        """Remember the address; nothing is opened until ``connect``."""
        self._host = host
        self._port = port
        self._connect_timeout_s = connect_timeout_s
        self._sock: socket.socket | None = None
        self._resynchroniser = Resynchroniser()

    @property
    def host(self) -> str:
        """The controller address."""
        return self._host

    @property
    def port(self) -> int:
        """The TCP port."""
        return self._port

    @property
    def is_connected(self) -> bool:
        """True while the socket is open."""
        return self._sock is not None

    @property
    def resynchroniser(self) -> Resynchroniser:
        """The resynchroniser of the current connection (a new one after every connect)."""
        return self._resynchroniser

    def connect(self) -> None:
        """Open the connection (timeout ``connect_timeout_s``). No-op if already connected.

        Raises ``ConnectFailed``.
        """
        if self._sock is not None:
            return
        self._sock = _open_socket(self._host, self._port, self._connect_timeout_s)
        self._resynchroniser = Resynchroniser()
        _log.info(
            "connected to feedback %s:%d",
            self._host,
            self._port,
            extra={"host": self._host, "port": self._port},
        )

    def close(self) -> None:
        """Close the connection. Idempotent; never raises."""
        sock = self._sock
        self._sock = None
        if sock is not None:
            _close_quietly(sock)
            _log.info(
                "closed feedback connection to %s:%d",
                self._host,
                self._port,
                extra={"host": self._host, "port": self._port},
            )

    def __enter__(self) -> PacketStream:
        """Connect and return the stream."""
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Close the stream."""
        self.close()

    def _closed_error(self, cause: OSError | None) -> ConnectionClosed:
        """Close and build the ``ConnectionClosed`` to raise."""
        self.close()
        error = ConnectionClosed(
            f"{self._host}:{self._port} closed the status connection.",
            host=self._host,
            port=self._port,
        )
        if cause is not None:
            error.__cause__ = cause
        return error

    def _require_socket(self) -> socket.socket:
        """Return the open socket or raise ``ConnectionClosed``."""
        if self._sock is None:
            raise ConnectionClosed(
                f"The status connection to {self._host}:{self._port} is not open.",
                host=self._host,
                port=self._port,
            )
        return self._sock

    def receive(self, timeout_s: float) -> tuple[ReceivedChunk, list[bytes]] | None:
        """Perform one ``recv`` of up to 65,536 bytes, waiting at most ``timeout_s`` seconds.

        Returns the chunk and the valid packets it completed, or ``None`` if nothing arrived
        (the connection stays open). End of stream or a reset raises ``ConnectionClosed``.
        """
        sock = self._require_socket()
        try:
            sock.settimeout(max(timeout_s, 0.0))
            data = sock.recv(_RECV_BYTES)
        except TimeoutError, BlockingIOError, InterruptedError:
            return None
        except OSError as exc:
            raise self._closed_error(exc) from exc
        t_ns = time.perf_counter_ns()
        if not data:
            raise self._closed_error(None)
        packets = self._resynchroniser.feed(data)
        return ReceivedChunk(t_ns=t_ns, data=data), packets

    def drain(self, *, max_s: float = 0.5) -> tuple[list[ReceivedChunk], list[bytes]]:
        """Read without blocking until no bytes are immediately available, or ``max_s`` passes.

        Returns every chunk read and the valid packets they completed; an empty result is
        normal. End of stream or a reset raises ``ConnectionClosed``.
        """
        sock = self._require_socket()
        chunks: list[ReceivedChunk] = []
        packets: list[bytes] = []
        deadline = time.perf_counter() + max_s
        sock.settimeout(0.0)
        while True:
            try:
                data = sock.recv(_RECV_BYTES)
            except BlockingIOError, InterruptedError, TimeoutError:
                break
            except OSError as exc:
                raise self._closed_error(exc) from exc
            t_ns = time.perf_counter_ns()
            if not data:
                raise self._closed_error(None)
            chunks.append(ReceivedChunk(t_ns=t_ns, data=data))
            packets.extend(self._resynchroniser.feed(data))
            if time.perf_counter() >= deadline:
                break
        return chunks, packets
