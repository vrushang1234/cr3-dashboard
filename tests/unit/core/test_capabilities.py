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
from backend.session.phase_lock import grant_for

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


# core.md 3.1; M6 section 6: drag joins jog, step and goto (the limit-margin rule needs the limits).
NEEDS_LIMITS = (Capability.JOG, Capability.STEP, Capability.GOTO, Capability.DRAG)
MOTION = (Capability.JOG, Capability.STEP, Capability.GOTO)


@pytest.mark.parametrize("cap", NEEDS_LIMITS)
def test_motion_capabilities_need_joint_limits(cap: Capability) -> None:
    result = statuses(limits_configured=False)
    assert result[cap].reason == "limits_not_configured"
    assert result[cap].available is False
    assert result[cap].unlocked is True
    assert result[cap].message == (
        "The joint limits are not configured; set joint_limits_deg in config.yaml."
    )
    for other in (
        Capability.MONITOR,
        Capability.RECORD,
        Capability.POWER,
        Capability.POINTS,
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
                elif cap in NEEDS_LIMITS and not limits:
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


# -- M6 (T6.5): drag and gripper under the phase lock (core.md 3.1; session.md 8.2) --------------

PHASE_4 = (Capability.POINTS, Capability.GOTO, Capability.DRAG, Capability.GRIPPER)
PHASE_3_GRANT = frozenset(c for c, phase in CAPABILITY_PHASE.items() if phase <= 3)


@pytest.mark.parametrize("passed", [None, 0, 1, 2, 3, 4])
def test_drag_and_gripper_follow_the_grant_of_session_md_8_2(passed: int | None) -> None:
    """Unlocked on a real robot only once ``passed >= 3``; ``phase_locked`` before that."""
    granted = grant_for(passed, simulated=False)
    result = statuses(granted=granted, passed=passed)
    for cap in (Capability.DRAG, Capability.GRIPPER):
        if passed is not None and passed >= 3:
            assert (result[cap].unlocked, result[cap].available) == (True, True), cap
        else:
            assert result[cap].reason == "phase_locked", (cap, passed)
            assert (result[cap].unlocked, result[cap].available) == (False, False)
            done = "none" if passed is None else str(passed)
            assert result[cap].message == (
                f"Locked until phase 3 has passed on this robot (passed so far: {done})."
            )


def test_a_real_robot_with_the_phase_3_grant_only_has_drag_and_gripper_locked() -> None:
    """Phase 3's capabilities granted, Phase 4's not: the four of Phase 4 are ``phase_locked``,
    whatever the limits, the end effector or the recorded level say."""
    for passed, has_ee, limits in itertools.product((2, 3, 4), (True, False), (True, False)):
        result = statuses(
            granted=PHASE_3_GRANT, passed=passed, has_end_effector=has_ee, limits_configured=limits
        )
        for cap in PHASE_4:
            assert result[cap].reason == "phase_locked", (cap, passed, has_ee, limits)
            assert result[cap].available is False
            assert result[cap].unlocked is False
        assert result[Capability.JOG].unlocked is True


def test_a_simulated_robot_has_drag_and_gripper_without_a_grant() -> None:
    result = statuses(granted=frozenset(), passed=None, simulated=True)
    for cap in (Capability.DRAG, Capability.GRIPPER):
        assert (result[cap].unlocked, result[cap].available, result[cap].reason) == (
            True,
            True,
            None,
        )
    # The other reasons still apply to a simulated robot.
    result = statuses(granted=frozenset(), passed=None, simulated=True, limits_configured=False)
    assert result[Capability.DRAG].reason == "limits_not_configured"
    result = statuses(granted=frozenset(), passed=None, simulated=True, has_end_effector=False)
    assert result[Capability.GRIPPER].reason == "no_end_effector"


def test_drag_without_joint_limits_is_unavailable_and_unchanged_otherwise() -> None:
    """M6 section 6, criterion 5. Proven by breaking the product: with ``Capability.DRAG``
    removed from ``_NEEDS_LIMITS`` in ``capabilities.py`` this test fails."""
    result = statuses(limits_configured=False)
    assert result[Capability.DRAG].reason == "limits_not_configured"
    assert result[Capability.DRAG].available is False
    assert statuses()[Capability.DRAG].reason is None
    # The order of the reasons: phase_locked and not_implemented come first.
    locked = statuses(limits_configured=False, granted=PHASE_3_GRANT, passed=2)
    assert locked[Capability.DRAG].reason == "phase_locked"
    absent = statuses(limits_configured=False, implemented=frozenset())
    assert absent[Capability.DRAG].reason == "not_implemented"


@pytest.mark.parametrize("cap", list(Capability))
def test_the_phase_lock_is_never_bypassed_exhaustively(cap: Capability) -> None:
    """Every combination of the inputs that decide a capability's reason, with the other
    capabilities' membership varied: a real robot without the grant is never available, and the
    reason is the first of core.md 3.1 that applies."""
    others = [c for c in Capability if c is not cap]
    for own_impl, own_grant, has_ee, limits, simulated, refused, mask in itertools.product(
        (True, False),
        (True, False),
        (True, False),
        (True, False),
        (True, False),
        (True, False),
        (0, 0b10101010, 0b01010101, 0b11111111),
    ):
        rest = frozenset(c for i, c in enumerate(others) if mask >> i & 1)
        implemented = rest | ({cap} if own_impl else set())
        granted = rest | ({cap} if own_grant else set())
        status = statuses(
            implemented=implemented,
            granted=granted,
            has_end_effector=has_ee,
            limits_configured=limits,
            passed=2,
            simulated=simulated,
            motion_refused=refused,
        )[cap]
        where = (cap, own_impl, own_grant, has_ee, limits, simulated, refused, mask)
        assert status.unlocked == (simulated or own_grant), where
        if not simulated and not own_grant:
            assert status.available is False, where
            assert status.reason in ("not_implemented", "phase_locked"), where
        if not own_impl:
            expected: str | None = "not_implemented"
        elif not (simulated or own_grant):
            expected = "phase_locked"
        elif cap is Capability.GRIPPER and not has_ee:
            expected = "no_end_effector"
        elif cap in NEEDS_LIMITS and not limits:
            expected = "limits_not_configured"
        elif cap in MOTION and refused:
            expected = "calibration_inconsistent"
        elif cap is Capability.DRAG and refused:
            # Not specified whether drag counts as a motion capability for a refused calibration
            # (core.md 3.1 / motion.md 16; reported): either answer, but never a phase-lock bypass.
            assert status.reason in (None, "calibration_inconsistent"), where
            continue
        else:
            expected = None
        assert status.reason == expected, where
        assert status.available == (expected is None), where
