"""Property test of the Phase 2 commands against the fake robot (T4.11; PLAN.md item 20).

For any sequence of Phase 2 commands and outside events on one running core, with the Phase 2
grant alone and with `drag` granted as well (M6):
- nothing but the allow-list ever reaches the robot, and the motion port stays closed; without
  `drag` in the grant no drag command ever reaches it, whatever the scene (the phase lock,
  `core.md` 3.1); with `drag` granted the allow-list gains `StopDrag()`, which is sent only by
  the Stop sequence (`gripper.md` 11.4: Stop sends it whenever the newest view shows drag mode and
  `drag` is granted, also for drag mode this server did not start), never after the latch that
  asked for it was cleared, and never by `clear_stop` or any other command. `StartDrag()` is never
  sent, since no `drag_start` is submitted;
- admission agrees with the command table of core.md 7.3 for the state it was made in;
- `auto_disable` is never accepted from drag, running, paused or error;
- `stop` is always accepted.

(The property "nothing but Stop-class commands while latched" is wrong as worded: the table lets
`enable` and `disable` through in STOP_LATCHED, so the property checks the table instead.)
"""

from __future__ import annotations

import time

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from backend.core.capabilities import Capability
from backend.core.state_machine import COMMAND_TABLE, CommandKind, RobotState
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import FAST, snap, submit

ALLOW_LIST = {
    "robotmode",
    "geterrorid",
    "poweron",
    "enablerobot",
    "disablerobot",
    "clearerror",
    "resetrobot",
    "continue",
}
DRAG_COMMANDS = {"startdrag", "stopdrag"}
PHASE_2_GRANT = frozenset({Capability.MONITOR, Capability.RECORD, Capability.POWER})
GRANTS = {"phase-2": PHASE_2_GRANT, "phase-2-and-drag": PHASE_2_GRANT | {Capability.DRAG}}
# The latch event reaches the bus just after the latch, while the STOP job is written by another
# thread: the command may arrive a little before the event.
EVENT_SLACK_NS = 50_000_000
PHASE_2 = [
    CommandKind.STOP,
    CommandKind.CLEAR_STOP,
    CommandKind.POWER_ON,
    CommandKind.ENABLE,
    CommandKind.DISABLE,
    CommandKind.AUTO_DISABLE,
    CommandKind.CLEAR_ERROR,
    CommandKind.SET_SPEED,
    CommandKind.ACKNOWLEDGE_EXTERNAL,
    CommandKind.HALT,
]
SCENES = [
    "alarm",
    "clear_alarms",
    "estop",
    "release_estop",
    "pause",
    "unpause",
    "power_off",
    "power_on_direct",
    "enable_direct",
    "drag_override",
    "normal_feedback",
]
AUTO_DISABLE_OK = {RobotState.ENABLED_UNCLAIMED, RobotState.ENABLED_IDLE, RobotState.STOP_LATCHED}

step = st.one_of(
    st.tuples(st.just("cmd"), st.sampled_from(PHASE_2)),
    st.tuples(st.just("scene"), st.sampled_from(SCENES)),
)


@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(steps=st.lists(step, min_size=1, max_size=6))
@pytest.mark.parametrize("grant", list(GRANTS))
def test_any_phase_2_sequence_keeps_to_the_allow_list_and_the_table(
    core_factory: CoreFactory, grant: str, steps: list[tuple[str, object]]
) -> None:
    rig = _rig(core_factory, grant)
    fake = rig.fake
    # The rig is shared between examples: each example judges what arrived during it.
    t0 = time.perf_counter_ns()
    for kind, what in steps:
        if kind == "scene":
            _scene(rig, str(what))
        else:
            assert isinstance(what, CommandKind)
            before = snap(rig).state
            result = submit(rig, what, confirmation_ok=True, fraction=0.5)
            cell = COMMAND_TABLE[what][result.state]
            if what is CommandKind.STOP:
                assert result.accepted is True
            elif result.accepted:
                # An accepted command's `result.state` is read after its admission took effect
                # (a `clear_stop` accepted in STOP_LATCHED reports PAUSED with the queue paused),
                # so the state read just before the submit counts as well.
                assert cell != "-" or COMMAND_TABLE[what][before] != "-", (
                    what,
                    before,
                    result.state,
                )
            elif cell == "Y":
                assert result.code == "busy", (what, result.state, result.code)
            if what is CommandKind.AUTO_DISABLE and result.accepted:
                assert result.state in AUTO_DISABLE_OK
            if what is CommandKind.AUTO_DISABLE:
                assert (
                    result.state
                    not in (
                        RobotState.DRAG,
                        RobotState.ERROR,
                        RobotState.PAUSED,
                        RobotState.STREAMING,
                    )
                    or not result.accepted
                )
        time.sleep(0.05)
    time.sleep(0.15)
    received = [r for r in fake.received() if r.port == "dashboard" and r.time_ns > t0]
    names = {r.name for r in received}
    drag_granted = Capability.DRAG in GRANTS[grant]
    allowed = ALLOW_LIST | ({"stopdrag"} if drag_granted else set())
    assert names <= allowed, names - allowed
    if not drag_granted:  # the phase lock: exhaustive, over the rig's whole life
        assert not {r.name for r in fake.received()} & DRAG_COMMANDS
    _assert_stop_drag_only_from_a_latch(rig, [r.time_ns for r in received if r.name == "stopdrag"])
    assert fake.snapshot().connections_total["motion"] == 0
    assert fake.snapshot().unmodelled_commands == ()
    assert snap(rig).state is not None


@pytest.mark.parametrize("grant", list(GRANTS))
def test_with_drag_mode_shown_only_stop_sends_stop_drag_and_only_with_drag_granted(
    core_factory: CoreFactory, grant: str
) -> None:
    """The case the random sequences reach rarely (about one example in a hundred), made once:
    feedback shows drag mode that this server did not start; every Phase 2 command but `stop` is
    submitted and sends no drag command; `stop` sends `StopDrag()` with `drag` granted and nothing
    without it; once the feedback is ordinary again and the sequence is at rest, `clear_stop`
    sends no drag command either."""
    rig = core_factory(robot_id="r0", fake_config=FAST, granted=GRANTS[grant])
    drag_granted = Capability.DRAG in GRANTS[grant]
    time.sleep(0.6)
    rig.fake.faults.feedback_field_overrides = {"drag_status": 1, "robot_mode": 6}
    time.sleep(0.3)
    t0 = time.perf_counter_ns()
    for kind in PHASE_2:
        if kind is not CommandKind.STOP:
            submit(rig, kind, confirmation_ok=True, fraction=0.5)
    time.sleep(0.3)
    drag_sent = [r.name for r in rig.fake.received() if r.name in DRAG_COMMANDS]
    assert drag_sent == [], drag_sent
    t1 = time.perf_counter_ns()
    assert submit(rig, CommandKind.STOP).accepted
    time.sleep(0.5)
    after_stop = [r.name for r in rig.fake.received() if r.name in DRAG_COMMANDS]
    assert after_stop == (["stopdrag"] if drag_granted else []), after_stop
    rig.fake.faults.feedback_field_overrides = {}

    def at_rest() -> bool:
        phase = snap(rig).control.stop.phase
        return phase is not None and phase.value == "at_rest"

    deadline = time.perf_counter() + 8.0
    while not at_rest():
        assert time.perf_counter() < deadline, "the Stop sequence never reached at_rest"
        time.sleep(0.02)
    t2 = time.perf_counter_ns()
    assert submit(rig, CommandKind.CLEAR_STOP).accepted
    time.sleep(0.5)
    late = [r.name for r in rig.fake.received() if r.name in DRAG_COMMANDS and r.time_ns > t2]
    assert late == [], late
    assert t0 < t1 < t2


def _assert_stop_drag_only_from_a_latch(rig: CoreRig, sent_ns: list[int]) -> None:
    """Every `StopDrag()` arrived while a Stop latch was set: the newest `stop` event `latched` at
    most `EVENT_SLACK_NS` after it, and no `cleared` between that latch and the command."""
    events, _ = rig.events.since(0, limit=5000)
    stops = [e for e in events if e.kind == "stop" and e.data.get("what") in ("latched", "cleared")]
    for t_ns in sent_ns:
        latched = [
            e for e in stops if e.data["what"] == "latched" and e.t_ns <= t_ns + EVENT_SLACK_NS
        ]
        assert latched, f"StopDrag() at {t_ns} with no Stop latched before it"
        last = latched[-1]
        cleared = [e for e in stops if e.data["what"] == "cleared" and last.t_ns < e.t_ns <= t_ns]
        assert not cleared, (
            f"StopDrag() {(t_ns - cleared[0].t_ns) / 1e6:.1f} ms after Clear Stop "
            f"(latched {(t_ns - last.t_ns) / 1e6:.1f} ms before it)"
        )


_RIGS: dict[tuple[int, str], CoreRig] = {}


def _rig(core_factory: CoreFactory, grant: str) -> CoreRig:
    key = (id(core_factory), grant)
    if key not in _RIGS:
        _RIGS.clear()
        _RIGS[key] = core_factory(robot_id="r0", fake_config=FAST, granted=GRANTS[grant])
        time.sleep(0.6)
    return _RIGS[key]


def _scene(rig: CoreRig, name: str) -> None:
    fake = rig.fake
    if name == "alarm":
        fake.set_alarms(controller=[17])
    elif name == "clear_alarms":
        fake.set_alarms()
    elif name == "estop":
        fake.press_estop()
    elif name == "release_estop":
        fake.release_estop()
    elif name == "pause":
        fake.set_queue(running=True, paused=True)
    elif name == "unpause":
        fake.set_queue(running=True, paused=False)
    elif name == "power_off":
        fake.set_power(powered=False, enabled=False)
    elif name == "power_on_direct":
        fake.set_power(powered=True, enabled=False)
    elif name == "enable_direct":
        fake.set_power(powered=True, enabled=True)
    elif name == "drag_override":
        fake.faults.feedback_field_overrides = {"drag_status": 1, "robot_mode": 6}
    elif name == "normal_feedback":
        fake.faults.feedback_field_overrides = {}
