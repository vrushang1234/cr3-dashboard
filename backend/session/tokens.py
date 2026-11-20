"""Confirmation and plan tokens (``session.md`` 7, M4 task file section 6).

A token is ``secrets.token_urlsafe(24)`` (or, for a plan, the plan's id), held in memory only and
usable once. It is bound when issued and void when the present differs from the binding. No clock
is read here: the caller passes ``now_ns`` from ``time.perf_counter_ns()``.
"""

from __future__ import annotations

import hashlib
import json
import math
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from backend.core.config import PayloadConfig

__all__ = [
    "CONFIRMATION_ACTIONS",
    "VOID_REASONS",
    "Binding",
    "TokenStore",
    "confirmation_message",
    "params_digest",
]

TOKEN_BYTES: Final = 24
CONFIRMATION_ACTIONS: Final = frozenset({"enable", "drag_start", "gripper_home"})

# The void reasons of session.md 7, in the order redeem checks them.
VOID_REASONS: Final = (
    "unknown",
    "expired",
    "used",
    "other_client",
    "other_action",
    "session_reset",
    "arm_moved",
    "point_changed",
    "frames_changed",
)


@dataclass(frozen=True, slots=True)
class Binding:
    """What a token is bound to, and what the present is compared with when it is redeemed.

    ``frames``: user index, tool index, then both definitions (M6).
    """

    robot_id: str
    client_id: str
    action: str
    params_digest: str
    session_epoch: int
    joints_deg: tuple[float, ...]
    point_revision: int | None = None
    frames: tuple[float, ...] | None = None


def params_digest(params: Mapping[str, Any]) -> str:
    """SHA-256 (lower-case hex) of the parameters as canonical JSON."""
    text = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class _Entry:
    binding: Binding
    issued_ns: int
    lifetime_ns: int
    used: bool = False

    def live(self, now_ns: int) -> bool:
        return not self.used and not self.expired(now_ns)

    def expired(self, now_ns: int) -> bool:
        return now_ns - self.issued_ns > self.lifetime_ns


class TokenStore:
    """Issued tokens. A client has at most ``max_live_per_client`` live (unused, unexpired)
    tokens; issuing one more pushes out its oldest live token, which then reads ``unknown``.
    Used and expired tokens are remembered (up to the same number per client, oldest forgotten
    first) so that redeeming them again reports ``used`` or ``expired``."""

    def __init__(self, *, max_live_per_client: int = 64) -> None:
        if isinstance(max_live_per_client, bool) or max_live_per_client < 1:
            raise ValueError("max_live_per_client must be at least 1")
        self._max_live = max_live_per_client
        self._entries: dict[str, _Entry] = {}
        self._by_client: dict[str, dict[str, None]] = {}  # tokens in issue order

    def issue(
        self, binding: Binding, *, lifetime_s: float, now_ns: int, token: str | None = None
    ) -> str:
        """Bind and store a token; returns it. ``token`` (a plan id) is used as given if passed,
        otherwise ``secrets.token_urlsafe(24)`` is drawn. Raises ``ValueError`` for a lifetime
        that is not a positive finite number, or a given token that is already stored."""
        if not math.isfinite(lifetime_s) or lifetime_s <= 0.0:
            raise ValueError("lifetime_s must be a positive finite number of seconds")
        if token is None:
            token = secrets.token_urlsafe(TOKEN_BYTES)
            while token in self._entries:
                token = secrets.token_urlsafe(TOKEN_BYTES)
        elif token in self._entries:
            raise ValueError("this token has already been issued")
        order = self._by_client.setdefault(binding.client_id, {})
        self._prune(order, now_ns)
        self._entries[token] = _Entry(binding, now_ns, round(lifetime_s * 1e9))
        order[token] = None
        return token

    def redeem(
        self,
        token: str,
        present: Binding,
        *,
        arm_tolerance_deg: float,
        now_ns: int,
        frames_tol: float = 0.0,
    ) -> str | None:
        """``None``: the token is valid and is now used. Otherwise the first void reason of
        ``session.md`` 7, checked in the table's order; the token is then not consumed.

        ``frames_tol``: the frame indices are compared exactly and each frame component within
        this tolerance, as ``frames_match`` compares a point's frames (BOARD.md ruling 129(f))."""
        if not math.isfinite(arm_tolerance_deg) or arm_tolerance_deg < 0.0:
            raise ValueError("arm_tolerance_deg must be a non-negative finite number")
        entry = self._entries.get(token) if isinstance(token, str) else None
        if entry is None:
            return "unknown"
        if entry.expired(now_ns):
            return "expired"
        if entry.used:
            return "used"
        bound = entry.binding
        if present.client_id != bound.client_id:
            return "other_client"
        if (
            present.robot_id != bound.robot_id
            or present.action != bound.action
            or present.params_digest != bound.params_digest
        ):
            return "other_action"
        if present.session_epoch != bound.session_epoch:
            return "session_reset"
        if _arm_moved(bound.joints_deg, present.joints_deg, arm_tolerance_deg):
            return "arm_moved"
        if present.point_revision != bound.point_revision:
            return "point_changed"
        if _frames_changed(bound.frames, present.frames, frames_tol):
            return "frames_changed"
        entry.used = True
        return None

    def _prune(self, order: dict[str, None], now_ns: int) -> None:
        """Make room for one more live token of this client and bound the remembered dead
        ones."""
        live = [t for t in order if self._entries[t].live(now_ns)]
        dead = [t for t in order if not self._entries[t].live(now_ns)]
        for token in live[: max(0, len(live) - self._max_live + 1)]:
            self._forget(order, token)
        for token in dead[: max(0, len(dead) - self._max_live)]:
            self._forget(order, token)

    def _forget(self, order: dict[str, None], token: str) -> None:
        del order[token]
        del self._entries[token]


def _arm_moved(bound: tuple[float, ...], present: tuple[float, ...], tol_deg: float) -> bool:
    if len(bound) != len(present):
        return True
    # "not <=" so that a NaN on either side counts as moved.
    return any(not abs(p - b) <= tol_deg for b, p in zip(bound, present, strict=True))


def _frames_changed(
    bound: tuple[float, ...] | None, present: tuple[float, ...] | None, tol: float
) -> bool:
    """``Binding.frames`` differ: one is missing, the lengths or an index (the first two values)
    differ, or a definition component differs by more than ``tol`` (a NaN counts as changed)."""
    if bound is None or present is None:
        return bound is not present
    if len(bound) != len(present) or bound[:2] != present[:2]:
        return True
    return any(not abs(p - b) <= tol for b, p in zip(bound[2:], present[2:], strict=True))


def _human_number(value: float) -> str:
    """Fixed notation with trailing zeros removed: 1.3 -> "1.3", 60.0 -> "60", -0.0 -> "0"."""
    text = format(float(value), ".6f").rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def confirmation_message(action: str, *, payload: PayloadConfig) -> str:
    """The dialog text of ``session.md`` 7 for a confirmation action. Raises ``ValueError`` for
    an action that needs no confirmation."""
    if action == "enable":
        x_mm, y_mm, z_mm = payload.center_mm
        return (
            "Enable the arm? It will hold its position under power. "
            f"Payload {_human_number(payload.mass_kg)} kg at ({_human_number(x_mm)}, "
            f"{_human_number(y_mm)}, {_human_number(z_mm)}) mm will be set. "
            "Keep clear of the arm and keep the E-stop within reach."
        )
    if action == "drag_start":
        return (
            "Turn on drag mode? The arm will move freely under your hand. "
            "Keep a hand on the arm before you confirm."
        )
    if action == "gripper_home":
        return (
            "Home the gripper? The jaws will open fully. Anything it is holding will be released."
        )
    raise ValueError(f"The action {action!r} needs no confirmation.")
