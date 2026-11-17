"""T2.2 criteria 1, 3, 4, 7 against literal copies of core.md 7.2 and 7.3 and the messages of 4.2."""  # noqa: E501

from __future__ import annotations

import itertools
from collections.abc import Iterator

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.snapshot import LinkState, LinkStatus, link_message
from backend.core.state_machine import (
    COMMAND_CAPABILITY,
    COMMAND_PHASE,
    COMMAND_TABLE,
    CommandKind,
    GuardFacts,
    RobotState,
    StateInputs,
    check_command,
    derive_state,
    state_message,
)

S = RobotState
STATE_ORDER = [
    "DISC",
    "NTCP",
    "WRONG",
    "ERR",
    "EXT",
    "POFF",
    "PON",
    "DIS",
    "EUNC",
    "IDLE",
    "STRM",
    "QMOV",
    "DRAG",
    "PAUS",
    "LATCH",
]
SHORT = dict(
    zip(
        STATE_ORDER,
        [
            S.DISCONNECTED,
            S.NOT_IN_TCP_MODE,
            S.WRONG_ROBOT,
            S.ERROR,
            S.EXTERNAL_CONTROL,
            S.POWERED_OFF,
            S.POWERING_ON,
            S.DISABLED,
            S.ENABLED_UNCLAIMED,
            S.ENABLED_IDLE,
            S.STREAMING,
            S.QUEUE_MOVE,
            S.DRAG,
            S.PAUSED,
            S.STOP_LATCHED,
        ],
        strict=True,
    )
)

# core.md 7.3, transcribed row by row: (phase, capability value or None, fifteen cells).
ROWS: dict[str, tuple[int, str | None, str]] = {
    "refresh_alarms": (1, "monitor", "g-" + "g" * 13),
    "stop": (2, None, "Y" * 15),
    "clear_stop": (2, "power", "--gggggg------g"),
    "power_on": (2, "power", "-----Y---------"),
    "enable": (2, "power", "-------gg----gg"),
    "disable": (2, "power", "---gg---YY---Yg"),
    "auto_disable": (2, "power", "--------YY----g"),
    "clear_error": (2, "power", "---Y-----------"),
    "set_speed": (2, "power", "Y" * 15),
    "acknowledge_external": (2, "power", "g" * 15),
    "halt": (2, "power", "Y" * 15),
    "jog_start": (3, "jog", "---------g-----"),
    "plan_step": (3, "step", "---------g-----"),
    "run_plan": (3, "step", "---------g-----"),  # capability step or goto, by the plan
    "motion_heartbeat": (3, None, "Y" * 15),
    "motion_stop": (3, None, "Y" * 15),
    "plan_goto": (4, "goto", "---------g-----"),
    "save_point": (4, "points", "---ggg-ggg--ggg"),
    "drag_start": (4, "drag", "---------g-----"),
    "drag_stop": (4, "drag", "------------Y--"),
    "gripper_home": (4, "gripper", "-------ggg--gg-"),
    "gripper_move": (4, "gripper", "-------ggg--gg-"),
    "gripper_set_force": (4, "gripper", "-------ggg--gg-"),
}
# Rows marked with a dagger in 7.3: "busy" is not applied to them.
DAGGER = {
    "refresh_alarms",
    "stop",
    "set_speed",
    "acknowledge_external",
    "halt",
    "motion_heartbeat",
    "motion_stop",
    "save_point",
}
MOTION_STARTING = {
    "jog_start",
    "run_plan",
    "drag_start",
    "gripper_home",
    "gripper_move",
    "gripper_set_force",
}
ALWAYS_ALLOWED = ("stop", "halt", "motion_heartbeat", "motion_stop", "set_speed")
PHASE_2_TO_4 = [name for name, (phase, _, _) in ROWS.items() if phase >= 2]


def kind(name: str) -> CommandKind:
    return CommandKind(name)


# -- the table ------------------------------------------------------------------------------------


def test_there_are_twenty_three_commands_and_fifteen_states() -> None:
    assert len(CommandKind) == 23 == len(ROWS)
    assert len(RobotState) == 15
    assert {k.value for k in CommandKind} == set(ROWS)
    assert [s.value for s in RobotState] == [s.value for s in SHORT.values()]


@pytest.mark.parametrize("name", list(ROWS))
def test_command_table_row_equals_the_spec_cell_for_cell(name: str) -> None:
    phase, capability, cells = ROWS[name]
    assert len(cells) == 15
    row = COMMAND_TABLE[kind(name)]
    expected = {SHORT[col]: cell for col, cell in zip(STATE_ORDER, cells, strict=True)}
    assert dict(row) == expected
    assert COMMAND_PHASE[kind(name)] == phase
    if name != "run_plan":  # the plan's kind decides: step or goto
        got = COMMAND_CAPABILITY[kind(name)]
        assert (got.value if got is not None else None) == capability


def test_table_covers_every_command() -> None:
    assert set(COMMAND_TABLE) == set(CommandKind)
    assert set(COMMAND_PHASE) == set(CommandKind)
    assert set(COMMAND_CAPABILITY) == set(CommandKind)


# -- the derivation: a literal reading of 7.2 -----------------------------------------------------

D8_REASON = {2: "mode_brake_open", 8: "mode_recording", 11: "mode_jog"}


def link(port: str, state: LinkState, reason: str | None) -> LinkStatus:
    return LinkStatus(port, state, reason, 0, 0, None)  # type: ignore[arg-type]


UP = LinkState.UP


def reference(i: StateInputs) -> tuple[RobotState, str | None]:
    """core.md 7.2, rule by rule; the first rule that applies wins."""
    mode = i.robot_mode
    if i.dashboard.state is not UP or i.feedback_link.state is not UP:  # D1
        reason = i.dashboard.reason if i.dashboard.state is not UP else i.feedback_link.reason
        if i.dashboard.reason in ("tcp_mode_closed", "tcp_mode_reply"):
            return S.NOT_IN_TCP_MODE, reason
        return S.DISCONNECTED, reason
    if not i.robot_type_ok:  # D2
        return S.WRONG_ROBOT, None
    if mode == 9 or i.error_status == 1:  # D3
        return S.ERROR, None
    if i.external_latched:  # D4
        return S.EXTERNAL_CONTROL, i.external_reason
    if mode == 3:  # D5
        return S.POWERED_OFF, None
    if mode == 1:  # D6
        return S.POWERING_ON, None
    if mode == 4:  # D7
        return S.DISABLED, None
    if mode not in (5, 6, 7, 10):  # D8
        return S.EXTERNAL_CONTROL, D8_REASON.get(mode, "mode_unknown")
    if i.stop_latched:  # D9
        return S.STOP_LATCHED, i.stop_cause
    if mode == 6:  # D10
        if i.drag_ours:
            return S.DRAG, None
        return S.EXTERNAL_CONTROL, "drag_started_elsewhere"
    if mode == 10 or (i.session_enabled and i.run_queued_cmd == 0):  # D11
        return S.PAUSED, None
    if not i.session_enabled:  # D12
        if mode == 5:
            return S.ENABLED_UNCLAIMED, None
        return S.EXTERNAL_CONTROL, "moved_elsewhere"
    if i.stream_active:  # D13
        return S.STREAMING, None
    if i.queue_move_active:  # D14
        return S.QUEUE_MOVE, None
    if mode == 5:  # D15
        return S.ENABLED_IDLE, None
    if i.in_settle_time:  # D16
        return S.ENABLED_IDLE, None
    return S.EXTERNAL_CONTROL, "moved_elsewhere"


def make(**overrides: object) -> StateInputs:
    base: dict[str, object] = {
        "dashboard": link("dashboard", UP, None),
        "feedback_link": link("feedback", UP, None),
        "robot_type_ok": True,
        "robot_mode": 5,
        "error_status": 0,
        "run_queued_cmd": 1,
        "session_enabled": True,
        "stop_latched": False,
        "stop_cause": None,
        "external_latched": False,
        "external_reason": None,
        "drag_ours": False,
        "stream_active": False,
        "queue_move_active": False,
        "in_settle_time": False,
    }
    base.update(overrides)
    return StateInputs(**base)  # type: ignore[arg-type]


def all_inputs() -> Iterator[StateInputs]:
    links = [
        (link("dashboard", UP, None), link("feedback", UP, None)),
        (link("dashboard", LinkState.DOWN, "refused"), link("feedback", UP, None)),
        (link("dashboard", LinkState.DOWN, "tcp_mode_closed"), link("feedback", UP, None)),
        (
            link("dashboard", LinkState.CONNECTING, "tcp_mode_reply"),
            link("feedback", LinkState.DOWN, "stream_stalled"),
        ),
        (link("dashboard", UP, None), link("feedback", LinkState.DOWN, "stream_stalled")),
        (
            link("dashboard", LinkState.OFF, "phase_locked"),
            link("feedback", LinkState.OFF, "phase_locked"),
        ),
    ]
    for (dash, feed), mode in itertools.product(
        links, (-1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 255)
    ):
        for flags in itertools.product((False, True), repeat=7):
            ok, latched, ext, drag, stream, qmove, settle = flags
            for enabled, error, queued in itertools.product((False, True), (0, 1), (0, 1)):
                if (ok, latched, ext, drag, stream, qmove, settle).count(True) > 3 and error:
                    continue
                yield make(
                    dashboard=dash,
                    feedback_link=feed,
                    robot_type_ok=ok,
                    robot_mode=mode,
                    error_status=error,
                    run_queued_cmd=queued,
                    session_enabled=enabled,
                    stop_latched=latched,
                    stop_cause="operator" if latched else None,
                    external_latched=ext,
                    external_reason="moved_elsewhere" if ext else None,
                    drag_ours=drag,
                    stream_active=stream,
                    queue_move_active=qmove,
                    in_settle_time=settle,
                )


def test_derive_state_equals_the_spec_rule_for_rule_over_a_broad_grid() -> None:
    count = 0
    for inputs in all_inputs():
        assert derive_state(inputs) == reference(inputs), inputs
        count += 1
    assert count > 10000


@pytest.mark.parametrize(
    ("overrides", "state", "reason"),
    [
        (
            {"dashboard": link("dashboard", LinkState.DOWN, "tcp_mode_closed")},
            S.NOT_IN_TCP_MODE,
            "tcp_mode_closed",
        ),
        (
            {"dashboard": link("dashboard", LinkState.DOWN, "tcp_mode_reply")},
            S.NOT_IN_TCP_MODE,
            "tcp_mode_reply",
        ),
        ({"dashboard": link("dashboard", LinkState.DOWN, "refused")}, S.DISCONNECTED, "refused"),
        (
            {"feedback_link": link("feedback", LinkState.DOWN, "stream_stalled")},
            S.DISCONNECTED,
            "stream_stalled",
        ),
        ({"robot_type_ok": False}, S.WRONG_ROBOT, None),
        ({"robot_mode": 9}, S.ERROR, None),
        ({"error_status": 1}, S.ERROR, None),
        (
            {"external_latched": True, "external_reason": "speed_ratio_changed"},
            S.EXTERNAL_CONTROL,
            "speed_ratio_changed",
        ),
        ({"robot_mode": 3}, S.POWERED_OFF, None),
        ({"robot_mode": 1}, S.POWERING_ON, None),
        ({"robot_mode": 4}, S.DISABLED, None),
        ({"robot_mode": 2}, S.EXTERNAL_CONTROL, "mode_brake_open"),
        ({"robot_mode": 8}, S.EXTERNAL_CONTROL, "mode_recording"),
        ({"robot_mode": 11}, S.EXTERNAL_CONTROL, "mode_jog"),
        ({"robot_mode": 12}, S.EXTERNAL_CONTROL, "mode_unknown"),
        ({"robot_mode": -7}, S.EXTERNAL_CONTROL, "mode_unknown"),
        ({"stop_latched": True, "stop_cause": "operator"}, S.STOP_LATCHED, "operator"),
        ({"robot_mode": 6, "drag_ours": True}, S.DRAG, None),
        ({"robot_mode": 6}, S.EXTERNAL_CONTROL, "drag_started_elsewhere"),
        ({"robot_mode": 10}, S.PAUSED, None),
        ({"run_queued_cmd": 0}, S.PAUSED, None),
        ({"session_enabled": False}, S.ENABLED_UNCLAIMED, None),
        ({"session_enabled": False, "robot_mode": 7}, S.EXTERNAL_CONTROL, "moved_elsewhere"),
        ({"stream_active": True}, S.STREAMING, None),
        ({"queue_move_active": True}, S.QUEUE_MOVE, None),
        ({}, S.ENABLED_IDLE, None),
        ({"robot_mode": 7, "in_settle_time": True}, S.ENABLED_IDLE, None),
        ({"robot_mode": 7}, S.EXTERNAL_CONTROL, "moved_elsewhere"),
    ],
)
def test_derive_state_named_cases(
    overrides: dict[str, object], state: RobotState, reason: str | None
) -> None:
    assert derive_state(make(**overrides)) == (state, reason)


def test_unclaimed_enable_without_session_is_not_paused_by_the_queue_flag() -> None:
    # D11 only looks at run_queued_cmd while session_enabled is true.
    assert derive_state(make(session_enabled=False, run_queued_cmd=0))[0] is S.ENABLED_UNCLAIMED


def test_derive_state_is_pure() -> None:
    inputs = make(robot_mode=7, in_settle_time=True)
    results = {derive_state(inputs) for _ in range(50)}
    assert len(results) == 1


# -- check_command --------------------------------------------------------------------------------


def facts(**overrides: object) -> GuardFacts:
    base: dict[str, object] = {
        "dashboard_up": True,
        "feedback_fresh": True,
        "at_rest": True,
        "enable_status": 1,
        "stop_latched": False,
        "stop_at_rest": True,
        "external_latched": False,
        "operation_pending": False,
        "limits_configured": True,
        "gate_ready": True,
        "command_late": False,
        "confirmation_ok": True,
        "plan_ok": True,
        "has_end_effector": True,
        "end_effector_ok": True,
        "gripper_homed": True,
    }
    base.update(overrides)
    return GuardFacts(**base)  # type: ignore[arg-type]


def good_facts(name: str, state: RobotState) -> GuardFacts:
    """Facts that satisfy every guard of the command in this state."""
    over: dict[str, object] = {"stop_latched": state is S.STOP_LATCHED}
    if name == "clear_stop":
        over["stop_latched"] = True
    if name == "acknowledge_external":
        over["external_latched"] = True
    return facts(**over)


def run(name: str, state: RobotState, f: GuardFacts, **kwargs: object) -> tuple[bool, str | None]:
    plan = Capability.GOTO if name == "run_plan" and kwargs.pop("goto", False) else None
    args: dict[str, object] = {"implemented": ALL_CAPABILITIES, "granted": ALL_CAPABILITIES}
    args.update(kwargs)
    if plan is not None:
        args["plan_capability"] = plan
    verdict = check_command(kind(name), state, f, **args)  # type: ignore[arg-type]
    return verdict.allowed, verdict.code


CELLS = [
    (name, SHORT[col], cell)
    for name, (_, _, cells) in ROWS.items()
    for col, cell in zip(STATE_ORDER, cells, strict=True)
]


@pytest.mark.parametrize(("name", "state", "cell"), CELLS)
def test_every_cell_of_the_table_is_enforced(name: str, state: RobotState, cell: str) -> None:
    allowed, code = run(name, state, good_facts(name, state))
    if cell == "-":
        assert (allowed, code) == (False, "state_refused")
    else:
        assert (allowed, code) == (True, None)


# Guards in the order of core.md 7.3 (field to break, expected code).
GUARDS: dict[str, list[tuple[dict[str, object], str]]] = {
    "refresh_alarms": [({"dashboard_up": False}, "dashboard_down")],
    "clear_stop": [
        ({"stop_latched": False}, "not_latched"),
        ({"stop_at_rest": False}, "stop_in_progress"),
        ({"feedback_fresh": False}, "feedback_not_fresh"),
    ],
    "enable": [
        ({"confirmation_ok": False}, "confirmation_void"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "acknowledge_external": [({"external_latched": False}, "not_external")],
    "jog_start": [
        ({"limits_configured": False}, "limits_not_configured"),
        ({"gate_ready": False}, "not_ready"),
        ({"command_late": True}, "late"),
    ],
    "plan_step": [
        ({"limits_configured": False}, "limits_not_configured"),
        ({"feedback_fresh": False}, "feedback_not_fresh"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "run_plan": [
        ({"limits_configured": False}, "limits_not_configured"),
        ({"gate_ready": False}, "not_ready"),
        ({"command_late": True}, "late"),
        ({"plan_ok": False}, "plan_void"),
    ],
    "plan_goto": [
        ({"limits_configured": False}, "limits_not_configured"),
        ({"feedback_fresh": False}, "feedback_not_fresh"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "save_point": [
        ({"feedback_fresh": False}, "feedback_not_fresh"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "drag_start": [
        ({"confirmation_ok": False}, "confirmation_void"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "gripper_home": [
        ({"has_end_effector": False}, "no_end_effector"),
        ({"end_effector_ok": False}, "end_effector_down"),
        ({"confirmation_ok": False}, "confirmation_void"),
        ({"at_rest": False}, "not_at_rest"),
    ],
    "gripper_move": [
        ({"has_end_effector": False}, "no_end_effector"),
        ({"end_effector_ok": False}, "end_effector_down"),
        ({"gripper_homed": False}, "not_homed"),
    ],
    "gripper_set_force": [
        ({"has_end_effector": False}, "no_end_effector"),
        ({"end_effector_ok": False}, "end_effector_down"),
    ],
}


def first_g_state(name: str) -> RobotState:
    cells = ROWS[name][2]
    return SHORT[STATE_ORDER[cells.index("g" if "g" in cells else "Y")]]


@pytest.mark.parametrize(
    ("name", "breakage", "code"),
    [(n, b, c) for n, items in GUARDS.items() for b, c in items],
)
def test_each_guard_gives_its_code(name: str, breakage: dict[str, object], code: str) -> None:
    states = [
        SHORT[col] for col, cell in zip(STATE_ORDER, ROWS[name][2], strict=True) if cell == "g"
    ]
    for state in states:
        if name == "clear_stop" and "stop_latched" in breakage:
            f = facts(stop_latched=False)
        else:
            f = facts(**{**_as_dict(good_facts(name, state)), **breakage})
        if name == "enable" and state is S.STOP_LATCHED and "at_rest" in breakage:
            f = facts(**{**_as_dict(f), "stop_at_rest": True})
        assert run(name, state, f) == (False, code), (name, state)


def _as_dict(f: GuardFacts) -> dict[str, object]:
    return {
        name: getattr(f, name)
        for name in (
            "dashboard_up",
            "feedback_fresh",
            "at_rest",
            "enable_status",
            "stop_latched",
            "stop_at_rest",
            "external_latched",
            "operation_pending",
            "limits_configured",
            "gate_ready",
            "command_late",
            "confirmation_ok",
            "plan_ok",
            "has_end_effector",
            "end_effector_ok",
            "gripper_homed",
        )
    }


def test_a_goto_plan_is_checked_under_the_goto_capability() -> None:
    f = good_facts("run_plan", S.ENABLED_IDLE)
    assert run("run_plan", S.ENABLED_IDLE, f, goto=True) == (True, None)
    only_step = frozenset({Capability.STEP})
    assert run(
        "run_plan", S.ENABLED_IDLE, f, goto=True, implemented=only_step, granted=only_step
    ) == (
        False,
        "not_implemented",
    )
    only_goto = frozenset({Capability.GOTO})
    assert run(
        "run_plan", S.ENABLED_IDLE, f, goto=True, implemented=only_goto, granted=only_goto
    ) == (True, None)
    assert run("run_plan", S.ENABLED_IDLE, f, implemented=only_goto, granted=only_goto)[0] is False


def test_guard_order_across_guards() -> None:
    state = S.ENABLED_IDLE
    # gripper_home: G10 before G3
    f = facts(has_end_effector=False, confirmation_ok=False, at_rest=False)
    assert run("gripper_home", state, f) == (False, "no_end_effector")
    # gripper_move: G10 before G11
    f = facts(end_effector_ok=False, gripper_homed=False)
    assert run("gripper_move", state, f) == (False, "end_effector_down")
    # run_plan: G6 before G8
    f = facts(command_late=True, plan_ok=False)
    assert run("run_plan", state, f) == (False, "late")
    # jog_start: the three parts of G6 in order
    assert run("jog_start", state, facts(gate_ready=False, command_late=True)) == (
        False,
        "not_ready",
    )
    # everything wrong at once for a plan: the first code
    f = facts(limits_configured=False, feedback_fresh=False, at_rest=False)
    assert run("plan_step", state, f) == (False, "limits_not_configured")


def test_g4_for_disable_in_error_and_external() -> None:
    for state in (S.ERROR, S.EXTERNAL_CONTROL):
        assert run("disable", state, facts(enable_status=0)) == (False, "state_refused")
        assert run("disable", state, facts(enable_status=1, at_rest=False)) == (
            False,
            "not_at_rest",
        )
        assert run("disable", state, facts(enable_status=1, at_rest=True)) == (True, None)
    assert run("disable", S.STOP_LATCHED, facts(stop_latched=True, stop_at_rest=False)) == (
        False,
        "stop_in_progress",
    )
    assert run("disable", S.STOP_LATCHED, facts(stop_latched=True, stop_at_rest=True)) == (
        True,
        None,
    )
    assert run("auto_disable", S.STOP_LATCHED, facts(stop_latched=True, stop_at_rest=False)) == (
        False,
        "stop_in_progress",
    )
    assert run("auto_disable", S.STOP_LATCHED, facts(stop_latched=True, stop_at_rest=True)) == (
        True,
        None,
    )
    # unguarded Y cells
    assert run("disable", S.ENABLED_IDLE, facts(at_rest=False, enable_status=0)) == (True, None)
    assert run("auto_disable", S.ENABLED_UNCLAIMED, facts(at_rest=False)) == (True, None)


def test_the_four_steps_are_applied_in_order() -> None:
    f = facts(operation_pending=True, limits_configured=False)
    # 1 implemented, 2 granted, 3 busy, 4 table / guards
    none = frozenset()
    assert run("jog_start", S.ENABLED_IDLE, f, implemented=none, granted=none) == (
        False,
        "not_implemented",
    )
    only_impl = frozenset({Capability.JOG})
    assert run("jog_start", S.ENABLED_IDLE, f, implemented=only_impl, granted=none) == (
        False,
        "phase_locked",
    )
    assert run("jog_start", S.ENABLED_IDLE, f, implemented=only_impl, granted=only_impl) == (
        False,
        "busy",
    )
    # busy beats state_refused
    assert run("jog_start", S.DISABLED, f) == (False, "busy")
    # a refused state beats a failing guard
    assert run("jog_start", S.DISABLED, facts(limits_configured=False)) == (False, "state_refused")


@pytest.mark.parametrize(
    "name", [n for n in ROWS if n not in DAGGER and ROWS[n][2].count("-") < 15]
)
def test_busy_is_applied_to_every_non_dagger_row(name: str) -> None:
    state = first_g_state(name)
    f = facts(**{**_as_dict(good_facts(name, state)), "operation_pending": True})
    assert run(name, state, f) == (False, "busy")


@pytest.mark.parametrize("name", sorted(DAGGER))
def test_busy_is_not_applied_to_dagger_rows(name: str) -> None:
    state = first_g_state(name)
    f = facts(**{**_as_dict(good_facts(name, state)), "operation_pending": True})
    assert run(name, state, f) == (True, None)


def test_with_nothing_implemented_every_later_phase_command_is_not_implemented() -> None:
    monitor_only = frozenset({Capability.MONITOR, Capability.RECORD})
    for name in PHASE_2_TO_4:
        if COMMAND_CAPABILITY[kind(name)] is None:
            continue
        state = first_g_state(name)
        allowed, code = run(
            name, state, good_facts(name, state), implemented=monitor_only, granted=ALL_CAPABILITIES
        )
        assert (allowed, code) == (False, "not_implemented"), name
    assert run(
        "refresh_alarms", S.ENABLED_IDLE, facts(), implemented=monitor_only, granted=monitor_only
    ) == (True, None)


def test_phase_locked_when_implemented_but_not_granted() -> None:
    f = good_facts("enable", S.DISABLED)
    assert run("enable", S.DISABLED, f, granted=frozenset({Capability.MONITOR})) == (
        False,
        "phase_locked",
    )


@pytest.mark.parametrize("name", ["stop", "motion_heartbeat", "motion_stop"])
def test_commands_without_capability_work_in_every_milestone(name: str) -> None:
    none = frozenset()
    for state in RobotState:
        assert run(name, state, facts(operation_pending=True), implemented=none, granted=none) == (
            True,
            None,
        )


@pytest.mark.parametrize("name", ALWAYS_ALLOWED)
def test_always_allowed_commands_in_all_states_for_every_fact_combination(name: str) -> None:
    keys = [k for k in _as_dict(facts()) if k != "enable_status"]
    for state in RobotState:
        for bits in range(0, 1 << len(keys), 97):
            f = facts(
                **{k: bool(bits >> i & 1) for i, k in enumerate(keys)},
                enable_status=bits & 1,
            )
            assert run(name, state, f) == (True, None)


@pytest.mark.parametrize("name", sorted(MOTION_STARTING))
def test_no_motion_starting_command_while_stop_is_latched(name: str) -> None:
    for state in RobotState:
        assert run(name, state, facts(stop_latched=True))[0] is False


def test_latch_refusal_is_state_refused_and_comes_before_the_guards() -> None:
    f = facts(stop_latched=True, limits_configured=False, gate_ready=False)
    assert run("jog_start", S.ENABLED_IDLE, f) == (False, "state_refused")
    f = facts(stop_latched=True, confirmation_ok=False)
    assert run("drag_start", S.ENABLED_IDLE, f) == (False, "state_refused")
    # but after the capability checks and the busy check
    assert run("jog_start", S.ENABLED_IDLE, facts(stop_latched=True), granted=frozenset()) == (
        False,
        "phase_locked",
    )
    assert run("jog_start", S.ENABLED_IDLE, facts(stop_latched=True, operation_pending=True)) == (
        False,
        "busy",
    )


def test_verdict_codes_are_none_exactly_when_allowed() -> None:
    for name, state, _ in CELLS:
        verdict = check_command(
            kind(name),
            state,
            good_facts(name, state),
            implemented=ALL_CAPABILITIES,
            granted=ALL_CAPABILITIES,
        )
        assert (verdict.code is None) == verdict.allowed


# -- messages -------------------------------------------------------------------------------------

LINK_TEXT = {
    "phase_locked": "Phase 0 has not been passed on this robot, so the dashboard will not connect to it. Run the preflight tool, then mark Phase 0 as passed with the phase command.",  # noqa: E501
    "not_needed": "",
    "starting": "Connecting to the robot.",
    "refused": "The robot at 192.168.5.11 refused a connection on port 29999. Check that the robot is powered on and has finished starting.",  # noqa: E501
    "timeout": "No answer from 192.168.5.11 on port 29999. Check the network cable, that this PC has a 192.168.5.x address, and that the robot is powered on.",  # noqa: E501
    "unreachable": "Could not connect to 192.168.5.11:29999. Check the network cable and this PC's network settings.",  # noqa: E501
    "tcp_mode_closed": "The robot is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, then close DobotStudio Pro. The dashboard will connect by itself.",  # noqa: E501
    "tcp_mode_reply": "The robot is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, then close DobotStudio Pro. The dashboard will connect by itself.",  # noqa: E501
    "closed_by_robot": "The robot closed the connection on port 29999. Close DobotStudio Pro and any other program connected to the robot. Reconnecting.",  # noqa: E501
    "reply_timeout": "The robot stopped answering on port 29999. Reconnecting.",
    "protocol_error": "The robot sent an answer this software does not understand. Reconnecting.",
    "stream_stalled": "Status packets from the robot stopped. Check the network cable. Reconnecting.",  # noqa: E501
    "stream_invalid": "The robot's status packets are not in the expected format. Reconnecting.",
    "shutdown": "The dashboard is shutting down.",
}


@pytest.mark.parametrize(("reason", "text"), list(LINK_TEXT.items()))
def test_link_message_texts(reason: str, text: str) -> None:
    assert link_message(reason, host="192.168.5.11", port=29999) == text


def test_only_not_needed_has_an_empty_message_and_every_message_is_plain_ascii() -> None:
    for reason in LINK_TEXT:
        message = link_message(reason, host="10.0.0.1", port=30004)
        message.encode("ascii")
        assert "safe" not in message.lower()
        assert (message == "") == (reason == "not_needed")
        assert "{" not in message
        assert "}" not in message


STATE_FIXED = {
    S.POWERED_OFF: "The arm is powered off.",
    S.POWERING_ON: "The arm is starting up. This takes about 10 seconds.",
    S.DISABLED: "The arm is disabled; its brakes are on.",
    S.ENABLED_UNCLAIMED: "The arm is enabled, but not by this dashboard session. Press Enable before moving it.",  # noqa: E501
    S.ENABLED_IDLE: "Ready.",
    S.STREAMING: "Moving.",
    S.QUEUE_MOVE: "Running a queued move.",
    S.DRAG: "Drag mode: the arm can be moved by hand.",
    S.PAUSED: "The robot's command queue is paused. Press Enable to resume it.",
    S.STOP_LATCHED: "Stopped. Press Clear Stop to allow motion again.",
}


@pytest.mark.parametrize(("state", "text"), list(STATE_FIXED.items()))
def test_fixed_state_messages(state: RobotState, text: str) -> None:
    assert state_message(state, None, link_text="", detail="") == text


def test_link_states_use_the_link_text() -> None:
    text = link_message("refused", host="h", port=1)
    for state in (S.DISCONNECTED, S.NOT_IN_TCP_MODE):
        assert state_message(state, "refused", link_text=text, detail="") == text


REASONS = [
    None,
    "refused",
    "tcp_mode_closed",
    "mode_brake_open",
    "mode_recording",
    "mode_jog",
    "mode_unknown",
    "drag_started_elsewhere",
    "moved_elsewhere",
    "disabled_elsewhere",
    "speed_ratio_changed",
    "operator",
    "tracking_error",
]


@pytest.mark.parametrize("state", list(RobotState))
@pytest.mark.parametrize("reason", REASONS)
def test_no_state_message_is_empty_non_ascii_or_a_safety_claim(
    state: RobotState, reason: str | None
) -> None:
    for detail in ("", "robot mode: Jog", "3", "joint 2"):
        message = state_message(state, reason, link_text="Connecting to the robot.", detail=detail)
        assert message.strip()
        message.encode("ascii")
        assert "safe" not in message.lower()
