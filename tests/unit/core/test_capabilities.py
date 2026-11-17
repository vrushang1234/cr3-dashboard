"""T2.1 criterion 7: capability_statuses against core.md 3.1."""

from __future__ import annotations

import itertools
from dataclasses import FrozenInstanceError

import pytest

from backend.core.capabilities import (
    ALL_CAPABILITIES,
    CAPABILITY_PHASE,
    Capability,
    CapabilityStatus,
    capability_statuses,
)

TABLE = [
    ("monitor", 1),
    ("record", 1),
    ("power", 2),
    ("jog", 3),
    ("step", 3),
    ("points", 4),
    ("goto", 4),
    ("drag", 4),
    ("gripper", 4),
]
ORDER = [Capability(name) for name, _ in TABLE]


def statuses(**kwargs: object) -> dict[Capability, CapabilityStatus]:
    defaults: dict[str, object] = {
        "implemented": ALL_CAPABILITIES,
        "granted": ALL_CAPABILITIES,
        "has_end_effector": True,
        "limits_configured": True,
        "passed": 4,
        "simulated": False,
    }
    defaults.update(kwargs)
    result = capability_statuses(**defaults)  # type: ignore[arg-type]
    return {s.capability: s for s in result}


def test_the_enum_and_phase_table() -> None:
    assert [c.value for c in Capability] == [name for name, _ in TABLE]
    assert {c.value: phase for c, phase in CAPABILITY_PHASE.items()} == dict(TABLE)
    assert frozenset(Capability) == ALL_CAPABILITIES


def test_all_nine_come_back_in_table_order() -> None:
    result = capability_statuses(
        implemented=ALL_CAPABILITIES,
        granted=ALL_CAPABILITIES,
        has_end_effector=True,
        limits_configured=True,
        passed=4,
        simulated=False,
    )
    assert [s.capability for s in result] == ORDER
    assert [s.phase for s in result] == [p for _, p in TABLE]
    assert all(isinstance(s.message, str) for s in result)


def test_everything_available() -> None:
    for status in statuses().values():
        assert (status.implemented, status.unlocked, status.available) == (True, True, True)
        assert status.reason is None


def test_not_implemented_comes_first() -> None:
    result = statuses(implemented=frozenset({Capability.MONITOR}), granted=frozenset())
    assert result[Capability.MONITOR].implemented is True
    assert result[Capability.MONITOR].reason == "phase_locked"
    assert result[Capability.POWER].reason == "not_implemented"
    assert result[Capability.POWER].available is False
    assert result[Capability.POWER].implemented is False


def test_phase_locked_when_not_granted() -> None:
    result = statuses(granted=frozenset({Capability.MONITOR, Capability.RECORD}), passed=0)
    for cap in (Capability.MONITOR, Capability.RECORD):
        assert result[cap].unlocked
        assert result[cap].available
    for cap in ORDER[2:]:
        status = result[cap]
        assert (status.unlocked, status.available, status.reason) == (False, False, "phase_locked")
        assert status.implemented is True


def test_simulated_robot_has_everything_unlocked() -> None:
    result = statuses(granted=frozenset(), passed=None, simulated=True)
    assert all(s.unlocked and s.available for s in result.values())


def test_gripper_needs_an_end_effector_after_the_other_reasons() -> None:
    result = statuses(has_end_effector=False)
    assert result[Capability.GRIPPER].reason == "no_end_effector"
    assert result[Capability.GRIPPER].available is False
    assert result[Capability.GRIPPER].implemented
    assert result[Capability.GRIPPER].unlocked
    assert result[Capability.DRAG].available
    locked = statuses(has_end_effector=False, granted=frozenset())
    assert locked[Capability.GRIPPER].reason == "phase_locked"
    unimplemented = statuses(has_end_effector=False, implemented=frozenset())
    assert unimplemented[Capability.GRIPPER].reason == "not_implemented"


@pytest.mark.parametrize("cap", [Capability.JOG, Capability.STEP, Capability.GOTO])
def test_motion_capabilities_need_joint_limits(cap: Capability) -> None:
    result = statuses(limits_configured=False)
    assert result[cap].reason == "limits_not_configured"
    assert result[cap].available is False
    for other in (
        Capability.MONITOR,
        Capability.RECORD,
        Capability.POWER,
        Capability.POINTS,
        Capability.DRAG,
        Capability.GRIPPER,
    ):
        assert result[other].available


def test_limits_do_not_matter_when_locked() -> None:
    result = statuses(limits_configured=False, granted=frozenset())
    assert result[Capability.JOG].reason == "phase_locked"


def test_exhaustive_reason_rule() -> None:
    caps = list(Capability)
    for impl_bits, grant_bits in itertools.product(range(0, 512, 37), range(0, 512, 41)):
        implemented = frozenset(c for i, c in enumerate(caps) if impl_bits >> i & 1)
        granted = frozenset(c for i, c in enumerate(caps) if grant_bits >> i & 1)
        for has_ee, limits in itertools.product((True, False), repeat=2):
            result = statuses(
                implemented=implemented,
                granted=granted,
                has_end_effector=has_ee,
                limits_configured=limits,
            )
            for cap, status in result.items():
                if cap not in implemented:
                    expected = "not_implemented"
                elif cap not in granted:
                    expected = "phase_locked"
                elif cap is Capability.GRIPPER and not has_ee:
                    expected = "no_end_effector"
                elif cap in (Capability.JOG, Capability.STEP, Capability.GOTO) and not limits:
                    expected = "limits_not_configured"
                else:
                    expected = None
                assert status.reason == expected, (cap, implemented, granted, has_ee, limits)
                assert status.available == (expected is None)
                assert status.implemented == (cap in implemented)
                assert status.unlocked == (cap in granted)


def test_status_is_frozen() -> None:
    status = statuses()[Capability.MONITOR]
    with pytest.raises(FrozenInstanceError):
        status.available = False  # type: ignore[misc]
