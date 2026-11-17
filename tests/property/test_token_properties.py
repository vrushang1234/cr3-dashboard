"""Property tests of the confirmation tokens (T4.11; PLAN.md item 17)."""

from __future__ import annotations

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from backend.session.tokens import Binding, TokenStore, params_digest

NS = 1_000_000_000
TOLERANCE_DEG = 0.5

joints = st.tuples(*[st.floats(-170.0, 170.0, allow_nan=False)] * 6)
params = st.dictionaries(
    st.sampled_from(["mass_kg", "center_mm", "x"]), st.integers(0, 5), max_size=3
)
bindings = st.builds(
    Binding,
    robot_id=st.sampled_from(["r0", "r1"]),
    client_id=st.sampled_from(["a", "b"]),
    action=st.sampled_from(["enable", "drag_start", "gripper_home"]),
    params_digest=params.map(params_digest),
    session_epoch=st.integers(0, 3),
    joints_deg=joints,
)


@given(bindings, bindings, st.integers(0, 40 * NS), st.integers(1, 5))
def test_a_token_redeems_at_most_once_and_only_for_the_binding_it_was_issued_to(
    issued: Binding, present: Binding, age_ns: int, attempts: int
) -> None:
    store = TokenStore()
    token = store.issue(issued, lifetime_s=30.0, now_ns=0)
    redeemed = 0
    for _ in range(attempts):
        reason = store.redeem(token, present, arm_tolerance_deg=TOLERANCE_DEG, now_ns=age_ns)
        if reason is None:
            redeemed += 1
            same_arm = all(
                abs(a - b) <= TOLERANCE_DEG
                for a, b in zip(issued.joints_deg, present.joints_deg, strict=True)
            )
            assert age_ns <= 30 * NS
            assert present.client_id == issued.client_id
            assert present.action == issued.action
            assert present.params_digest == issued.params_digest
            assert present.session_epoch == issued.session_epoch
            assert same_arm
    assert redeemed <= 1


@given(bindings, joints, st.floats(0.6, 90.0), st.integers(0, 5))
def test_a_moved_arm_voids_the_token(
    issued: Binding, other_joints: tuple[float, ...], delta: float, joint: int
) -> None:
    store = TokenStore()
    token = store.issue(issued, lifetime_s=30.0, now_ns=0)
    moved = list(issued.joints_deg)
    moved[joint] += delta
    present = replace(issued, joints_deg=tuple(moved))
    assert store.redeem(token, present, arm_tolerance_deg=TOLERANCE_DEG, now_ns=NS) == "arm_moved"
    del other_joints


@given(bindings, st.sampled_from(["client_id", "action", "session_epoch", "robot_id"]))
def test_another_client_action_epoch_or_robot_never_redeems(issued: Binding, field: str) -> None:
    store = TokenStore()
    token = store.issue(issued, lifetime_s=30.0, now_ns=0)
    current = getattr(issued, field)
    other = current + 1 if isinstance(current, int) else current + "-x"
    present = replace(issued, **{field: other})
    assert store.redeem(token, present, arm_tolerance_deg=TOLERANCE_DEG, now_ns=NS) is not None
    # and the failed attempt did not use it up
    assert store.redeem(token, issued, arm_tolerance_deg=TOLERANCE_DEG, now_ns=NS) is None


@given(st.lists(st.sampled_from(["a", "b"]), min_size=1, max_size=200))
def test_no_client_ever_has_more_than_64_live_tokens(owners: list[str]) -> None:
    store = TokenStore()
    base = Binding("r0", "a", "enable", params_digest({}), 0, (0.0,) * 6)
    issued: list[tuple[str, str]] = []
    for i, owner in enumerate(owners):
        issued.append(
            (owner, store.issue(replace(base, client_id=owner), lifetime_s=30.0, now_ns=i))
        )
    live = {"a": 0, "b": 0}
    for owner, token in issued:
        reason = store.redeem(
            token, replace(base, client_id=owner), arm_tolerance_deg=TOLERANCE_DEG, now_ns=10**6
        )
        if reason is None:
            live[owner] += 1
        else:
            assert reason == "unknown"
    assert live["a"] <= 64
    assert live["b"] <= 64
    # the newest 64 of each client survive
    for owner in ("a", "b"):
        total = sum(1 for o in owners if o == owner)
        assert live[owner] == min(total, 64)
