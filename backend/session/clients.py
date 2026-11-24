"""Client clock offsets and the registry of connected clients (``session.md`` 4)."""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Hashable
from typing import Final, Literal

Channel = Literal["telemetry", "control"]
CHANNELS: Final[tuple[Channel, ...]] = ("telemetry", "control")

_WINDOW_MS: Final = 30_000.0
_SYNC_MESSAGES: Final = 5

CLIENT_ID_MAX_CHARS: Final = 64
_CLIENT_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")


def valid_client_id(value: object) -> bool:
    """True for a ``client_id`` the server takes: 1 to 64 characters out of ASCII letters,
    digits, ``-`` and ``_`` (``session.md`` 4, BOARD.md ruling 187(h))."""
    return isinstance(value, str) and _CLIENT_ID.fullmatch(value) is not None


class ClockOffset:
    """Per connection: ``off = receive time - t_ms``; ``age_ms = off - min(off)`` over 30 s."""

    def __init__(self) -> None:
        # (rx_ms, off_ms) with off strictly increasing from the left: a sliding-window minimum.
        self._window: deque[tuple[float, float]] = deque()
        self._last_t_ms: float | None = None
        self._count = 0

    def age_ms(self, t_client_ms: float, t_rx_ns: int) -> float:
        """Age of a message. Raises ``ValueError`` if ``t_client_ms`` is missing, not finite or
        lower than the previous one on this connection (the message is then not counted)."""
        if (
            t_client_ms is None
            or isinstance(t_client_ms, bool)
            or not isinstance(t_client_ms, int | float)
            or not math.isfinite(t_client_ms)
        ):
            raise ValueError("t_ms is missing or not a finite number")
        if self._last_t_ms is not None and t_client_ms < self._last_t_ms:
            raise ValueError("t_ms went backwards")
        rx_ms = t_rx_ns / 1e6
        off = rx_ms - float(t_client_ms)
        while self._window and self._window[-1][1] >= off:
            self._window.pop()
        self._window.append((rx_ms, off))
        while self._window and self._window[0][0] < rx_ms - _WINDOW_MS:
            self._window.popleft()
        self._last_t_ms = float(t_client_ms)
        self._count += 1
        return off - self._window[0][1]

    @property
    def synced(self) -> bool:
        """True once five messages have been received on the connection."""
        return self._count >= _SYNC_MESSAGES


class ClientRegistry:
    """Which clients are connected, with at most one connection per channel per client.

    Connections are opaque handles chosen by the caller. A new connection for a client that
    already has one on the same channel replaces it; ``connect`` returns the old handle so the
    caller can close it with 4410. Used from the event loop only.
    """

    def __init__(self) -> None:
        self._connections: dict[Channel, dict[str, Hashable]] = {c: {} for c in CHANNELS}
        self._order: dict[str, int] = {}
        self._next = 0

    @staticmethod
    def label(client_id: str) -> str:
        """``tab-`` plus the first four characters of the id."""
        return "tab-" + client_id[:4]

    def connect(self, client_id: str, channel: Channel, connection: Hashable) -> Hashable | None:
        """Register a connection that has completed ``hello``. Returns the one it replaced."""
        previous = self._connections[channel].get(client_id)
        self._connections[channel][client_id] = connection
        if client_id not in self._order:
            self._order[client_id] = self._next
            self._next += 1
        return previous

    def disconnect(self, client_id: str, channel: Channel, connection: Hashable) -> bool:
        """Remove the connection if it is still the client's current one on that channel."""
        if self._connections[channel].get(client_id) is not connection:
            return False
        del self._connections[channel][client_id]
        if not any(client_id in self._connections[c] for c in CHANNELS):
            self._order.pop(client_id, None)
        return True

    def count(self, channel: Channel | None = None) -> int:
        """Connections on one channel, or on all channels."""
        if channel is not None:
            return len(self._connections[channel])
        return sum(len(self._connections[c]) for c in CHANNELS)

    def client_count(self) -> int:
        """Distinct clients with at least one connection."""
        return len(self._order)

    def has_client(self, client_id: str) -> bool:
        return client_id in self._order

    def labels(self) -> tuple[str, ...]:
        """Labels of connected clients, oldest first."""
        return tuple(self.label(cid) for cid in sorted(self._order, key=self._order.__getitem__))

    @property
    def attended(self) -> bool:
        """True while at least one connection is open."""
        return bool(self._order)
