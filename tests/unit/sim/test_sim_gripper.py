"""T6.4b: the gripper simulator behind the Modbus masters (fake-robot.md 9.3).

Two layers. The register rules, the timing and every fault are tested on the `Gripper` object with
a clock the test advances (nothing sleeps, nothing is racy). The command path (slave id, master
index, type, reply format, error ids) and the standalone control line are tested on a real fake
robot over raw sockets; there every wait is on a condition.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from typing import Any

import pytest

import backend.sim.gripper as gripper_module
from backend.sim import FakeRobot, FakeRobotConfig, Faults
from backend.sim.gripper import Gripper, NoReply
from tests.conftest import FakeRobotFactory
from tests.simproc import SimProcess
from tests.support import connect, exchange, wait_until

# -- the object on its own, with a clock the test moves ---------------------------------------


class Clock:
    """Stands in for the `time` module of the gripper module."""

    def __init__(self) -> None:
        self.now_s = 1000.0

    def perf_counter(self) -> float:
        return self.now_s

    def advance(self, seconds: float) -> None:
        self.now_s += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(gripper_module, "time", fake)
    return fake


class Rig:
    """One gripper, one master (index 0), a recorded sleep."""

    def __init__(self, clock: Clock, **config: Any) -> None:
        self.clock = clock
        self.faults = Faults()
        self.gripper = Gripper(FakeRobotConfig(**config), self.faults)
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def read(self, address: int, count: int = 1) -> list[int] | None:
        return self.gripper.read(0, address, count, self.sleep)

    def one(self, address: int) -> int:
        values = self.read(address)
        assert values is not None
        return values[0]

    def write(self, address: int, *values: int) -> bool:
        return self.gripper.write(0, address, list(values), self.sleep)

    def advance(self, seconds: float) -> None:
        self.clock.advance(seconds)

    @property
    def init(self) -> int:
        return self.one(512)

    @property
    def state(self) -> int:
        return self.one(513)

    @property
    def position(self) -> int:
        return self.one(514)


@pytest.fixture
def rig(clock: Clock) -> Rig:
    return Rig(clock)


@pytest.fixture
def ready(clock: Clock) -> Rig:
    """Initialised, jaws at the open end (register 1000), reference 1000, force 50."""
    return Rig(clock, gripper_initialised=True)


# -- start state and plain registers ----------------------------------------------------------


def test_start_state_not_initialised_closed_reference_zero(rig: Rig) -> None:
    assert rig.read(256, 4) == [0, 50, 0, 0]  # 258 reads 0
    assert rig.read(512, 3) == [0, 1, 0]
    view = rig.gripper.view()
    assert (view.opening_permille, view.initialised, view.state) == (0, False, 1)
    assert (view.force, view.reference, view.object_permille) == (50, 0, None)
    assert (view.writes_total, view.forbidden_writes) == (0, 0)


def test_start_state_initialised_has_the_jaws_at_the_end_of_the_direction(clock: Clock) -> None:
    opens = Rig(clock, gripper_initialised=True)
    assert (opens.init, opens.state, opens.position, opens.one(259)) == (1, 1, 1000, 1000)
    closes = Rig(clock, gripper_initialised=True, gripper_init_direction=1)
    assert (closes.position, closes.one(259)) == (0, 0)
    flipped = Rig(clock, gripper_initialised=True, gripper_open_at_1000=False)
    assert (flipped.position, flipped.one(259), flipped.gripper.view().opening_permille) == (
        0,
        0,
        1000,
    )


@pytest.mark.parametrize(("direction", "expected"), [(0, 0), (1, 1)])
def test_register_769_reads_the_initialisation_direction(
    clock: Clock, direction: int, expected: int
) -> None:
    assert Rig(clock, gripper_init_direction=direction).one(769) == expected


def test_the_other_readable_registers_read_zero(rig: Rig) -> None:
    for address in (768, 770, 771, 772, 773, 1024, 1025, 1026, 1027, 1028, 1029, 1040):
        assert rig.read(address) == [0], address
    assert rig.read(768, 4) == [0, 0, 0, 0]
    assert rig.read(1037, 4) == [0, 0, 0, 0]


@pytest.mark.parametrize(
    ("address", "count"),
    [
        (0, 1),
        (255, 1),
        (255, 2),  # starts before the first block
        (257, 4),  # runs past 259
        (259, 2),
        (260, 1),
        (511, 2),
        (514, 2),
        (513, 3),
        (515, 1),
        (767, 1),
        (774, 1),
        (1023, 2),
        (1040, 2),
        (1041, 1),
        (65535, 1),
    ],
)
def test_a_range_not_wholly_inside_one_block_reads_minus_one(
    rig: Rig, address: int, count: int
) -> None:
    assert rig.read(address, count) is None


def test_blocks_are_read_whole(rig: Rig) -> None:
    assert rig.read(256, 4) is not None
    assert rig.read(512, 3) is not None
    assert rig.read(768, 4) is not None
    assert rig.read(770, 4) is not None
    assert rig.read(1024, 4) is not None
    assert rig.read(1037, 4) is not None
    assert rig.read(1040, 1) is not None


# -- writes: which registers, which values ----------------------------------------------------


@pytest.mark.parametrize("value", [20, 21, 50, 99, 100])
def test_force_accepts_20_to_100(rig: Rig, value: int) -> None:
    assert rig.write(257, value) is True
    assert rig.one(257) == value
    assert rig.gripper.view().force == value


@pytest.mark.parametrize("value", [0, 1, 19, 101, 1000, 65535])
def test_force_outside_20_to_100_answers_minus_one_and_keeps_the_value(
    rig: Rig, value: int
) -> None:
    assert rig.write(257, 70) is True
    assert rig.write(257, value) is False
    assert rig.one(257) == 70


@pytest.mark.parametrize("value", [0, 1, 500, 999, 1000])
def test_position_accepts_0_to_1000_and_stores_it_even_when_not_initialised(
    rig: Rig, value: int
) -> None:
    assert rig.write(259, value) is True
    assert rig.one(259) == value
    assert rig.gripper.view().reference == value
    # not initialised: stored, never obeyed
    rig.advance(10.0)
    assert (rig.position, rig.state, rig.init) == (0, 1, 0)


@pytest.mark.parametrize("value", [1001, 2000, 65535])
def test_position_above_1000_answers_minus_one(rig: Rig, value: int) -> None:
    assert rig.write(259, 300) is True
    assert rig.write(259, value) is False
    assert rig.one(259) == 300


@pytest.mark.parametrize("value", [0, 2, 164, 166, 256, 65535])
def test_initialise_register_takes_only_1_and_165(rig: Rig, value: int) -> None:
    assert rig.write(256, value) is False
    assert rig.one(256) == 0
    assert rig.gripper.view().forbidden_writes == 1  # anything but 256 with 1 is forbidden


@pytest.mark.parametrize("address", [512, 513, 514, 258])
def test_read_only_registers_and_258_refuse_writes(rig: Rig, address: int) -> None:
    before = rig.read(512, 3)
    assert rig.write(address, 1) is False
    assert rig.read(512, 3) == before
    assert rig.gripper.view().forbidden_writes == 1
    assert rig.gripper.view().writes_total == 1


@pytest.mark.parametrize("address", [768, 770, 771, 772, 773, 1024, 1026, 1029, 1035, 1040])
def test_settings_registers_take_any_write_count_it_forbidden_and_answer_zero(
    rig: Rig, address: int
) -> None:
    assert rig.write(address, 7) is True
    assert rig.gripper.view().forbidden_writes == 1
    assert rig.read(address) == [0]  # nothing is stored


def test_769_takes_a_write_counts_it_and_does_not_change_the_direction(clock: Clock) -> None:
    rig = Rig(clock)
    assert rig.write(769, 1) is True
    assert rig.gripper.view().forbidden_writes == 1
    assert rig.one(769) == 0


@pytest.mark.parametrize("address", [1025, 1027, 1028])
def test_unlisted_registers_inside_the_io_block_read_zero_and_refuse_writes(
    rig: Rig, address: int
) -> None:
    assert rig.read(address) == [0]
    assert rig.write(address, 1) is False


def test_a_write_outside_every_block_never_reaches_the_gripper(rig: Rig) -> None:
    assert rig.write(300, 1) is False
    assert rig.write(255, 1, 50) is False
    view = rig.gripper.view()
    assert (view.writes_total, view.forbidden_writes) == (0, 0)


def test_writes_total_counts_commands_and_forbidden_counts_registers(rig: Rig) -> None:
    assert rig.write(257, 60) is True  # allowed
    assert rig.write(259, 100) is True  # allowed
    assert rig.write(770, 1) is True  # forbidden, one register
    assert rig.write(1029, 1, 2, 3) is True  # forbidden, three registers
    assert rig.write(256, 165) is True  # forbidden (and obeyed)
    view = rig.gripper.view()
    assert (view.writes_total, view.forbidden_writes) == (5, 5)


def test_a_multi_register_write_with_one_refused_register_changes_nothing(rig: Rig) -> None:
    assert rig.write(257, 30, 5) is False  # 258 refuses
    assert rig.one(257) == 50
    assert rig.write(256, 1, 70, 0) is False  # 256 and 257 fine, but 258 refuses: nothing happens
    assert rig.one(256) == 0
    assert rig.one(257) == 50


def test_a_multi_register_write_applies_every_register(ready: Rig) -> None:
    assert ready.write(768, 0, 0, 0, 0) is True
    assert ready.write(1029, 0, 0, 0, 0) is True


# -- initialising ---------------------------------------------------------------------------


def test_initialising_reads_1_and_0_0_then_0_1_1_after_one_and_a_half_seconds(rig: Rig) -> None:
    assert rig.write(256, 1) is True
    assert (rig.one(256), rig.init, rig.state) == (1, 0, 0)
    rig.advance(1.4)
    assert (rig.one(256), rig.init, rig.state) == (1, 0, 0)
    rig.advance(0.2)
    assert (rig.one(256), rig.init, rig.state) == (0, 1, 1)
    view = rig.gripper.view()
    assert (view.initialised, view.state) == (True, 1)


def test_snapshot_view_during_initialising_is_not_initialised_and_moving(rig: Rig) -> None:
    rig.write(256, 1)
    rig.advance(0.5)
    view = rig.gripper.view()
    assert (view.initialised, view.state) == (False, 0)


def test_the_jaws_travel_to_the_open_end_during_direction_zero(rig: Rig) -> None:
    rig.write(256, 1)
    assert rig.position == 0
    rig.advance(0.75)
    assert rig.position == 500
    rig.advance(10.0)
    assert rig.position == 1000


def test_direction_one_travels_to_the_closed_end(clock: Clock) -> None:
    rig = Rig(clock, gripper_init_direction=1, gripper_initialised=True)
    assert rig.write(259, 1000) is True  # jaws open, then initialise toward closed
    rig.advance(5.0)
    assert rig.position == 1000
    rig.write(256, 1)
    rig.advance(0.75)
    assert rig.position == 500
    rig.advance(1.0)
    assert (rig.position, rig.init, rig.state) == (0, 1, 1)


def test_the_direction_of_the_registers_flips_the_reading_not_the_jaws(clock: Clock) -> None:
    rig = Rig(clock, gripper_open_at_1000=False)
    rig.write(256, 1)
    rig.advance(10.0)
    # direction 0 opens the jaws physically; register 0 is the open end here
    assert rig.position == 0
    assert rig.gripper.view().opening_permille == 1000


def test_initialising_with_165_takes_three_seconds_through_both_ends(rig: Rig) -> None:
    assert rig.write(256, 165) is True
    assert rig.gripper.view().forbidden_writes == 1
    assert (rig.one(256), rig.init, rig.state) == (1, 0, 0)
    rig.advance(0.75)
    assert rig.position == 0  # starts where it is (0); first leg is to the far end, 0
    rig.advance(0.75)  # 1.5 s: the middle, at the far end
    assert rig.position == 0
    rig.advance(0.75)
    assert rig.position == 500
    rig.advance(1.0)
    assert (rig.one(256), rig.init, rig.state, rig.position) == (0, 1, 1, 1000)


def test_165_from_the_open_end_visits_the_closed_end_in_the_middle(ready: Rig) -> None:
    ready.write(256, 165)
    ready.advance(0.75)
    assert ready.position == 500
    ready.advance(0.75)
    assert ready.position == 0
    ready.advance(1.0)
    assert ready.one(256) == 1  # 2.5 s of 3.0
    ready.advance(0.6)
    assert (ready.one(256), ready.position) == (0, 1000)


def test_initialising_drops_a_held_object(ready: Rig) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 0)
    ready.advance(5.0)
    assert (ready.state, ready.position) == (2, 400)
    ready.write(256, 1)
    assert ready.gripper.view().object_permille is None
    ready.advance(5.0)
    assert (ready.state, ready.position) == (1, 1000)


def test_a_position_written_during_initialising_is_stored_not_obeyed(rig: Rig) -> None:
    rig.write(256, 1)
    assert rig.write(259, 200) is True
    assert rig.one(259) == 200
    rig.advance(5.0)
    assert (rig.position, rig.state) == (1000, 1)


def test_initialising_again_clears_initialised_while_it_runs(ready: Rig) -> None:
    ready.write(256, 1)
    assert (ready.init, ready.one(256)) == (0, 1)


# -- moving: states, speed, force, direction ------------------------------------------------


def test_a_move_reads_moving_then_arrived_and_the_speed_follows_the_force(ready: Rig) -> None:
    assert ready.write(259, 0) is True
    assert ready.state == 0
    ready.advance(0.5)  # force 50: (400 + 8 * 50) = 800 per mille per second
    assert (ready.position, ready.state) == (600, 0)
    ready.advance(0.8)
    assert (ready.position, ready.state) == (0, 1)


@pytest.mark.parametrize(("force", "rate"), [(20, 560), (50, 800), (100, 1200)])
def test_speed_is_400_plus_8_times_the_force(ready: Rig, force: int, rate: int) -> None:
    ready.write(257, force)
    ready.write(259, 0)
    ready.advance(0.25)
    assert ready.position == 1000 - rate // 4


def test_a_force_written_during_a_move_changes_the_speed_from_then_on(ready: Rig) -> None:
    ready.write(259, 0)
    ready.advance(0.5)
    assert ready.position == 600
    ready.write(257, 100)
    ready.advance(0.25)
    assert ready.position == 300


def test_time_scale_multiplies_the_speed_and_divides_the_durations(clock: Clock) -> None:
    rig = Rig(clock, gripper_initialised=True, time_scale=4.0)
    rig.write(259, 0)
    rig.advance(0.125)
    assert rig.position == 600  # 800 * 4 * 0.125 = 400 travelled
    rig.write(256, 1)
    rig.advance(1.5 / 4 - 0.01)
    assert rig.one(256) == 1
    rig.advance(0.02)
    assert rig.one(256) == 0
    rig.write(256, 165)
    rig.advance(3.0 / 4 - 0.01)
    assert rig.one(256) == 1
    rig.advance(0.02)
    assert rig.one(256) == 0


def test_a_move_to_the_current_position_arrives_at_once(ready: Rig) -> None:
    ready.write(259, 1000)
    assert ready.state == 1


def test_a_move_can_be_redirected_while_moving(ready: Rig) -> None:
    ready.write(259, 0)
    ready.advance(0.5)
    ready.write(259, 1000)
    assert ready.state == 0
    ready.advance(0.25)
    assert ready.position == 800
    ready.advance(1.0)
    assert (ready.position, ready.state) == (1000, 1)


def test_the_registers_hold_the_opening_when_open_at_1000_is_true(clock: Clock) -> None:
    rig = Rig(clock, gripper_initialised=True)
    rig.write(259, 250)
    rig.advance(10.0)
    assert (rig.position, rig.gripper.view().opening_permille) == (250, 250)


def test_the_registers_hold_1000_minus_the_opening_when_open_at_1000_is_false(
    clock: Clock,
) -> None:
    rig = Rig(clock, gripper_initialised=True, gripper_open_at_1000=False)
    assert rig.position == 0  # open end after initialising
    rig.write(259, 750)  # register 750 means opening 250
    rig.advance(10.0)
    assert (rig.position, rig.gripper.view().opening_permille) == (750, 250)
    assert rig.gripper.view().reference == 750
    rig.write(259, 1000)  # register 1000 is the closed end
    rig.advance(10.0)
    assert rig.gripper.view().opening_permille == 0


def test_the_open_end_is_register_zero_after_homing_when_open_at_1000_is_false(
    clock: Clock,
) -> None:
    rig = Rig(clock, gripper_open_at_1000=False)
    rig.write(256, 1)
    rig.advance(2.0)
    assert (rig.position, rig.init) == (0, 1)


# -- the object in the jaws -------------------------------------------------------------------


def test_closing_on_an_object_stops_in_state_2_and_stays(ready: Rig) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 0)
    ready.advance(0.5)
    assert (ready.position, ready.state) == (600, 0)
    ready.advance(0.5)
    assert (ready.position, ready.state) == (400, 2)
    ready.advance(30.0)
    assert (ready.position, ready.state) == (400, 2)
    view = ready.gripper.view()
    assert (view.state, view.opening_permille, view.object_permille) == (2, 400, 400)


def test_removing_the_object_lets_the_jaws_go_on_and_report_3_at_the_reference(
    ready: Rig,
) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 100)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (400, 2)
    ready.gripper.set_object(None)
    assert ready.state == 0
    ready.advance(0.2)
    assert (ready.position, ready.state) == (240, 0)
    ready.advance(0.5)
    assert (ready.position, ready.state) == (100, 3)
    ready.advance(30.0)
    assert (ready.position, ready.state) == (100, 3)


def test_a_new_reference_clears_states_2_and_3(ready: Rig) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 100)
    ready.advance(5.0)
    assert ready.state == 2
    ready.write(259, 900)  # opening
    assert ready.state == 0
    ready.advance(5.0)
    assert (ready.position, ready.state) == (900, 1)
    ready.write(259, 0)  # catches again on the way
    ready.advance(5.0)
    assert (ready.position, ready.state) == (400, 2)
    ready.gripper.set_object(None)
    ready.advance(5.0)
    assert ready.state == 3
    ready.write(259, 0)  # a new reference, even the same one, clears state 3
    assert ready.state == 1


def test_a_new_closing_reference_on_a_held_object_holds_it_in_state_2(ready: Rig) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 100)
    ready.advance(5.0)
    ready.write(259, 50)
    assert ready.state == 2
    ready.advance(5.0)
    assert (ready.position, ready.state) == (400, 2)


def test_an_object_set_while_the_jaws_are_narrower_has_no_effect(ready: Rig) -> None:
    ready.write(259, 200)
    ready.advance(5.0)
    ready.gripper.set_object(500)
    ready.write(259, 0)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (0, 1)


def test_an_object_set_while_the_jaws_are_wider_changes_nothing_until_they_close(
    ready: Rig,
) -> None:
    ready.gripper.set_object(500)
    assert (ready.position, ready.state) == (1000, 1)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (1000, 1)


def test_an_object_set_during_the_closing_move_catches_it(ready: Rig) -> None:
    ready.write(259, 0)
    ready.advance(0.25)  # 800
    ready.gripper.set_object(500)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (500, 2)


def test_a_move_that_ends_on_the_object_width_arrives_in_state_1(ready: Rig) -> None:
    ready.gripper.set_object(400)
    ready.write(259, 400)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (400, 1)


def test_opening_is_never_blocked_by_an_object(ready: Rig) -> None:
    ready.write(259, 0)
    ready.advance(5.0)
    ready.gripper.set_object(400)  # narrower than the jaws: no effect
    ready.write(259, 1000)
    ready.advance(5.0)
    assert (ready.position, ready.state) == (1000, 1)


def test_the_object_blocks_with_the_registers_flipped_too(clock: Clock) -> None:
    rig = Rig(clock, gripper_initialised=True, gripper_open_at_1000=False)
    rig.gripper.set_object(400)  # a physical width: the register reads 600 when caught
    rig.write(259, 1000)  # register 1000 = fully closed
    rig.advance(5.0)
    assert (rig.position, rig.state, rig.gripper.view().opening_permille) == (600, 2, 400)


@pytest.mark.parametrize("bad", [-1, 1001, True, 1.5, "5"])
def test_set_object_validates_the_width(rig: Rig, bad: object) -> None:
    with pytest.raises(ValueError, match="width_permille"):
        rig.gripper.set_object(bad)  # type: ignore[arg-type]


# -- reset -----------------------------------------------------------------------------------


def test_reset_is_a_power_cycle_of_the_gripper(ready: Rig) -> None:
    ready.write(257, 90)
    ready.gripper.set_object(400)
    ready.write(259, 0)
    ready.advance(5.0)
    assert ready.state == 2
    ready.gripper.reset()
    assert (ready.init, ready.state, ready.one(257)) == (0, 1, 50)
    assert ready.position == 400  # the jaws stay where they are
    assert ready.one(259) == 400
    ready.write(259, 900)  # not initialised: not obeyed
    ready.advance(5.0)
    assert ready.position == 400


def test_reset_during_initialising_cancels_it(rig: Rig) -> None:
    rig.write(256, 1)
    rig.advance(0.5)
    rig.gripper.reset()
    assert (rig.one(256), rig.init) == (0, 0)
    rig.advance(5.0)
    assert (rig.one(256), rig.init, rig.position) == (0, 0, 333)


# -- the faults -----------------------------------------------------------------------------


def test_write_ignored_answers_zero_and_changes_nothing_but_the_counters(ready: Rig) -> None:
    ready.faults.gripper_write_ignored = True
    assert ready.write(257, 90) is True
    assert ready.write(259, 0) is True
    assert ready.write(256, 1) is True
    ready.advance(5.0)
    assert (ready.one(257), ready.one(259), ready.position, ready.init) == (50, 1000, 1000, 1)
    view = ready.gripper.view()
    assert view.writes_total == 3
    ready.faults.gripper_write_ignored = False
    ready.write(259, 0)
    ready.advance(5.0)
    assert ready.position == 0


def test_a_refused_value_is_still_refused_while_writes_are_ignored(ready: Rig) -> None:
    ready.faults.gripper_write_ignored = True
    assert ready.write(257, 5) is False


def test_home_stops_at_ends_initialising_with_the_jaws_at_that_opening(rig: Rig) -> None:
    rig.faults.gripper_home_stops_at = 500
    rig.write(256, 1)
    rig.advance(1.0)
    assert rig.one(256) == 1
    rig.advance(1.0)
    assert (rig.one(256), rig.init, rig.state, rig.position) == (0, 1, 1, 500)


def test_home_stops_at_applies_to_165_as_well(rig: Rig) -> None:
    rig.faults.gripper_home_stops_at = 300
    rig.write(256, 165)
    rig.advance(5.0)
    assert (rig.init, rig.position) == (1, 300)


def test_home_stops_at_is_a_physical_opening(clock: Clock) -> None:
    rig = Rig(clock, gripper_open_at_1000=False)
    rig.faults.gripper_home_stops_at = 300
    rig.write(256, 1)
    rig.advance(5.0)
    assert rig.position == 700
    assert rig.gripper.view().opening_permille == 300


def test_home_never_finishes_keeps_register_256_at_1(rig: Rig) -> None:
    rig.faults.gripper_home_never_finishes = True
    rig.write(256, 1)
    rig.advance(1000.0)
    assert (rig.one(256), rig.init, rig.state) == (1, 0, 0)
    assert rig.position == 1000  # the jaws did get to the end
    view = rig.gripper.view()
    assert (view.initialised, view.state) == (False, 0)


def test_home_instant_never_reads_1_and_ends_at_once(rig: Rig) -> None:
    rig.faults.gripper_home_instant = True
    assert rig.write(256, 1) is True
    assert (rig.one(256), rig.init, rig.state, rig.position) == (0, 1, 1, 1000)


def test_home_instant_with_stops_at(rig: Rig) -> None:
    rig.faults.gripper_home_instant = True
    rig.faults.gripper_home_stops_at = 640
    rig.write(256, 1)
    assert (rig.init, rig.position) == (1, 640)


def test_first_transaction_fails_hits_the_first_command_of_each_master(clock: Clock) -> None:
    rig = Rig(clock)
    rig.faults.gripper_first_transaction_fails = True
    assert rig.read(512, 3) is None
    assert rig.read(512, 3) is not None
    assert rig.write(257, 60) is True
    # a second master has its own first transaction
    assert rig.gripper.read(1, 512, 3, rig.sleep) is None
    assert rig.gripper.read(1, 512, 3, rig.sleep) is not None
    # a master made again is new
    rig.gripper.master_closed(0)
    rig.gripper.master_created(0)
    assert rig.write(257, 70) is False
    assert rig.write(257, 70) is True
    assert rig.one(257) == 70


def test_first_transaction_fails_does_not_apply_a_write(clock: Clock) -> None:
    rig = Rig(clock)
    rig.faults.gripper_first_transaction_fails = True
    assert rig.write(257, 90) is False
    assert rig.one(257) == 50
    assert rig.gripper.view().writes_total == 0


def test_silent_error_answers_minus_one_after_the_delay_and_changes_nothing(clock: Clock) -> None:
    rig = Rig(clock, time_scale=4.0)
    rig.faults.gripper_silent = "error"
    assert rig.read(512, 3) is None
    assert rig.write(257, 90) is False
    assert rig.slept == [0.2 / 4.0, 0.2 / 4.0]
    rig.faults.gripper_silent = "off"
    assert rig.one(257) == 50
    assert rig.gripper.view().writes_total == 0


def test_silent_timeout_never_answers(rig: Rig) -> None:
    rig.faults.gripper_silent = "timeout"
    with pytest.raises(NoReply):
        rig.read(512, 3)
    with pytest.raises(NoReply):
        rig.write(257, 90)
    rig.faults.gripper_silent = "off"
    assert rig.read(512, 3) is not None
    assert rig.one(257) == 50


def test_silent_only_applies_to_a_command_that_reaches_the_gripper_registers(rig: Rig) -> None:
    rig.faults.gripper_silent = "timeout"
    assert rig.read(0, 1) is None  # not one of its registers: the controller answers -1


def test_silent_must_be_one_of_the_three_modes() -> None:
    faults = Faults()
    for mode in ("off", "error", "timeout"):
        faults.gripper_silent = mode
    with pytest.raises(ValueError, match="gripper_silent"):
        faults.gripper_silent = "slow"
    assert faults.gripper_silent == "timeout"
    faults.reset()
    assert faults.gripper_silent == "off"


def test_writing_1_to_768_silences_the_gripper_for_one_and_a_half_seconds(clock: Clock) -> None:
    rig = Rig(clock, time_scale=2.0)
    assert rig.write(768, 1) is True
    assert rig.gripper.view().forbidden_writes == 1
    assert rig.read(512, 3) is None
    assert rig.slept == [0.2 / 2.0]
    assert rig.write(257, 90) is False
    rig.advance(1.5 / 2.0 - 0.01)
    assert rig.read(512, 3) is None
    rig.advance(0.02)
    assert rig.read(512, 3) is not None
    assert rig.write(257, 90) is True
    assert rig.one(257) == 90


def test_writing_another_value_to_768_does_not_silence_it(rig: Rig) -> None:
    assert rig.write(768, 0) is True
    assert rig.read(512, 3) is not None
    assert rig.slept == []


def test_the_silence_after_768_does_not_stop_the_jaws(ready: Rig) -> None:
    ready.write(259, 0)
    ready.write(768, 1)
    ready.advance(0.5)
    assert ready.gripper.view().opening_permille == 600


def test_the_silence_after_768_ends_with_a_reset(rig: Rig) -> None:
    rig.write(768, 1)
    rig.gripper.reset()
    assert rig.read(512, 3) is not None


# -- the command path over raw sockets --------------------------------------------------------

CREATE = "ModbusCreate(127.0.0.1,60000,1,1)"
Dial = Callable[[FakeRobot], socket.socket]


@pytest.fixture
def make(fake_robot_factory: FakeRobotFactory) -> Callable[..., FakeRobot]:
    def build(**config: object) -> FakeRobot:
        config.setdefault("time_scale", 50.0)
        return fake_robot_factory(FakeRobotConfig(**config))  # type: ignore[arg-type]

    return build


@pytest.fixture
def dash() -> Iterator[Dial]:
    socks: list[socket.socket] = []

    def open_one(fake: FakeRobot) -> socket.socket:
        sock = connect(fake.host, fake.dashboard_port)
        socks.append(sock)
        return sock

    yield open_one
    for sock in socks:
        sock.close()


def reply(error_id: int, body: str, command: str) -> bytes:
    return f"{error_id},{{{body}}},{command};".encode("ascii")


def get(sock: socket.socket, index: int, address: int, count: int = 1, kind: str = "") -> bytes:
    suffix = f",{kind}" if kind else ""
    return exchange(sock, f"GetHoldRegs({index},{address},{count}{suffix})")


def put(sock: socket.socket, index: int, address: int, *values: int, kind: str = "") -> bytes:
    suffix = f",{kind}" if kind else ""
    body = ",".join(str(v) for v in values)
    return exchange(sock, f"SetHoldRegs({index},{address},{len(values)},{{{body}}}{suffix})")


def test_registers_are_read_and_written_over_the_dashboard_port(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    assert exchange(sock, CREATE) == reply(0, "0", CREATE)
    command = "GetHoldRegs(0,512,3,U16)"
    assert exchange(sock, command) == reply(0, "0,1,0", command)
    command = "GetHoldRegs(0,256,4)"
    assert exchange(sock, command) == reply(0, "0,50,0,0", command)
    command = "SetHoldRegs(0,257,1,{80},U16)"
    assert exchange(sock, command) == reply(0, "", command)
    command = "SetHoldRegs(0,257,1,{80})"
    assert exchange(sock, command) == reply(0, "", command)
    command = "GetHoldRegs(0,257,1)"
    assert exchange(sock, command) == reply(0, "80", command)
    snap = robot.snapshot()
    assert (snap.gripper_force, snap.gripper_writes_total, snap.gripper_forbidden_writes) == (
        80,
        2,
        0,
    )


def test_homing_and_a_move_over_the_dashboard_port(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(time_scale=2.0)
    sock = dash(robot)
    exchange(sock, CREATE)
    assert put(sock, 0, 256, 1) == reply(0, "", "SetHoldRegs(0,256,1,{1})")
    assert get(sock, 0, 256) == reply(0, "1", "GetHoldRegs(0,256,1)")
    wait_until(lambda: robot.snapshot().gripper_initialised, what="initialising to end")
    assert get(sock, 0, 512, 3) == reply(0, "1,1,1000", "GetHoldRegs(0,512,3)")
    put(sock, 0, 259, 300)
    assert robot.snapshot().gripper_reference == 300
    wait_until(lambda: robot.snapshot().gripper_state == 1, what="arrival")
    assert get(sock, 0, 514) == reply(0, "300", "GetHoldRegs(0,514,1)")
    assert robot.snapshot().gripper_opening_permille == 300


def test_the_jaws_move_on_the_tick_without_any_command(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(time_scale=20.0, gripper_initialised=True)
    sock = dash(robot)
    exchange(sock, CREATE)
    put(sock, 0, 259, 0)
    # no further register command is sent: the tick advances the jaws
    wait_until(lambda: robot.snapshot().gripper_opening_permille == 0, what="the jaws closed")
    assert robot.snapshot().gripper_state == 1


def test_an_object_is_caught_and_released_through_the_control_methods(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(time_scale=20.0, gripper_initialised=True)
    sock = dash(robot)
    exchange(sock, CREATE)
    robot.set_gripper_object(350)
    assert robot.snapshot().gripper_object_permille == 350
    put(sock, 0, 259, 0)
    wait_until(lambda: robot.snapshot().gripper_state == 2, what="caught")
    assert get(sock, 0, 513, 2) == reply(0, "2,350", "GetHoldRegs(0,513,2)")
    robot.set_gripper_object(None)
    wait_until(lambda: robot.snapshot().gripper_state == 3, what="dropped")
    assert get(sock, 0, 513, 2) == reply(0, "3,0", "GetHoldRegs(0,513,2)")
    robot.set_gripper_object(350)  # narrower than nothing: the jaws are at 0, no effect
    assert robot.snapshot().gripper_state == 3
    robot.reset_gripper()
    snap = robot.snapshot()
    assert (snap.gripper_initialised, snap.gripper_state) == (False, 1)


def test_a_master_with_another_slave_id_reaches_nothing(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    other = "ModbusCreate(127.0.0.1,60000,2,1)"
    assert exchange(sock, other) == reply(0, "0", other)
    assert get(sock, 0, 512, 3) == reply(-1, "", "GetHoldRegs(0,512,3)")
    assert put(sock, 0, 257, 60) == reply(-1, "", "SetHoldRegs(0,257,1,{60})")
    assert exchange(sock, CREATE) == reply(0, "1", CREATE)
    assert get(sock, 1, 512, 3) == reply(0, "0,1,0", "GetHoldRegs(1,512,3)")
    assert robot.snapshot().gripper_writes_total == 0


def test_the_gripper_slave_id_is_configurable(make: Callable[..., FakeRobot], dash: Dial) -> None:
    robot = make(gripper_slave_id=7)
    sock = dash(robot)
    assert exchange(sock, CREATE) == reply(0, "0", CREATE)
    assert get(sock, 0, 512) == reply(-1, "", "GetHoldRegs(0,512,1)")
    seven = "ModbusCreate(127.0.0.1,60000,7,1)"
    assert exchange(sock, seven) == reply(0, "1", seven)
    assert get(sock, 1, 512) == reply(0, "0", "GetHoldRegs(1,512,1)")


def test_each_master_index_is_its_own_handle_and_a_closed_one_answers_minus_one(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    exchange(sock, CREATE)
    exchange(sock, CREATE)
    assert get(sock, 0, 512) == reply(0, "0", "GetHoldRegs(0,512,1)")
    assert get(sock, 1, 512) == reply(0, "0", "GetHoldRegs(1,512,1)")
    assert put(sock, 1, 257, 77) == reply(0, "", "SetHoldRegs(1,257,1,{77})")
    assert get(sock, 0, 257) == reply(0, "77", "GetHoldRegs(0,257,1)")  # one gripper behind both
    close = "ModbusClose(0)"
    assert exchange(sock, close) == reply(0, "", close)
    assert get(sock, 0, 512) == reply(-1, "", "GetHoldRegs(0,512,1)")
    assert put(sock, 0, 257, 60) == reply(-1, "", "SetHoldRegs(0,257,1,{60})")
    assert get(sock, 1, 512) == reply(0, "0", "GetHoldRegs(1,512,1)")
    for index in (2, 4, 5, 9, -1):
        assert get(sock, index, 512) == reply(-1, "", f"GetHoldRegs({index},512,1)")


def test_the_master_and_the_gripper_survive_a_dropped_connection(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    first = dash(robot)
    exchange(first, CREATE)
    put(first, 0, 257, 66)
    robot.drop_connections("dashboard")
    wait_until(lambda: robot.snapshot().connections_open["dashboard"] == 0, what="dropped")
    second = dash(robot)
    assert get(second, 0, 257) == reply(0, "66", "GetHoldRegs(0,257,1)")


def test_a_type_other_than_u16_answers_minus_one(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    exchange(sock, CREATE)
    for kind in ("U32", "F32", "u16", "S16"):
        assert get(sock, 0, 512, 1, kind) == reply(-1, "", f"GetHoldRegs(0,512,1,{kind})")
        assert put(sock, 0, 257, 60, kind=kind) == reply(
            -1, "", f"SetHoldRegs(0,257,1,{{60}},{kind})"
        )
    assert get(sock, 0, 512, 1, "U16") == reply(0, "0", "GetHoldRegs(0,512,1,U16)")
    assert robot.snapshot().gripper_force == 50


def test_refusals_carry_the_error_ids_of_the_specification(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    exchange(sock, CREATE)
    assert get(sock, 0, 512, 5) == reply(-40003, "", "GetHoldRegs(0,512,5)")
    assert get(sock, 0, 512, 0) == reply(-40003, "", "GetHoldRegs(0,512,0)")
    assert get(sock, 0, 511, 2) == reply(-1, "", "GetHoldRegs(0,511,2)")
    assert get(sock, 0, 0, 1) == reply(-1, "", "GetHoldRegs(0,0,1)")
    assert put(sock, 0, 257, 5) == reply(-1, "", "SetHoldRegs(0,257,1,{5})")
    assert put(sock, 0, 259, 1001) == reply(-1, "", "SetHoldRegs(0,259,1,{1001})")
    assert put(sock, 0, 256, 0) == reply(-1, "", "SetHoldRegs(0,256,1,{0})")
    assert put(sock, 0, 512, 1) == reply(-1, "", "SetHoldRegs(0,512,1,{1})")
    assert put(sock, 0, 257, 70000) == reply(-40004, "", "SetHoldRegs(0,257,1,{70000})")
    assert put(sock, 0, 257, -1) == reply(-40004, "", "SetHoldRegs(0,257,1,{-1})")
    snap = robot.snapshot()
    assert snap.gripper_force == 50
    assert snap.gripper_forbidden_writes == 2  # 256 with 0, and 512


def test_forbidden_writes_are_counted_over_the_wire(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    exchange(sock, CREATE)
    assert put(sock, 0, 256, 165) == reply(0, "", "SetHoldRegs(0,256,1,{165})")
    assert put(sock, 0, 768, 0) == reply(0, "", "SetHoldRegs(0,768,1,{0})")
    assert put(sock, 0, 1024, 1) == reply(0, "", "SetHoldRegs(0,1024,1,{1})")
    snap = robot.snapshot()
    assert (snap.gripper_forbidden_writes, snap.gripper_writes_total) == (3, 3)


def test_a_register_command_never_changes_unmodelled_commands(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    sock = dash(robot)
    exchange(sock, CREATE)
    get(sock, 0, 512, 3)
    assert robot.snapshot().unmodelled_commands == ()
    names = [c.name for c in robot.received()]
    assert names == ["modbuscreate", "getholdregs"]


def test_fault_first_transaction_fails_over_the_wire(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    robot.faults.gripper_first_transaction_fails = True
    sock = dash(robot)
    exchange(sock, CREATE)
    assert get(sock, 0, 512, 3) == reply(-1, "", "GetHoldRegs(0,512,3)")
    assert get(sock, 0, 512, 3) == reply(0, "0,1,0", "GetHoldRegs(0,512,3)")
    exchange(sock, "ModbusClose(0)")
    exchange(sock, CREATE)
    assert get(sock, 0, 512, 3) == reply(-1, "", "GetHoldRegs(0,512,3)")


def test_fault_silent_error_over_the_wire_answers_late(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(time_scale=10.0)
    robot.faults.gripper_silent = "error"
    sock = dash(robot)
    exchange(sock, CREATE)
    assert get(sock, 0, 512, 3) == reply(-1, "", "GetHoldRegs(0,512,3)")
    assert put(sock, 0, 257, 60) == reply(-1, "", "SetHoldRegs(0,257,1,{60})")
    assert robot.snapshot().gripper_force == 50


def test_fault_silent_timeout_over_the_wire_sends_nothing_and_keeps_the_connection(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    robot.faults.gripper_silent = "timeout"
    sock = dash(robot)
    exchange(sock, CREATE)
    sock.sendall(b"GetHoldRegs(0,512,3)")
    wait_until(lambda: len(robot.received()) == 2, what="the command recorded")
    sock.settimeout(0.2)
    with pytest.raises(TimeoutError):
        sock.recv(10)
    robot.faults.gripper_silent = "off"
    sock.settimeout(3.0)
    assert get(sock, 0, 512, 3) == reply(0, "0,1,0", "GetHoldRegs(0,512,3)")


def test_fault_write_ignored_over_the_wire(make: Callable[..., FakeRobot], dash: Dial) -> None:
    robot = make()
    robot.faults.gripper_write_ignored = True
    sock = dash(robot)
    exchange(sock, CREATE)
    assert put(sock, 0, 257, 99) == reply(0, "", "SetHoldRegs(0,257,1,{99})")
    assert get(sock, 0, 257) == reply(0, "50", "GetHoldRegs(0,257,1)")


def test_fault_home_instant_never_reads_one_over_the_wire(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make()
    robot.faults.gripper_home_instant = True
    sock = dash(robot)
    exchange(sock, CREATE)
    put(sock, 0, 256, 1)
    assert get(sock, 0, 256, 1) == reply(0, "0", "GetHoldRegs(0,256,1)")
    assert get(sock, 0, 512, 3) == reply(0, "1,1,1000", "GetHoldRegs(0,512,3)")


def test_fault_home_never_finishes_over_the_wire(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(time_scale=50.0)
    robot.faults.gripper_home_never_finishes = True
    sock = dash(robot)
    exchange(sock, CREATE)
    put(sock, 0, 256, 1)
    wait_until(
        lambda: robot.snapshot().gripper_opening_permille == 1000, what="the jaws at the end"
    )
    assert get(sock, 0, 256, 1) == reply(0, "1", "GetHoldRegs(0,256,1)")
    assert get(sock, 0, 512, 3) == reply(0, "0,0,1000", "GetHoldRegs(0,512,3)")


def test_the_gripper_keeps_its_state_when_the_arm_is_disabled_or_powered_off(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(gripper_initialised=True)
    sock = dash(robot)
    exchange(sock, CREATE)
    put(sock, 0, 257, 88)
    robot.set_power(powered=True, enabled=True)
    robot.set_power(powered=False, enabled=False)
    assert get(sock, 0, 512, 1) == reply(0, "1", "GetHoldRegs(0,512,1)")
    assert get(sock, 0, 257, 1) == reply(0, "88", "GetHoldRegs(0,257,1)")


def test_leaked_masters_carry_the_gripper_slave_id(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(gripper_slave_id=3)
    robot.leak_modbus_masters(2)
    sock = dash(robot)
    assert get(sock, 0, 512) == reply(0, "0", "GetHoldRegs(0,512,1)")


@pytest.mark.parametrize(
    "config",
    [{"gripper_init_direction": 2}, {"gripper_slave_id": 0}, {"gripper_slave_id": 248}],
)
def test_an_invalid_gripper_configuration_is_refused(config: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="gripper_"):
        FakeRobot(FakeRobotConfig(**config))


def test_set_gripper_object_validates_on_the_robot(make: Callable[..., FakeRobot]) -> None:
    robot = make()
    with pytest.raises(ValueError, match="width_permille"):
        robot.set_gripper_object(1001)
    assert robot.snapshot().gripper_object_permille is None


# -- the standalone process -------------------------------------------------------------------


def test_the_control_line_drives_the_gripper_and_its_faults() -> None:
    sim = SimProcess("--time-scale", "50")
    try:
        snap = sim.ok("snapshot")
        assert (snap["gripper_object_permille"], snap["gripper_state"]) == (None, 1)
        sim.ok("set_gripper_object", width_permille=420)
        assert sim.ok("snapshot")["gripper_object_permille"] == 420
        sim.ok("set_gripper_object", width_permille=None)
        assert sim.ok("snapshot")["gripper_object_permille"] is None
        assert sim.call("set_gripper_object", width_permille=2000)["ok"] is False
        assert sim.call("set_gripper_object", width_permille="wide")["ok"] is False
        assert sim.call("set_gripper_object", width_permille=True)["ok"] is False
        assert sim.call("set_gripper_object")["ok"] is True  # no width: remove
        sim.ok("reset_gripper")
        for name, value in (
            ("gripper_first_transaction_fails", True),
            ("gripper_write_ignored", True),
            ("gripper_home_never_finishes", True),
            ("gripper_home_instant", True),
            ("gripper_home_stops_at", 400),
            ("gripper_home_stops_at", None),
            ("gripper_silent", "error"),
            ("gripper_silent", "timeout"),
            ("gripper_silent", "off"),
            ("modbus_create_fails", True),
        ):
            sim.ok("set_fault", name=name, value=value)
        assert sim.call("set_fault", name="gripper_silent", value="slow")["ok"] is False
        assert sim.call("set_fault", name="gripper_silent", value=1)["ok"] is False
        assert sim.call("set_fault", name="gripper_write_ignored", value=1)["ok"] is False
        assert sim.call("set_fault", name="gripper_home_stops_at", value="x")["ok"] is False
        assert sim.ok("reset_faults") is None
    finally:
        sim.kill()


def test_the_control_line_snapshot_carries_every_gripper_field() -> None:
    sim = SimProcess()
    try:
        snap = sim.ok("snapshot")
        for name in (
            "gripper_opening_permille",
            "gripper_initialised",
            "gripper_state",
            "gripper_force",
            "gripper_reference",
            "gripper_object_permille",
            "gripper_writes_total",
            "gripper_forbidden_writes",
        ):
            assert name in snap
        assert snap["unmodelled_commands"] == []
    finally:
        sim.kill()
