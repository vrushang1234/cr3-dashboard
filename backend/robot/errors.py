"""The exception hierarchy of ``backend.robot`` (docs/architecture/README.md section 6).

Every error raised on purpose by this package derives from :class:`RobotError`. Messages are one
sentence a person at the bench can act on; they name the host and port, or the command.
"""

from typing import Literal

__all__ = [
    "AlarmTableError",
    "CommandNotAllowed",
    "CommandRejected",
    "ConnectFailed",
    "ConnectionClosed",
    "EchoMismatch",
    "FeedbackFormatError",
    "MalformedReply",
    "NotInTcpMode",
    "ProtocolError",
    "ReplyTimeout",
    "RobotError",
    "StreamStalled",
    "TransportError",
]


class RobotError(Exception):
    """Base class of every error raised by backend.robot."""


class TransportError(RobotError):
    """A socket-level problem on the connection to ``host:port``."""

    host: str
    port: int

    def __init__(self, message: str, *, host: str, port: int) -> None:
        """Record the message and the address of the connection that failed."""
        super().__init__(message)
        self.host = host
        self.port = port


class ConnectFailed(TransportError):
    """The TCP connection could not be opened.

    ``reason`` is ``"refused"`` (ConnectionRefusedError), ``"timeout"`` (TimeoutError) or
    ``"unreachable"`` (any other OSError).
    """

    reason: Literal["refused", "timeout", "unreachable"]

    def __init__(
        self,
        message: str,
        *,
        host: str,
        port: int,
        reason: Literal["refused", "timeout", "unreachable"],
    ) -> None:
        """Record the message, the address and the reason the connection failed."""
        super().__init__(message, host=host, port=port)
        self.reason = reason


class ConnectionClosed(TransportError):
    """The peer closed or reset the connection.

    ``partial`` holds the bytes received since the last complete frame (``b""`` if none).
    ``sent`` is False when the request was never written (exchange outcome ``send_failed``).
    """

    partial: bytes
    sent: bool

    def __init__(
        self, message: str, *, host: str, port: int, partial: bytes = b"", sent: bool = True
    ) -> None:
        """Record the message, the address, the bytes received and whether the request went out."""
        super().__init__(message, host=host, port=port)
        self.partial = bytes(partial)
        self.sent = sent


class ReplyTimeout(TransportError):
    """No complete reply arrived within ``timeout_s`` seconds of sending the request.

    ``partial`` holds whatever bytes had arrived by then.
    """

    partial: bytes
    timeout_s: float

    def __init__(
        self, message: str, *, host: str, port: int, timeout_s: float, partial: bytes = b""
    ) -> None:
        """Record the message, the address, the timeout in seconds and the bytes received."""
        super().__init__(message, host=host, port=port)
        self.timeout_s = timeout_s
        self.partial = bytes(partial)


class StreamStalled(TransportError):
    """The feedback stream sent nothing for ``timeout_s`` seconds (raised by the server, M2)."""

    timeout_s: float

    def __init__(self, message: str, *, host: str, port: int, timeout_s: float) -> None:
        """Record the message, the address and the quiet interval in seconds."""
        super().__init__(message, host=host, port=port)
        self.timeout_s = timeout_s


class ProtocolError(RobotError):
    """The peer sent something the protocol specification does not allow."""


class MalformedReply(ProtocolError):
    """A reply, or a value inside it, could not be parsed. ``text`` is what was received."""

    text: str

    def __init__(self, message: str, *, text: str) -> None:
        """Record the message and the offending text."""
        super().__init__(message)
        self.text = text


class EchoMismatch(ProtocolError):
    """The echo in a reply does not belong to the request that was sent."""

    sent: str
    echo: str

    def __init__(self, message: str, *, sent: str, echo: str) -> None:
        """Record the message, the request sent and the echo received."""
        super().__init__(message)
        self.sent = sent
        self.echo = echo


class FeedbackFormatError(ProtocolError):
    """A feedback packet is not a valid 1440-byte packet."""


class CommandRejected(RobotError):
    """The controller answered ``command`` with a non-zero ErrorID."""

    error_id: int
    body: str
    command: str

    def __init__(self, message: str, *, error_id: int, body: str, command: str) -> None:
        """Record the message, the ErrorID, the reply body and the command."""
        super().__init__(message)
        self.error_id = error_id
        self.body = body
        self.command = command


class NotInTcpMode(RobotError):
    """The controller refuses TCP control (protocol.md section 3.7).

    ``form`` is ``"closed"`` (form A: the connection was closed without a reply) or
    ``"error_reply"`` (form B: the reply mentions "not tcp mode"). ``text`` is the received text,
    ``""`` for form A.
    """

    form: Literal["closed", "error_reply"]
    text: str

    def __init__(
        self, message: str, *, form: Literal["closed", "error_reply"], text: str = ""
    ) -> None:
        """Record the message, the form and the received text."""
        super().__init__(message)
        self.form = form
        self.text = text


class CommandNotAllowed(RobotError):
    """The command is outside the client's allow-list; nothing was sent."""

    command: str

    def __init__(self, message: str, *, command: str) -> None:
        """Record the message and the refused command."""
        super().__init__(message)
        self.command = command


class AlarmTableError(RobotError):
    """The vendor alarm tables could not be read."""
