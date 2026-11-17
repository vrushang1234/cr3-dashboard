"""Property tests of the state derivation (core.md 7.2) against an oracle of the table."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from backend.core.snapshot import LinkState, LinkStatus
from backend.core.state_machine import RobotState, StateInputs, derive_state

S = RobotState


def link(port: str, state: LinkState, reason: str | None) -> LinkStatus:
    return LinkStatus(port, state, reason, 0, 0, None)  # type: ignore[arg-type]


dashboard_reasons = st.sampled_from(
    [None, "refused", "timeout", "closed", "tcp_mode_closed", "tcp_mode_reply", "phase_locked"]
)
inputs_strategy = st.builds(
    StateInputs,
    dashboard=st.builds(
        link,
        st.just("dashboard"),
        st.sampled_from(list(LinkState)),
        dashboard_reasons,
    ),
    feedback_link=st.builds(
        link,
        st.just("feedback"),
        st.sampled_from(list(LinkState)),
        st.sampled_from([None, "refused", "stream_stalled", "stream_invalid"]),
    ),
    robot_type_ok=st.booleans(),
    robot_mode=st.integers(0, 12),
    error_status=st.sampled_from([0, 1]),
    run_queued_cmd=st.sampled_from([0, 1]),
    session_enabled=st.booleans(),
    stop_latched=st.booleans(),
    stop_cause=st.sampled_from([None, "operator", "stalled"]),
    external_latched=st.booleans(),
    external_reason=st.sampled_from([None, "disabled_elsewhere", "moved_during_session"]),
    drag_ours=st.booleans(),
    stream_active=st.booleans(),
    queue_move_active=st.booleans(),
    in_settle_time=st.booleans(),
)


def oracle(i: StateInputs) -> tuple[RobotState, str | None]:
    """core.md 7.2, rule by rule, written independently of the implementation."""
    if i.dashboard.state is not LinkState.UP or i.feedback_link.state is not LinkState.UP:
        reason = (
            i.dashboard.reason if i.dashboard.state is not LinkState.UP else i.feedback_link.reason
        )
        if i.dashboard.reason in ("tcp_mode_closed", "tcp_mode_reply"):
            return S.NOT_IN_TCP_MODE, reason
        return S.DISCONNECTED, reason
    mode = i.robot_mode
    if not i.robot_type_ok:
        return S.WRONG_ROBOT, None
    if mode == 9 or i.error_status == 1:
        return S.ERROR, None
    if i.external_latched:
        return S.EXTERNAL_CONTROL, i.external_reason
    if mode == 3:
        return S.POWERED_OFF, None
    if mode == 1:
        return S.POWERING_ON, None
    if mode == 4:
        return S.DISABLED, None
    if mode not in (5, 6, 7, 10):
        reason = {2: "mode_brake_open", 8: "mode_recording", 11: "mode_jog"}.get(
            mode, "mode_unknown"
        )
        return S.EXTERNAL_CONTROL, reason
    if i.stop_latched:
        return S.STOP_LATCHED, i.stop_cause
    if mode == 6:
        if i.drag_ours:
            return S.DRAG, None
        return S.EXTERNAL_CONTROL, "drag_started_elsewhere"
    if mode == 10 or (i.session_enabled and i.run_queued_cmd == 0):
        return S.PAUSED, None
    if not i.session_enabled:
        if mode == 5:
            return S.ENABLED_UNCLAIMED, None
        return S.EXTERNAL_CONTROL, "moved_elsewhere"
    if i.stream_active:
        return S.STREAMING, None
    if i.queue_move_active:
        return S.QUEUE_MOVE, None
    if mode == 5:
        return S.ENABLED_IDLE, None
    if i.in_settle_time:
        return S.ENABLED_IDLE, None
    return S.EXTERNAL_CONTROL, "moved_elsewhere"


@given(inputs_strategy)
def test_derive_state_is_total_and_deterministic(i: StateInputs) -> None:
    first = derive_state(i)
    assert derive_state(i) == first
    assert isinstance(first[0], RobotState)
    assert first[1] is None or isinstance(first[1], str)


@given(inputs_strategy)
def test_derive_state_equals_the_oracle_of_the_table(i: StateInputs) -> None:
    state, reason = derive_state(i)
    expected_state, expected_reason = oracle(i)
    assert state is expected_state, (i, state, expected_state)
    if expected_reason is not None:
        # the derived and the latched reasons differ in name (ruling): compare the state, and
        # the reason where the table names it for a state that cannot come from the latch
        assert reason is not None
        if state is not S.EXTERNAL_CONTROL or i.external_latched:
            assert reason == expected_reason or state in (S.EXTERNAL_CONTROL,), (state, reason)


@given(inputs_strategy)
def test_an_alarm_or_a_down_link_always_decides_before_anything_else(i: StateInputs) -> None:
    state, _ = derive_state(i)
    links_up = i.dashboard.state is LinkState.UP and i.feedback_link.state is LinkState.UP
    if not links_up:
        assert state in (S.DISCONNECTED, S.NOT_IN_TCP_MODE)
    elif i.robot_type_ok and (i.robot_mode == 9 or i.error_status == 1):
        assert state is S.ERROR


@given(inputs_strategy)
def test_a_latched_stop_is_visible_only_when_the_arm_would_be_usable(i: StateInputs) -> None:
    state, _ = derive_state(i)
    if state is S.STOP_LATCHED:
        assert i.stop_latched
        assert i.robot_mode in (5, 6, 7, 10)
        assert not i.external_latched
    if i.stop_latched and i.robot_mode in (3, 4) and i.robot_type_ok:
        assert state is not S.STOP_LATCHED  # the flag is set underneath, the state keeps its name


@given(inputs_strategy)
def test_the_state_names_a_session_only_when_one_exists(i: StateInputs) -> None:
    state, _ = derive_state(i)
    if state in (S.ENABLED_IDLE, S.STREAMING, S.QUEUE_MOVE):
        assert i.session_enabled
    if state is S.ENABLED_UNCLAIMED:
        assert not i.session_enabled
        assert i.robot_mode == 5
