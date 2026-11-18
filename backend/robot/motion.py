"""The motion port (30003): a non-blocking client that sends only ``ServoJ`` (motion.md 3).

``MotionClient`` is used by the motion thread only. ``connect`` is the only call that blocks.
"""

import logging
import socket
from typing import Final

from backend.robot.errors import (
    CommandNotAllowed,
    ConnectionClosed,
    MalformedReply,
)
from backend.robot.transport import _close_quietly, _open_socket
from backend.robot.wire import (
    MAX_FRAME_BYTES,
    TERMINATOR,
    Reply,
    command_name,
    mentions_not_tcp_mode,
    parse_reply,
)

__all__ = ["MotionClient"]

_log = logging.getLogger("cr3.robot.motion")

_RECV_BYTES: Final[int] = 4096
_MAX_RECVS: Final[int] = 16
_ALLOWED_NAME: Final[str] = "servoj"


class MotionClient:
    """A connection to the motion port that sends ``ServoJ`` and reads whatever replies arrive.

    Never waits: ``send`` makes one non-blocking send and ``drain`` only reads what is already
    there. Replies are optional and are not paired with requests (motion.md 3).
    """

    def __init__(self, host: str, port: int, *, connect_timeout_s: float = 1.0) -> None:
        """Remember the address; nothing is opened until ``connect``."""
        self._host = host
        self._port = port
        self._connect_timeout_s = connect_timeout_s
        self._sock: socket.socket | None = None
        self._rx = bytearray()
        self._sends_total = 0
        self._replies_total = 0
        self._error_replies_total = 0

    @property
    def is_connected(self) -> bool:
        """True while the socket is open."""
        return self._sock is not None

    @property
    def sends_total(self) -> int:
        """Commands written whole to the socket, over the life of this object."""
        return self._sends_total

    @property
    def replies_total(self) -> int:
        """Reply frames received, over the life of this object."""
        return self._replies_total

    @property
    def error_replies_total(self) -> int:
        """Replies with a non-zero ErrorID or mentioning "not tcp mode"."""
        return self._error_replies_total

    def connect(self) -> None:
        """Open the connection (blocking, at most ``connect_timeout_s``), then go non-blocking.

        No-op if already connected. Raises ``ConnectFailed``.
        """
        if self._sock is not None:
            return
        sock = _open_socket(self._host, self._port, self._connect_timeout_s)
        sock.settimeout(0.0)
        self._sock = sock
        self._rx = bytearray()
        _log.info(
            "connected to motion %s:%d",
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
                "closed motion connection to %s:%d",
                self._host,
                self._port,
                extra={"host": self._host, "port": self._port},
            )

    def _closed(self, message: str, *, partial: bytes = b"", sent: bool = True) -> ConnectionClosed:
        """Close and build the ``ConnectionClosed`` to raise."""
        self.close()
        return ConnectionClosed(
            message, host=self._host, port=self._port, partial=partial, sent=sent
        )

    def send(self, command: str) -> None:
        """Make one non-blocking send of ``command`` (which must be a ``ServoJ``).

        Raises ``CommandNotAllowed`` (nothing sent, socket untouched) for any other command.
        If the socket does not take the whole command in this one call, or fails, the connection
        is closed and ``ConnectionClosed`` is raised (``sent`` False when no byte was taken).
        """
        try:
            allowed = command_name(command) == _ALLOWED_NAME
        except ValueError:
            allowed = False
        # Exactly one complete command and nothing else: one "(", one ")" that is the last
        # character, and no ";". Otherwise text after the ServoJ (a second command, or junk),
        # or a ServoJ without its end, would be written to the motion port.
        whole = (
            allowed
            and command.count("(") == 1
            and command.count(")") == 1
            and command.endswith(")")
            and ";" not in command
        )
        if not whole:
            _log.warning("refused to send %s on the motion port", ascii(command))
            raise CommandNotAllowed(
                f"{command!r} is not a ServoJ; the motion port takes nothing else. "
                "Nothing was sent.",
                command=command,
            )
        try:
            payload = command.encode("ascii")
        except UnicodeEncodeError as exc:
            raise CommandNotAllowed(
                "A motion command must be ASCII text. Nothing was sent.", command=command
            ) from exc
        sock = self._sock
        if sock is None:
            raise ConnectionClosed(
                f"Cannot send to {self._host}:{self._port}: the motion link is not open.",
                host=self._host,
                port=self._port,
                sent=False,
            )
        try:
            taken = sock.send(payload)
        except BlockingIOError, InterruptedError:
            raise self._closed(
                f"{self._host}:{self._port} did not take a command (buffer full).", sent=False
            ) from None
        except OSError as exc:
            raise self._closed(f"Could not send to {self._host}:{self._port}.", sent=False) from exc
        if taken != len(payload):
            raise self._closed(
                f"{self._host}:{self._port} took only part of a command (buffer full)."
            )
        self._sends_total += 1

    def drain(self) -> tuple[Reply, ...]:
        """Read without waiting and return the reply frames completed since the last call.

        Makes at most 16 reads of 4,096 bytes. A reply with a non-zero ErrorID, or one whose
        text mentions "not tcp mode" (even if it does not parse, in which case it is returned
        with ``error_id`` -1), is counted in ``error_replies_total``; the caller decides what
        that means. End of stream or a reset raises ``ConnectionClosed``; an unparsable frame,
        or more than 65,536 bytes without a ``;``, raises ``MalformedReply``; both close the
        connection.
        """
        sock = self._sock
        if sock is None:
            raise ConnectionClosed(
                f"The motion link to {self._host}:{self._port} is not open.",
                host=self._host,
                port=self._port,
                sent=True,
            )
        peer_closed: OSError | bool = False
        for _ in range(_MAX_RECVS):
            try:
                data = sock.recv(_RECV_BYTES)
            except BlockingIOError, InterruptedError, TimeoutError:
                break
            except OSError as exc:
                peer_closed = exc
                break
            if not data:
                peer_closed = True
                break
            self._rx += data
        replies: list[Reply] = []
        while True:
            index = self._rx.find(TERMINATOR)
            if index < 0:
                break
            frame = bytes(self._rx[:index]).decode("latin-1").strip()
            del self._rx[: index + 1]
            if frame == "":
                continue  # a stray terminator carries no reply
            replies.append(self._parse(frame))
        if len(self._rx) > MAX_FRAME_BYTES:
            text = bytes(self._rx[:80]).decode("latin-1")
            self.close()
            raise MalformedReply(
                f"More than {MAX_FRAME_BYTES} bytes arrived from {self._host}:{self._port} "
                "without a terminator.",
                text=text,
            )
        if peer_closed is not False:
            error = self._closed(
                f"{self._host}:{self._port} closed the motion connection.",
                partial=bytes(self._rx),
            )
            if isinstance(peer_closed, OSError):
                raise error from peer_closed
            raise error
        return tuple(replies)

    def _parse(self, frame: str) -> Reply:
        """Parse and count one reply frame; close and raise ``MalformedReply`` if it is bad."""
        not_tcp = mentions_not_tcp_mode(frame)
        try:
            reply = parse_reply(frame)
        except MalformedReply:
            if not not_tcp:
                self.close()
                raise
            reply = Reply(error_id=-1, body="", echo="", frame=frame)
        self._replies_total += 1
        if reply.error_id != 0 or not_tcp:
            self._error_replies_total += 1
        return reply
