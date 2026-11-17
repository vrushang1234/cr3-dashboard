"""Property test of the Phase 2 commands against the fake robot (T4.11; PLAN.md item 20).

For any sequence of Phase 2 commands and outside events on one running core:
- nothing but the allow-list ever reaches the robot, and the motion port stays closed;
- admission agrees with the command table of core.md 7.3 for the state it was made in;
- `auto_disable` is never accepted from drag, running, paused or error;
- `stop` is always accepted.

(The property "nothing but Stop-class commands while latched" is wrong as worded: the table lets
`enable` and `disable` through in STOP_LATCHED, so the property checks the table instead.)
"""

from __future__ import annotations

import time

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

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
@given(st.lists(step, min_size=1, max_size=6))
def test_any_phase_2_sequence_keeps_to_the_allow_list_and_the_table(
    core_factory: CoreFactory, steps: list[tuple[str, object]]
) -> None:
    rig = _rig(core_factory)
    fake = rig.fake
    for kind, what in steps:
        if kind == "scene":
            _scene(rig, str(what))
        else:
            assert isinstance(what, CommandKind)
            result = submit(rig, what, confirmation_ok=True, fraction=0.5)
            cell = COMMAND_TABLE[what][result.state]
            if what is CommandKind.STOP:
                assert result.accepted is True
            elif result.accepted:
                assert cell != "-", (what, result.state)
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
    names = {r.name for r in fake.received() if r.port == "dashboard"}
    assert names <= ALLOW_LIST, names - ALLOW_LIST
    assert fake.snapshot().connections_total["motion"] == 0
    assert fake.snapshot().unmodelled_commands == ()
    assert snap(rig).state is not None


_RIGS: dict[int, CoreRig] = {}


def _rig(core_factory: CoreFactory) -> CoreRig:
    key = id(core_factory)
    if key not in _RIGS:
        _RIGS.clear()
        _RIGS[key] = core_factory(robot_id="r0", fake_config=FAST)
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
