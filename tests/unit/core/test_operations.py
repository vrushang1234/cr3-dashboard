"""T4.3 criteria 1 to 3 and 5: pending operations, driven with constructed facts (core.md 7.4)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from backend.core.operations import (
    CONTINUE_AFTER_MS,
    ENABLE_HOLD_S,
    OPERATION_TIMEOUT_S,
    Operation,
    OperationFacts,
    OperationKind,
    OperationStep,
)

MS = 1_000_000
T0 = 1_000 * 1_000_000_000
K = OperationKind


def facts(at_ms: float, **kw: object) -> OperationFacts:
    values: dict[str, object] = {
        "fresh": True,
        "dashboard_up": True,
        "robot_mode": 4,
        "enable_status": 0,
        "error_status": 0,
        "run_queued_cmd": 1,
        "drag_status": 0,
        "replies": (),
    }
    values.update(kw)
    return OperationFacts(now_ns=T0 + round(at_ms * MS), **values)  # type: ignore[arg-type]


def make(kind: OperationKind) -> Operation:
    return Operation(kind, operation_id="op-1", now_ns=T0)


def enabled(at_ms: float, **kw: object) -> OperationFacts:
    return facts(at_ms, robot_mode=5, enable_status=1, run_queued_cmd=1, **kw)


def run_to_end(op: Operation, stream: list[OperationFacts]) -> OperationStep:
    step = OperationStep(send=(), done=None, code=None)
    for f in stream:
        step = op.advance(f)
        if step.done is not None:
            break
    return step


def test_the_constants_and_timeouts() -> None:
    assert OPERATION_TIMEOUT_S[K.POWER_ON] == 30.0
    assert OPERATION_TIMEOUT_S[K.ENABLE] == 10.0
    assert OPERATION_TIMEOUT_S[K.DISABLE] == 5.0
    assert OPERATION_TIMEOUT_S[K.CLEAR_ERROR] == 3.0
    assert OPERATION_TIMEOUT_S[K.CLEAR_STOP] == 2.0
    assert OPERATION_TIMEOUT_S[K.DRAG_START] == OPERATION_TIMEOUT_S[K.DRAG_STOP] == 3.0
    assert (CONTINUE_AFTER_MS, ENABLE_HOLD_S) == (300, 0.2)


def test_the_operation_record() -> None:
    op = make(K.ENABLE)
    assert (op.kind, op.operation_id, op.t_start_ns, op.timeout_s) == (K.ENABLE, "op-1", T0, 10.0)


def test_there_are_seven_kinds() -> None:
    assert {k.value for k in K} == {
        "power_on",
        "enable",
        "disable",
        "clear_error",
        "clear_stop",
        "drag_start",
        "drag_stop",
    }


# -- begin ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "first"),
    [
        (K.POWER_ON, "PowerOn"),
        (K.ENABLE, "EnableRobot"),
        (K.DISABLE, "DisableRobot"),
        (K.CLEAR_ERROR, "ClearError"),
    ],
)
def test_begin_sends_the_first_command(kind: OperationKind, first: str) -> None:
    step = make(kind).begin()
    assert step.send[0] == first
    assert step.done is None
    assert step.code is None


# -- power_on ------------------------------------------------------------------------------------


def test_power_on_succeeds_on_fresh_feedback_in_mode_4() -> None:
    op = make(K.POWER_ON)
    op.begin()
    assert op.advance(facts(100, robot_mode=1)).done is None
    assert op.advance(facts(200, robot_mode=4, fresh=False)).done is None  # not fresh
    # ruling 2: not before PowerOn was answered with ErrorID 0
    assert op.advance(facts(250, robot_mode=4)).done is None
    step = op.advance(facts(300, robot_mode=4, replies=(("PowerOn", "ok"),)))
    assert (step.done, step.code, step.send) == ("succeeded", None, ())


def test_power_on_times_out_at_30_s() -> None:
    op = make(K.POWER_ON)
    op.begin()
    assert op.advance(facts(29_999, robot_mode=1)).done is None
    step = op.advance(facts(30_000, robot_mode=1))
    assert (step.done, step.code) == ("failed", "timeout")


# -- enable --------------------------------------------------------------------------------------


def test_enable_needs_the_condition_for_0_2_s_without_a_break() -> None:
    op = make(K.ENABLE)
    op.begin()
    assert op.advance(enabled(100, replies=(("EnableRobot", "ok"),))).done is None
    assert op.advance(enabled(299)).done is None
    step = op.advance(enabled(300))
    assert (step.done, step.code) == ("succeeded", None)


def test_one_bad_packet_restarts_the_0_2_s_hold() -> None:
    op = make(K.ENABLE)
    op.begin()
    assert op.advance(enabled(100, replies=(("EnableRobot", "ok"),))).done is None
    assert op.advance(enabled(250)).done is None
    assert (
        op.advance(facts(260, robot_mode=5, enable_status=1, run_queued_cmd=1, fresh=False)).done
        is None
    )
    assert op.advance(enabled(300)).done is None  # restarted at 300
    assert op.advance(enabled(499)).done is None
    assert op.advance(enabled(500)).done == "succeeded"


@pytest.mark.parametrize(
    "bad",
    [
        {"robot_mode": 4},
        {"enable_status": 0},
        {"run_queued_cmd": 0},
    ],
)
def test_a_break_in_any_one_part_of_the_condition_restarts_the_hold(bad: dict[str, int]) -> None:
    op = make(K.ENABLE)
    op.begin()
    # EnableRobot is answered first, so the hold can start (ruling 2); it starts at 100.
    assert op.advance(enabled(100, replies=(("EnableRobot", "ok"),))).done is None
    op.advance(facts(200, **{"robot_mode": 5, "enable_status": 1, "run_queued_cmd": 1, **bad}))
    # 210 ms after the start of the first hold, but only 0 ms after the break: not done.
    assert op.advance(enabled(310)).done is None
    assert op.advance(enabled(509)).done is None
    assert op.advance(enabled(510)).done == "succeeded"


def test_continue_is_sent_once_after_300_ms_of_enabled_with_the_queue_stopped() -> None:
    op = make(K.ENABLE)
    op.begin()
    sent: list[str] = []
    for at_ms in range(0, 2000, 20):
        step = op.advance(facts(at_ms, robot_mode=5, enable_status=1, run_queued_cmd=0))
        sent.extend(step.send)
        if at_ms < 300:
            assert "Continue" not in sent, at_ms
    assert sent.count("Continue") == 1


def test_continue_is_not_sent_when_the_queue_is_running() -> None:
    op = make(K.ENABLE)
    op.begin()
    sent: list[str] = []
    for at_ms in range(0, 1000, 20):
        sent.extend(op.advance(enabled(at_ms)).send)
    assert "Continue" not in sent


def test_continue_timer_restarts_when_enable_status_drops_back() -> None:
    op = make(K.ENABLE)
    op.begin()
    sent: list[str] = []
    for at_ms, status in ((0, 1), (100, 1), (200, 0), (300, 1), (450, 1), (590, 1)):
        sent.extend(
            op.advance(facts(at_ms, robot_mode=5, enable_status=status, run_queued_cmd=0)).send
        )
    assert "Continue" not in sent  # only 290 ms since 300
    sent.extend(op.advance(facts(600, robot_mode=5, enable_status=1, run_queued_cmd=0)).send)
    assert sent == ["Continue"]


def test_enable_times_out_at_10_s() -> None:
    op = make(K.ENABLE)
    op.begin()
    assert op.advance(facts(9_999)).done is None
    step = op.advance(facts(10_000))
    assert (step.done, step.code) == ("failed", "timeout")


def settle_enable_with_queue_stopped(op: Operation) -> list[str]:
    """EnableRobot answered, enabled with the queue stopped: Continue goes out after 300 ms."""
    ok = (("EnableRobot", "ok"),)
    sent: list[str] = []
    for at_ms in range(0, 400, 20):
        step = op.advance(
            facts(
                at_ms,
                robot_mode=5,
                enable_status=1,
                run_queued_cmd=0,
                replies=ok if at_ms == 0 else (),
            )
        )
        sent.extend(step.send)
    return sent


def test_enable_is_not_done_while_continue_is_unanswered_and_is_after_its_reply() -> None:
    op = make(K.ENABLE)
    op.begin()
    assert settle_enable_with_queue_stopped(op) == ["Continue"]
    # the queue runs and the 0.2 s hold is met, yet Continue() has had no answer
    for at_ms in range(400, 5_000, 100):
        assert op.advance(enabled(at_ms)).done is None, at_ms
    # ruling 2: the hold counts from when everything was answered
    assert op.advance(enabled(5_100, replies=(("Continue", "ok"),))).done is None
    assert op.advance(enabled(5_299)).done is None
    step = op.advance(enabled(5_300))
    assert (step.done, step.code) == ("succeeded", None)


@pytest.mark.parametrize(
    ("result", "up", "code"),
    [("rejected", True, "rejected"), ("unsent", True, "rejected"), ("unsent", False, "link_lost")],
)
def test_enable_fails_when_continue_is_rejected_or_unsent(result: str, up: bool, code: str) -> None:
    op = make(K.ENABLE)
    op.begin()
    settle_enable_with_queue_stopped(op)
    step = op.advance(enabled(500, dashboard_up=up, replies=(("Continue", result),)))
    assert (step.done, step.code) == ("failed", code)


def test_clear_stop_is_not_done_while_continue_is_unanswered_and_is_after_its_reply() -> None:
    op = make(K.CLEAR_STOP)
    op.begin()
    stopped = facts(100, robot_mode=5, enable_status=1, run_queued_cmd=0)
    assert op.advance(stopped).send == ("Continue",)
    for at_ms in range(200, 1_900, 100):  # the queue runs again; no answer to Continue()
        assert op.advance(enabled(at_ms)).done is None, at_ms
    step = op.advance(enabled(1_950, replies=(("Continue", "ok"),)))
    assert (step.done, step.code) == ("succeeded", None)


@pytest.mark.parametrize(
    ("result", "up", "code"),
    [("rejected", True, "rejected"), ("unsent", True, "rejected"), ("unsent", False, "link_lost")],
)
def test_clear_stop_fails_when_continue_is_rejected_or_unsent(
    result: str, up: bool, code: str
) -> None:
    op = make(K.CLEAR_STOP)
    op.begin()
    op.advance(facts(100, robot_mode=5, enable_status=1, run_queued_cmd=0))
    step = op.advance(enabled(200, dashboard_up=up, replies=(("Continue", result),)))
    assert (step.done, step.code) == ("failed", code)


# -- disable -------------------------------------------------------------------------------------


def test_disable_succeeds_when_fresh_feedback_shows_disabled() -> None:
    op = make(K.DISABLE)
    op.begin()
    assert op.advance(enabled(100)).done is None
    assert op.advance(facts(200, fresh=False)).done is None
    assert op.advance(facts(250)).done is None  # ruling 2: DisableRobot not yet answered
    assert op.advance(facts(300, replies=(("DisableRobot", "ok"),))).done == "succeeded"


def test_disable_survives_no_reply_and_a_dashboard_bounce() -> None:
    op = make(K.DISABLE)
    op.begin()
    assert op.advance(enabled(50, replies=(("DisableRobot", "no_reply"),))).done is None
    assert op.advance(enabled(100, dashboard_up=False)).done is None
    assert op.advance(enabled(1_000, dashboard_up=False)).done is None
    assert op.advance(enabled(2_000)).done is None
    assert op.advance(facts(2_500)).done == "succeeded"


def test_disable_times_out_at_5_s_and_fails_with_timeout() -> None:
    op = make(K.DISABLE)
    op.begin()
    assert op.advance(enabled(4_999)).done is None
    step = op.advance(enabled(5_000))
    assert (step.done, step.code) == ("failed", "timeout")


def test_disable_with_a_rejected_reply_fails_rejected() -> None:
    op = make(K.DISABLE)
    op.begin()
    step = op.advance(enabled(50, replies=(("DisableRobot", "rejected"),)))
    assert (step.done, step.code) == ("failed", "rejected")


# -- ruling 18: the failure code of an unsent command ------------------------------------------


@pytest.mark.parametrize(
    ("kind", "command"),
    [
        (K.DISABLE, "DisableRobot"),
        (K.ENABLE, "EnableRobot"),
        (K.POWER_ON, "PowerOn"),
        (K.CLEAR_ERROR, "ClearError"),
    ],
)
@pytest.mark.parametrize(("up", "code"), [(True, "rejected"), (False, "link_lost")])
def test_an_unsent_command_fails_link_lost_when_the_dashboard_is_down_else_rejected(
    kind: OperationKind, command: str, up: bool, code: str
) -> None:
    op = make(kind)
    op.begin()
    step = op.advance(enabled(100, dashboard_up=up, replies=((command, "unsent"),)))
    assert (step.done, step.code) == ("failed", code)


# -- clear_error ---------------------------------------------------------------------------------


def test_clear_error_succeeds_when_the_flag_is_clear_after_the_reply() -> None:
    op = make(K.CLEAR_ERROR)
    op.begin()
    alarm = {"error_status": 1, "robot_mode": 9}
    assert op.advance(facts(100, **alarm)).done is None
    replies = (("ClearError", "ok"), ("GetErrorID", "ok"))
    after = op.advance(facts(200, replies=replies, **alarm))
    assert after.done is None
    assert op.advance(facts(300, error_status=0, robot_mode=9)).done is None  # mode 9 remains
    assert op.advance(facts(400, error_status=0, robot_mode=4)).done == "succeeded"


def test_clear_error_asks_for_the_error_ids_after_the_reply() -> None:
    op = make(K.CLEAR_ERROR)
    first = op.begin()
    sent = list(first.send)
    sent.extend(
        op.advance(facts(100, error_status=1, robot_mode=9, replies=(("ClearError", "ok"),))).send
    )
    assert sent[0] == "ClearError"
    assert "GetErrorID" in sent
    assert sent.count("GetErrorID") == 1


def test_clear_error_that_never_clears_fails_with_alarm_at_3_s() -> None:
    op = make(K.CLEAR_ERROR)
    op.begin()
    alarm = {"error_status": 1, "robot_mode": 9}
    op.advance(facts(100, replies=(("ClearError", "ok"),), **alarm))
    assert op.advance(facts(2_999, **alarm)).done is None
    step = op.advance(facts(3_000, **alarm))
    assert (step.done, step.code) == ("failed", "alarm")


# -- clear_stop ----------------------------------------------------------------------------------


def test_clear_stop_succeeds_when_the_queue_runs() -> None:
    op = make(K.CLEAR_STOP)
    op.begin()
    assert op.advance(enabled(100)).done == "succeeded"


def test_clear_stop_times_out_at_2_s() -> None:
    op = make(K.CLEAR_STOP)
    op.begin()
    op.advance(facts(100, robot_mode=5, enable_status=1, run_queued_cmd=0))
    step = op.advance(facts(2_000, robot_mode=5, enable_status=1, run_queued_cmd=0))
    assert (step.done, step.code) == ("failed", "timeout")


# -- every failure code --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "command"),
    [
        (K.POWER_ON, "PowerOn"),
        (K.ENABLE, "EnableRobot"),
        (K.CLEAR_ERROR, "ClearError"),
    ],
)
def test_a_rejected_reply_to_the_operations_own_command_fails_rejected(
    kind: OperationKind, command: str
) -> None:
    op = make(kind)
    op.begin()
    step = op.advance(facts(100, replies=((command, "rejected"),)))
    assert (step.done, step.code) == ("failed", "rejected")


@pytest.mark.parametrize("kind", [K.POWER_ON, K.ENABLE])
@pytest.mark.parametrize("alarm", [{"error_status": 1}, {"robot_mode": 9}])
def test_an_alarm_during_power_on_or_enable_fails_with_alarm(
    kind: OperationKind, alarm: dict[str, int]
) -> None:
    op = make(kind)
    op.begin()
    step = op.advance(facts(100, **alarm))
    assert (step.done, step.code) == ("failed", "alarm")


@pytest.mark.parametrize("kind", [K.POWER_ON, K.ENABLE, K.CLEAR_ERROR, K.CLEAR_STOP])
def test_a_lost_dashboard_link_fails_with_link_lost(kind: OperationKind) -> None:
    op = make(kind)
    op.begin()
    step = op.advance(facts(100, dashboard_up=False, robot_mode=1))
    assert (step.done, step.code) == ("failed", "link_lost")


def test_an_operation_that_has_ended_stays_ended() -> None:
    op = make(K.POWER_ON)
    op.begin()
    ok = (("PowerOn", "ok"),)
    assert op.advance(facts(100, robot_mode=4, replies=ok)).done == "succeeded"
    again = op.advance(facts(200, robot_mode=1))
    assert again.send == ()


# -- criterion 5 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("module", ["operations", "external"])
def test_neither_module_imports_session_or_api_or_reads_a_clock(module: str) -> None:
    source = Path(f"backend/core/{module}.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not [m for m in imported if m.startswith(("backend.session", "backend.api"))]
    assert not imported & {"time", "datetime"}
