"""Register rules of the DH Robotics AG-105-145 gripper (gripper.md sections 1, 3 and 6).

Pure and standard library only. ``opening_to_register`` and ``register_to_opening`` are the only
functions that know which way the register runs.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "GRASP_NAMES",
    "READABLE",
    "REG_ACTUAL_POSITION",
    "REG_FORCE",
    "REG_GRIP_STATE",
    "REG_INITIALISE",
    "REG_INIT_DIRECTION",
    "REG_INIT_STATE",
    "REG_POSITION",
    "WRITABLE",
    "GripperStatus",
    "check_read",
    "check_write",
    "decode_status",
    "direction_finding",
    "opening_to_register",
    "register_to_opening",
]

REG_INITIALISE: Final = 256
REG_FORCE: Final = 257
REG_POSITION: Final = 259
REG_INIT_STATE: Final = 512
REG_GRIP_STATE: Final = 513
REG_ACTUAL_POSITION: Final = 514
REG_INIT_DIRECTION: Final = 769

READABLE: Final[frozenset[int]] = frozenset(
    {
        REG_INITIALISE,
        REG_FORCE,
        REG_POSITION,
        REG_INIT_STATE,
        REG_GRIP_STATE,
        REG_ACTUAL_POSITION,
        REG_INIT_DIRECTION,
    }
)
WRITABLE: Final[Mapping[int, range]] = {
    REG_INITIALISE: range(1, 2),
    REG_FORCE: range(20, 101),
    REG_POSITION: range(1001),
}
GRASP_NAMES: Final = ("moving", "at_target", "holding", "dropped")

_FULL_STROKE: Final = 1000


@dataclass(frozen=True, slots=True)
class GripperStatus:
    """The gripper's state from registers 512 to 514."""

    initialised: bool
    grasp: Literal["moving", "at_target", "holding", "dropped"]
    opening_permille: int
    register_position: int


def _permille(value: int, what: str) -> int:
    """Return ``value`` if it is an integer from 0 to 1000, else raise ``ValueError``."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _FULL_STROKE:
        raise ValueError(f"{what} must be an integer from 0 to 1000, got {value!r}")
    return value


def opening_to_register(opening_permille: int, *, open_at_1000: bool) -> int:
    """Register value for an opening (0 closed, 1000 open)."""
    opening = _permille(opening_permille, "opening_permille")
    return opening if open_at_1000 else _FULL_STROKE - opening


def register_to_opening(register: int, *, open_at_1000: bool) -> int:
    """Opening (0 closed, 1000 open) for a position register value."""
    value = _permille(register, "register")
    return value if open_at_1000 else _FULL_STROKE - value


def check_read(address: int, count: int) -> None:
    """Raise ``ValueError`` unless every register from ``address`` for ``count`` registers is
    in ``READABLE``.
    """
    if (
        isinstance(address, bool)
        or isinstance(count, bool)
        or not isinstance(address, int)
        or not isinstance(count, int)
        or count < 1
    ):
        raise ValueError("address and count must be integers and count at least 1")
    for register in range(address, address + count):
        if register not in READABLE:
            raise ValueError(f"register {register} is not one this project reads")


def check_write(address: int, value: int) -> None:
    """Raise ``ValueError`` unless ``value`` may be written to register ``address``."""
    if (
        isinstance(address, bool)
        or isinstance(value, bool)
        or not isinstance(address, int)
        or not isinstance(value, int)
    ):
        raise ValueError("address and value must be integers")
    allowed = WRITABLE.get(address)
    if allowed is None:
        raise ValueError(f"register {address} is not one this project writes")
    if value not in allowed:
        raise ValueError(f"{value} is not a value this project writes to register {address}")


def decode_status(values: Sequence[int], *, open_at_1000: bool) -> GripperStatus:
    """Decode the three values of registers 512 to 514; ``ValueError`` if any is out of range."""
    if isinstance(values, (str, bytes)) or len(values) != 3:
        raise ValueError("decode_status needs the three values of registers 512 to 514")
    init_state, grip_state, position = values
    # Register values are integers: 0.0 is not 0 here, and True is not 1.
    if type(init_state) is not int or init_state not in (0, 1):
        raise ValueError(f"initialisation state {init_state!r} is not 0 or 1")
    if type(grip_state) is not int or grip_state not in (0, 1, 2, 3):
        raise ValueError(f"gripper state {grip_state!r} is not 0 to 3")
    opening = register_to_opening(position, open_at_1000=open_at_1000)
    return GripperStatus(
        initialised=init_state == 1,
        grasp=GRASP_NAMES[grip_state],
        opening_permille=opening,
        register_position=position,
    )


def direction_finding(
    register_position: int, *, end_band: int = 50
) -> Literal["open_at_1000", "open_at_0", "no_end"]:
    """Which way the register runs, from the position after a home that opens (gripper.md 7)."""
    position = _permille(register_position, "register_position")
    if position >= _FULL_STROKE - end_band:
        return "open_at_1000"
    if position <= end_band:
        return "open_at_0"
    return "no_end"
