"""T6.7: the end-effector manager as a unit (M6 section 7, criteria 1 to 9; gripper.md 3 to 9).

The manager is driven through its public signature: a scripted ``RegisterLink``, a ``facts``
callable, an injected clock and ``cycle`` called directly (``tests/eeutil.py``). Most scenarios
run against the fake robot's gripper model (``backend/sim/gripper.py``) behind an adapter that
answers as the fake robot does; the cases the model cannot produce use a list of prepared
answers. The rig's guard fails a test at once on two exchanges in one cycle, an exchange while
the facts forbid one, a write while the Stop latch is set, or a command text outside the
allow-list; and every scenario on the model ends by checking that the model counted no
forbidden write (``gripper_forbidden_writes``).

The tests that the M6 file (13.1) lists as proven by breaking the product say in their docstring
which one-line change made them fail. Expectations come from the specification and the rulings
(117, 120), not from the product's code.
"""

from __future__ import annotations

import itertools
import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from backend import __version__
from backend.api.routes_views import StateBuilder
from backend.core.config import EndEffectorConfig
from backend.core.drivers import DhAg145Driver
from backend.core.end_effector import (
    COMMS_REASONS,
    CONNECT_TIMEOUT_S,
    EE_WAKE_SLICE_S,
    HOME_FAILURE_REASONS,
    HOME_START_TIMEOUT_S,
    HOME_TIMEOUT_S,
    MOVE_MIN_INTERVAL_S,
    POLL_ACTIVE_S,
    POLL_IDLE_S,
    EndEffectorFacts,
    EndEffectorManager,
    ExchangeOutcome,
    confirmation_path,
)
from backend.core.events import EventBus
from backend.core.snapshot import (
    AlarmView,
    ControlView,
    EndEffectorView,
    HealthCounters,
    LinkState,
    LinkStatus,
    RobotSnapshot,
    StopView,
)
from backend.core.state_machine import RobotState
from tests.coreutil import make_config
from tests.eeutil import (
    CLOSED,
    MS,
    NS,
    OK,
    REJECTED,
    TIMEOUT,
    UNSENT,
    Call,
    FakeClock,
    ModelLink,
    Rig,
    ScriptedLink,
    connect_commands,
    connect_script,
    ok,
    use_clock,
)

# The end of the rejected-write notices (BOARD.md ruling 136(f)).
_LOOK_FIRST = "Look at the jaws before you press again."

POLL = "GetHoldRegs(0,512,3,U16)"
CLOSE0 = "ModbusClose(0)"
CREATE = "ModbusCreate(127.0.0.1,60000,1,1)"
QUIET_S = 60.0  # criterion 2: "for at least 60 s of injected time"


def ee_config(**changes: Any) -> EndEffectorConfig:
    return EndEffectorConfig(driver="dh_ag145", **changes)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    use_clock(monkeypatch, fake)
    return fake


ModelFactory = Callable[..., Rig]
ScriptFactory = Callable[..., Rig]


@pytest.fixture
def model(clock: FakeClock, tmp_path: Path) -> Iterator[ModelFactory]:
    """A rig on the gripper model; at the end every model has counted no forbidden write."""
    rigs: list[Rig] = []

    def make(
        *,
        exchange_s: float = 0.005,
        config: EndEffectorConfig | None = None,
        data_dir: Path | None = None,
        rig: dict[str, Any] | None = None,
        **gripper: Any,
    ) -> Rig:
        link = ModelLink(clock, exchange_s=exchange_s, **gripper)
        made = Rig(
            link,
            clock,
            data_dir if data_dir is not None else tmp_path / "data",
            config=config if config is not None else ee_config(),
            **(rig or {}),
        )
        rigs.append(made)
        return made

    yield make
    for made in rigs:
        assert made.model.gripper.view().forbidden_writes == 0


@pytest.fixture
def scripted(clock: FakeClock, tmp_path: Path) -> ScriptFactory:
    def make(
        answers: list[Any] | None = None,
        *,
        default: Any = None,
        config: EndEffectorConfig | None = None,
        **rig: Any,
    ) -> Rig:
        link = ScriptedLink(clock, answers or [], default=default)
        return Rig(link, clock, tmp_path / "data", config=config or ee_config(), **rig)

    return make


def connected(model: ModelFactory, **gripper: Any) -> Rig:
    rig = model(**gripper)
    rig.connect_ok()
    return rig


def homed(model: ModelFactory, **gripper: Any) -> Rig:
    rig = connected(model, **gripper)
    rig.home_ok()
    return rig


def seconds(t_ns: int, since_ns: int) -> float:
    return (t_ns - since_ns) / NS


def polls(calls: list[Call]) -> list[Call]:
    return [call for call in calls if call.command == POLL]


def no_command_for(rig: Rig, seconds_: float = QUIET_S) -> None:
    before = len(rig.calls)
    rig.run_for(seconds_)
    assert rig.commands(before) == []


# == criterion 1: nothing before Connect; the open procedure ====================================


def test_nothing_is_sent_before_connect_whatever_the_facts(model: ModelFactory) -> None:
    """Ruling 117(a). Every combination of the facts, for 128 s of injected time, with every
    gripper command tried: no exchange.

    Proven by breaking the product: with ``self._connect_requested_ns`` initialised to
    ``clock_ns()`` instead of ``None`` in ``EndEffectorManager.__init__`` (as if Connect had been
    pressed at start), the first cycle sends ``ModbusCreate`` and this test fails.
    """
    rig = model(gripper_initialised=True)
    for combination in reversed(range(64)):  # all facts true first
        bits = [bool(combination >> shift & 1) for shift in range(6)]
        rig.facts.link_up, rig.facts.powered, rig.facts.may_exchange = bits[:3]
        rig.facts.stop_latched, rig.facts.session_enabled = bits[3:5]
        if bits[5]:
            rig.facts.dashboard_connection += 1
        assert rig.manager.home() == "end_effector_down"
        assert rig.manager.move(500, None) == "end_effector_down"
        assert rig.manager.set_force(50) == "end_effector_down"
        rig.run_for(2.0)
    assert rig.calls == []
    view = rig.view()
    assert (view.comms, view.reason, view.homed, view.connecting) == (
        "not_connected",
        None,
        None,
        False,
    )
    assert rig.ee_events() == []


def test_a_restarted_manager_sends_nothing_until_connect(model: ModelFactory) -> None:
    """Ruling 117(a): a server started again sends no Modbus command until Connect gripper.

    Proven by breaking the product: the same change as the test above makes the restarted
    manager send ``ModbusCreate`` in its first cycle.
    """
    rig = homed(model)
    rig.restart()
    before = len(rig.calls)
    rig.run_for(QUIET_S)
    assert rig.commands(before) == []
    assert rig.view().comms == "not_connected"
    rig.connect_ok()
    # the new run remembers no stale index; the old master is still held in the model
    assert rig.commands(before)[:5] == connect_commands(index=1)


def test_connect_runs_the_open_procedure_one_exchange_per_cycle(model: ModelFactory) -> None:
    """Proven by breaking the product: with the last line of ``_work``, ``return
    self._clock_ns()``, changed to ``return self._work(facts, self._clock_ns())`` (the next
    exchange in the same cycle) this fails: the rig's guard sees two exchanges in one cycle."""
    rig = model(gripper_initialised=True)
    assert rig.manager.connect() is None
    assert rig.view().connecting is True  # at acceptance
    expected = connect_commands()
    for step, command in enumerate(expected):
        assert rig.view().comms == "not_connected"
        assert rig.view().connecting is True
        before = len(rig.calls)
        rig.cycle()
        assert rig.commands(before) == [command], step
        assert rig.calls[-1].origin == "operator"
        assert rig.ee_events()[0] == ("connecting", None)
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("ok", None, False)
    assert (view.force_percent, view.target_permille, view.opening_permille) == (50, 1000, 1000)
    assert view.grasp == "at_target"
    assert view.homed is False  # initialised, but no stored confirmation
    assert rig.whats() == ["connecting", "comms_restored"]
    assert any(published.connecting for published in rig.published)
    assert rig.published[-1] == view


def test_connect_closes_the_indices_remembered_as_stale_first(model: ModelFactory) -> None:
    """Criterion 8 and gripper.md 3 step 1: reconnects do not leak masters."""
    rig = connected(model)
    rig.facts.drop_link()
    rig.run_for(1.0)
    rig.facts.link_back()
    no_command_for(rig, 5.0)
    before = len(rig.calls)
    rig.connect_ok()
    assert rig.commands(before)[:6] == [CLOSE0, *connect_commands(index=0)]
    assert rig.model.masters_held == 1


def test_a_rejected_create_closes_all_five_once_and_creates_again(model: ModelFactory) -> None:
    rig = model()
    rig.model.leak(0, 1, 2, 3, 4)  # a killed server's masters, unknown to this run
    rig.connect_ok()
    closes = [f"ModbusClose({index})" for index in range(5)]
    assert rig.commands()[:12] == [CREATE, *closes, *connect_commands(index=0)]
    assert rig.view().comms == "ok"
    assert rig.model.masters_held == 1


def test_two_rejected_creates_fail_with_no_master_and_nothing_more(model: ModelFactory) -> None:
    rig = model()
    rig.model.create_fails = True
    assert rig.manager.connect() is None
    rig.run_until(lambda: not rig.view().connecting, within_s=2.0)
    closes = [f"ModbusClose({index})" for index in range(5)]
    assert rig.commands() == [CREATE, *closes, CREATE]
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("failed", "no_master", False)
    assert rig.ee_events() == [("connecting", None), ("comms_failed", "no_master")]
    no_command_for(rig)


@pytest.mark.parametrize("body", ["5", "-1", "x", "1,2", ""])
def test_a_create_reply_that_is_not_an_index_is_a_rejected_create(
    scripted: ScriptFactory, body: str
) -> None:
    rig = scripted([ok(body), *[OK] * 5, *connect_script(index=3)])
    rig.connect_ok()
    closes = [f"ModbusClose({index})" for index in range(5)]
    assert rig.commands() == [CREATE, *closes, *connect_commands(index=3)]


@pytest.mark.parametrize("failing", [1, 2, 3, 4])
def test_a_rejected_read_at_connect_closes_the_master_and_fails_no_answer(
    model: ModelFactory, failing: int
) -> None:
    rig = model(gripper_initialised=True)
    expected = connect_commands()
    rig.model.when(expected[failing], REJECTED)
    assert rig.manager.connect() is None
    rig.run_until(lambda: not rig.view().connecting, within_s=2.0)
    rig.run_for(1.0)
    assert rig.commands() == [*expected[: failing + 1], CLOSE0]
    assert rig.calls[-1].origin == "server"
    assert (rig.view().comms, rig.view().reason) == ("failed", "no_answer")
    assert rig.ee_events()[-1] == ("comms_failed", "no_answer")
    assert rig.model.masters_held == 0
    no_command_for(rig)


@pytest.mark.parametrize(
    ("status", "force", "reference", "direction"),
    [
        ("2,1,1000", "50", "1000", "0"),  # 512 is 0 or 1
        ("1,4,1000", "50", "1000", "0"),  # 513 is 0 to 3
        ("1,1,1001", "50", "1000", "0"),  # 514 is 0 to 1000
        ("1,1", "50", "1000", "0"),
        ("1,1,1000", "1.5", "1000", "0"),  # not an integer
        ("1,1,1000", "50", "abc", "0"),
        ("1,1,1000", "65536", "1000", "0"),  # beyond 16 bits
        ("1,1,1000", "50", "1000", "2"),  # 769 is 0 or 1
    ],
)
def test_a_read_out_of_range_or_not_an_integer_at_connect_is_a_failed_read(
    scripted: ScriptFactory, status: str, force: str, reference: str, direction: str
) -> None:
    """Ruling 120(a): the status registers keep their ranges; a malformed value is rejected."""
    script = connect_script(status=status, force=force, reference=reference, direction=direction)
    bad = next(i for i, (a, b) in enumerate(zip(script, connect_script(), strict=True)) if a != b)
    rig = scripted([*script[: bad + 1], OK])
    assert rig.manager.connect() is None
    rig.run_until(lambda: not rig.view().connecting, within_s=2.0)
    rig.run_for(1.0)
    assert rig.commands() == [*connect_commands()[: bad + 1], CLOSE0]
    assert (rig.view().comms, rig.view().reason) == ("failed", "no_answer")


@pytest.mark.parametrize(
    ("force", "reference", "open_at_1000", "force_seen", "target_seen"),
    [
        ("0", "1000", True, 0, 1000),
        ("150", "1000", True, 150, 1000),
        ("65535", "1000", True, 65535, 1000),
        ("50", "4000", True, 50, None),  # out of 0..1000: no value (ruling 134(f), R4A-N8)
        ("50", "4000", False, 50, None),
        ("65535", "65535", True, 65535, None),
        ("50", "1001", True, 50, None),
        ("50", "300", False, 50, 700),
    ],
)
def test_setting_registers_read_at_connect_are_accepted_as_any_u16(
    scripted: ScriptFactory,
    force: str,
    reference: str,
    open_at_1000: bool,
    force_seen: int,
    target_seen: int | None,
) -> None:
    """Ruling 120(a): registers 257 and 259 are accepted as any 16-bit value READ: the Connect
    succeeds (`comms` ok) whatever they hold. The force is reported as read; a target register
    outside 0 to 1000 is reported as no value (ruling 134(f), R4A-N8), never converted."""
    status = "1,1,1000" if open_at_1000 else "1,1,0"
    rig = scripted(
        connect_script(status=status, force=force, reference=reference),
        default=ok(status),
        config=ee_config(open_at_1000=open_at_1000),
    )
    rig.connect_ok()
    view = rig.view()
    assert (view.comms, view.force_percent, view.target_permille) == ("ok", force_seen, target_seen)
    assert view.opening_permille == 1000


def test_connect_ends_at_the_connect_timeout_when_its_exchanges_stay_unsent(
    scripted: ScriptFactory, clock: FakeClock
) -> None:
    rig = scripted(default=UNSENT)
    start_ns = clock()
    assert rig.manager.connect() is None
    rig.run_for(CONNECT_TIMEOUT_S - 0.001)
    assert rig.view().connecting is True
    assert rig.view().comms == "not_connected"
    rig.run_for(0.002)
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("failed", "connect_timeout", False)
    assert seconds(clock(), start_ns) == pytest.approx(CONNECT_TIMEOUT_S, abs=0.0011)
    assert rig.ee_events()[-1] == ("comms_failed", "connect_timeout")
    failed = [e for e in rig.all_events() if e.data.get("what") == "comms_failed"]
    assert "10 seconds" in failed[-1].message
    assert {call.outcome.kind for call in rig.calls if call.outcome} == {"unsent"}


def test_connect_timeout_also_when_exchanges_may_not_start(scripted: ScriptFactory) -> None:
    rig = scripted()
    rig.facts.may_exchange = False
    assert rig.manager.connect() is None
    rig.run_for(CONNECT_TIMEOUT_S - 0.001)
    assert rig.view().connecting is True
    rig.run_for(0.002)
    assert (rig.view().comms, rig.view().reason) == ("failed", "connect_timeout")
    assert rig.calls == []


def test_a_master_created_before_the_connect_timeout_is_closed_once(
    scripted: ScriptFactory,
) -> None:
    rig = scripted([ok("2")])
    assert rig.manager.connect() is None
    rig.cycle()  # ModbusCreate answered 2
    rig.facts.may_exchange = False  # the reads cannot start
    rig.run_for(CONNECT_TIMEOUT_S + 0.1)
    assert rig.view().reason == "connect_timeout"

    def only_the_close(command: str) -> ExchangeOutcome:
        assert command == "ModbusClose(2)", command
        return OK

    rig.link.default = only_the_close
    rig.facts.may_exchange = True
    before = len(rig.calls)
    rig.run_for(QUIET_S)
    assert rig.commands(before) == ["ModbusClose(2)"]


def test_an_unsent_close_is_tried_again_later_not_at_once(scripted: ScriptFactory) -> None:
    """gripper.md 1 and 4: an unsent exchange is tried again when it may; the thread sleeps to
    absolute deadlines. A ``ModbusClose`` of the manager's own master that comes back
    ``unsent`` must not make ``cycle`` ask to run again at once (a busy loop on the link)."""
    rig = scripted([*connect_script(), REJECTED, REJECTED, REJECTED], default=UNSENT)
    rig.connect_ok()
    rig.run_until(lambda: rig.view().comms == "failed", within_s=3.0)
    now = rig.clock()
    due = rig.cycle()
    assert rig.calls[-1].command == CLOSE0
    assert rig.calls[-1].outcome == UNSENT
    assert due > now


def test_connect_while_connecting_or_homing_is_busy(model: ModelFactory) -> None:
    rig = model()
    assert rig.manager.connect() is None
    assert rig.manager.connect() == "busy"
    rig.cycle()
    assert rig.manager.connect() == "busy"
    rig.run_until(lambda: rig.view().comms == "ok", within_s=2.0)
    assert rig.manager.home() is None
    assert rig.manager.connect() == "busy"
    rig.cycle()
    assert rig.view().homing is True
    assert rig.manager.connect() == "busy"


def test_connect_with_the_gripper_answering_is_accepted_and_sends_nothing(
    model: ModelFactory,
) -> None:
    rig = connected(model)
    events = len(rig.ee_events())
    before = len(rig.calls)
    assert rig.manager.connect() is None
    assert rig.view().connecting is False
    rig.run_for(2.0)
    assert set(rig.commands(before)) == {POLL}
    assert len(rig.ee_events()) == events


def test_connect_with_the_link_down_ends_as_a_lost_link_and_sends_nothing(
    model: ModelFactory,
) -> None:
    rig = model()
    rig.facts.link_up = False
    assert rig.manager.connect() is None
    rig.run_for(1.0)
    assert rig.calls == []
    assert (rig.view().comms, rig.view().reason, rig.view().connecting) == (
        "not_connected",
        "link_lost",
        False,
    )


def test_connect_while_powered_off_sends_nothing(model: ModelFactory) -> None:
    rig = model()
    rig.facts.powered = False
    assert rig.manager.connect() is None
    rig.run_for(2.0)
    assert rig.calls == []
    assert (rig.view().comms, rig.view().reason) == ("not_connected", "powered_off")


# == criterion 2: the outcome classes; nothing again after a failure ===========================


def test_three_rejected_polls_in_a_row_fail_with_one_close_and_nothing_more(
    model: ModelFactory,
) -> None:
    """Criterion 2: after a failure nothing is tried again until Connect, apart from the one
    ``ModbusClose`` of the manager's own master, for 60 s of injected time.

    Proven by breaking the product: with ``self._index = None`` removed from ``_fail`` and the
    guard of ``_start_next`` changed from ``comms != "ok"`` to ``comms == "not_connected"``
    (the poll is started again after a failure) this fails: polls follow the close. With only
    ``FAILURES_TO_DOWN`` compared with ``>`` instead of ``>=`` it fails at the third poll.
    """
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, REJECTED, times=3)
    before = len(rig.calls)
    rig.run_until(lambda: rig.view().comms == "failed", within_s=5.0)
    assert rig.commands(before) == [POLL, POLL, POLL]
    assert rig.view().reason == "rejected"
    assert rig.ee_events()[-1] == ("comms_failed", "rejected")
    rig.run_for(1.0)
    assert rig.commands(before) == [POLL, POLL, POLL, CLOSE0]
    assert rig.calls[-1].origin == "server"
    assert rig.model.masters_held == 0
    no_command_for(rig)
    # Connect gripper works again: the index stays remembered as stale (ruling 120(b))
    before = len(rig.calls)
    rig.connect_ok()
    assert rig.commands(before)[:6] == [CLOSE0, *connect_commands()]


def test_rejections_count_in_a_row_and_unsent_counts_nothing(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, REJECTED, times=2)
    rig.model.when(POLL, ok("1,1,1000"), times=1)  # a success resets the count
    rig.model.when(POLL, REJECTED, times=2)
    rig.run_for(5.0)
    assert rig.view().comms == "ok"
    rig.model.clear_overrides()
    rig.model.when(POLL, REJECTED, times=1)
    rig.model.when(POLL, UNSENT, times=5)
    rig.model.when(POLL, REJECTED, times=2)
    rig.run_until(lambda: rig.view().comms == "failed", within_s=5.0)
    assert rig.view().reason == "rejected"
    kinds = [c.outcome.kind for c in rig.calls if c.command == POLL and c.outcome][-8:]
    assert kinds == ["rejected", *["unsent"] * 5, "rejected", "rejected"]


def test_a_timeout_fails_with_reason_timeout_and_no_close(model: ModelFactory) -> None:
    """gripper.md 4: no reply within the reply timeout on a connection that stayed open is the
    exchange's own failure (ruling 134(e): only `timeout`; `closed` is a lost link, below)."""
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, TIMEOUT)
    before = len(rig.calls)
    rig.run_until(lambda: rig.view().comms == "failed", within_s=2.0)
    assert rig.view().reason == "timeout"
    assert rig.ee_events()[-1] == ("comms_failed", "timeout")
    rig.run_for(1.0)
    rig.facts.link_back()  # the dashboard reconnected (a new connection)
    rig.run_for(QUIET_S)
    assert rig.commands(before) == [POLL]
    before = len(rig.calls)
    rig.connect_ok()
    assert rig.commands(before)[:6] == [CLOSE0, *connect_commands()]


# == ruling 134(e): an exchange whose connection closed under it is a lost link ===================


def _assert_lost(rig: Rig) -> None:
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("not_connected", "link_lost", False)
    events = rig.ee_events()
    assert ("disconnected", "link_lost") in events, events
    assert not any(what == "comms_failed" for what, _ in events), events


def test_a_closed_poll_is_a_lost_link_never_a_failure(model: ModelFactory) -> None:
    """Ruling 134(e): `closed` is `not_connected`/`link_lost` with the `disconnected` event,
    never `failed`/`timeout`; nothing is sent after the reconnect; the next Connect closes the
    index made on the lost connection first.

    Proven by breaking the product: `closed` mapped to `timeout` in `_classify` made it fail."""
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, CLOSED)
    before = len(rig.calls)
    rig.run_until(lambda: rig.view().comms != "ok", within_s=2.0)
    _assert_lost(rig)
    rig.facts.link_back()
    rig.run_for(QUIET_S)
    assert rig.commands(before) == [POLL]
    before = len(rig.calls)
    rig.connect_ok()
    assert rig.commands(before)[:6] == [CLOSE0, *connect_commands()]


def test_rejections_before_a_closed_exchange_do_not_make_it_a_failure(
    model: ModelFactory,
) -> None:
    """Ruling 134(e): `closed` is not counted towards `FAILURES_TO_DOWN`: two rejected polls,
    then one whose connection closed: a lost link, not `failed`/`rejected`."""
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, REJECTED, times=2)
    rig.model.when(POLL, CLOSED)
    rig.run_until(lambda: rig.view().comms != "ok", within_s=5.0)
    _assert_lost(rig)


@pytest.mark.parametrize("step", [0, 1, 2, 4])
def test_a_closed_exchange_during_connect_is_a_lost_link(
    scripted: ScriptFactory, step: int
) -> None:
    """Ruling 134(e) and gripper.md 3 (the dashboard link lost during a Connect): at any step
    of the open procedure, `not_connected`/`link_lost`, never `failed`; an index already
    returned is closed first by the next Connect."""
    rig = scripted([*connect_script()[:step], CLOSED])
    assert rig.manager.connect() is None
    for _ in range(step + 1):
        rig.cycle()
    assert rig.commands() == connect_commands()[: step + 1]
    _assert_lost(rig)
    rig.facts.link_back()
    no_command_for(rig, 5.0)
    if step >= 1:  # the index returned is stale: closed first
        rig.link.add(OK)
    rig.link.add(*connect_script())
    rig.connect_ok()
    first = rig.commands()[step + 1]
    assert first == (CLOSE0 if step >= 1 else CREATE), rig.commands()


def test_a_closed_read_during_a_home_is_a_lost_link_and_ends_the_home(
    model: ModelFactory,
) -> None:
    rig = connected(model)
    assert rig.manager.home() is None
    rig.cycle()  # the write of register 256
    rig.model.when(lambda c: c.startswith("GetHoldRegs"), CLOSED)
    rig.run_until(lambda: rig.view().comms != "ok", within_s=2.0)
    _assert_lost(rig)
    assert rig.ee_events()[-1] == ("home_failed", "comms")
    assert rig.view().homing is False


@pytest.mark.parametrize("closed", ["the write", "its read-back"])
def test_a_closed_exchange_during_a_move_is_a_lost_link(model: ModelFactory, closed: str) -> None:
    rig = homed(model)
    if closed == "the write":
        rig.model.when("SetHoldRegs(0,259,", CLOSED)
    else:
        rig.model.when("GetHoldRegs(0,259,", CLOSED)
    assert rig.manager.move(450, None) is None
    rig.run_until(lambda: rig.view().comms != "ok", within_s=2.0)
    _assert_lost(rig)
    assert not [e for e in rig.notices() if e.data.get("code") == "end_effector_write_rejected"]


# == ruling 130(e)/134(f): a rejected write is said ================================================


def test_a_rejected_move_and_a_rejected_force_publish_the_write_rejected_notice(
    model: ModelFactory,
) -> None:
    """Ruling 130(e) (R4A-N4): the `warning` notice `end_effector_write_rejected` with the
    words of `docs/troubleshooting.md`; the gripper stays `ok` (two rejections, a poll between);
    the next move is written and verified."""
    rig = homed(model)
    rig.model.when("SetHoldRegs(0,259,", REJECTED)
    assert rig.manager.move(450, None) is None
    rig.run_for(1.0)
    rig.model.when("SetHoldRegs(0,257,", REJECTED)
    assert rig.manager.set_force(40) is None
    rig.run_for(1.0)
    notices = [e for e in rig.notices() if e.data.get("code") == "end_effector_write_rejected"]
    assert [(e.level, e.message) for e in notices] == [
        (
            "warning",
            "The gripper refused the move to 450 per mille. " + _LOOK_FIRST,
        ),
        (
            "warning",
            "The gripper refused the force setting of 40 percent. " + _LOOK_FIRST,
        ),
    ]
    assert rig.view().comms == "ok"
    before = len(rig.calls)
    assert rig.manager.move(300, None) is None
    rig.run_for(1.0)
    assert rig.writes(before) == ["SetHoldRegs(0,259,1,{300},U16)"]
    assert rig.view().target_permille == 300


def test_unsent_polls_change_nothing(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    rig.run_for(1.0)
    t_poll = rig.view().t_poll_ns
    rig.model.when(POLL, UNSENT, times=50)
    rig.run_for(0.9)
    assert rig.view().t_poll_ns == t_poll
    assert rig.view().comms == "ok"
    rig.model.clear_overrides()
    rig.run_for(0.1)
    assert t_poll is not None
    assert rig.view().t_poll_ns is not None
    assert rig.view().t_poll_ns > t_poll


def test_power_off_while_connected_closes_the_master_once(model: ModelFactory) -> None:
    """Criterion 2 and gripper.md 3: ``powered`` false (the core reports it from FRESH feedback
    only, ruling 120(b)) releases the server's own master; nothing more when it is true again.

    Proven by breaking the product: with ``elif not facts.powered: self._lose("powered_off")``
    removed from ``_watch`` this fails (polls go on and no close is sent).
    """
    rig = connected(model, gripper_initialised=True)
    rig.facts.powered = False
    before = len(rig.calls)
    rig.run_for(2.0)
    assert rig.commands(before) == [CLOSE0]
    assert rig.calls[-1].origin == "server"
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("not_connected", "powered_off", False)
    assert rig.ee_events()[-1] == ("disconnected", "powered_off")
    assert rig.model.masters_held == 0
    rig.facts.powered = True
    no_command_for(rig)
    assert rig.view().reason == "powered_off"


def test_powered_staying_true_keeps_the_master(model: ModelFactory) -> None:
    """Ruling 120(b): stale feedback keeps the master; the core then reports ``powered`` true,
    and the manager goes on polling with the same index."""
    rig = connected(model, gripper_initialised=True)
    before = len(rig.calls)
    rig.run_for(10.0)
    assert set(rig.commands(before)) == {POLL}
    assert rig.view().comms == "ok"


# == criterion 3: when an exchange may start; the Stop latch ====================================


def test_no_exchange_while_may_exchange_is_false_and_polls_resume(model: ModelFactory) -> None:
    """Proven by breaking the product: with ``facts.may_exchange`` taken out of the condition
    ``if not (facts.link_up and facts.may_exchange)`` of ``_work`` this fails (the rig's guard
    sees a poll during the stream)."""
    rig = connected(model, gripper_initialised=True)
    rig.facts.may_exchange = False  # a stream or a Stop sequence
    no_command_for(rig, 10.0)
    rig.facts.may_exchange = True
    before = len(rig.calls)
    rig.cycle()
    assert rig.commands(before) == [POLL]
    rig.run_for(2.0)
    assert len(polls(rig.calls[before:])) >= 4


def test_polls_go_on_while_latched_at_rest_and_write_nothing(model: ModelFactory) -> None:
    rig = homed(model)
    rig.facts.stop_latched = True
    before = len(rig.calls)
    rig.run_for(5.0)
    assert set(rig.commands(before)) == {POLL}
    assert len(rig.commands(before)) >= 9


def test_a_waiting_move_is_discarded_at_the_latch_and_not_written_after_clear_stop(
    model: ModelFactory,
) -> None:
    """Criterion 3 (gripper.md 9). The line of ``_discard_writes`` (called by ``_latched``) that
    empties the slot is proven by
    ``test_a_latch_seen_in_one_cycle_only_still_discards_the_waiting_request``."""
    rig = homed(model)
    assert rig.manager.move(300, None) is None
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False
    no_command_for(rig, 2.0)
    rig.facts.stop_latched = False  # Clear Stop, at rest
    rig.facts.may_exchange = True
    before = len(rig.calls)
    rig.run_for(5.0)
    assert rig.writes(before) == []
    assert "moved" not in rig.whats()


@pytest.mark.parametrize("request_", ["move", "force"])
def test_a_latch_seen_in_one_cycle_only_still_discards_the_waiting_request(
    model: ModelFactory, request_: str
) -> None:
    """The waiting move and the waiting force change are discarded AT the latch (gripper.md 9,
    ruling 120(b)), however soon Clear Stop follows.

    Proven by breaking the product: with ``self._move_slot = None`` (the ``move`` case) or
    ``self._force_request = None`` (the ``force`` case) removed from ``_discard_writes`` (which
    ``_latched`` calls) this fails:
    the request is written after Clear Stop. (The longer latches of the tests around this one
    do not show it: a later latched cycle cancels the procedure started from the kept request.)
    """
    rig = homed(model)
    if request_ == "move":
        assert rig.manager.move(300, None) is None
    else:
        assert rig.manager.set_force(80) is None
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False
    before = len(rig.calls)
    rig.cycle()
    rig.facts.stop_latched = False
    rig.facts.may_exchange = True
    rig.run_for(5.0)
    assert rig.writes(before) == []


def test_a_waiting_move_is_discarded_also_when_the_latch_is_at_rest(model: ModelFactory) -> None:
    """No write while the latch is set, even when reads may start (latched at rest).

    Proven by breaking the product: with ``self._move_slot = None`` removed from
    ``_discard_writes`` (which ``_latched`` calls) AND ``if step.write and facts.stop_latched:`` of
    ``_work`` changed to ``if False:``, the rig's guard reports
    ``write while the Stop latch is set: SetHoldRegs(0,259,1,{300},U16)``.
    (Either change alone is covered by the other rule.)
    """
    rig = homed(model)
    assert rig.manager.move(300, None) is None
    rig.facts.stop_latched = True
    before = len(rig.calls)
    rig.run_for(2.0)  # at rest: polls only
    rig.facts.stop_latched = False
    rig.run_for(5.0)
    assert rig.writes(before) == []


def test_a_move_waiting_for_its_spacing_is_discarded_at_the_latch(model: ModelFactory) -> None:
    rig = homed(model)
    assert rig.manager.move(300, None) is None
    rig.run_until(lambda: "moved" in rig.whats(), within_s=1.0)
    assert rig.manager.move(600, None) is None  # within 0.25 s: it waits in the slot
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False
    rig.run_for(1.0)
    rig.facts.stop_latched = False
    rig.facts.may_exchange = True
    rig.run_for(5.0)
    assert [w for w in rig.writes() if ",259," in w] == ["SetHoldRegs(0,259,1,{300},U16)"]


def test_a_waiting_force_change_is_discarded_at_the_latch(model: ModelFactory) -> None:
    """Ruling 120(b): a pending force change is discarded at the latch like the waiting move."""
    rig = homed(model)
    assert rig.manager.set_force(80) is None
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False
    rig.run_for(1.0)
    rig.facts.stop_latched = False
    rig.facts.may_exchange = True
    before = len(rig.calls)
    rig.run_for(5.0)
    assert rig.writes(before) == []


def test_no_position_write_after_a_latch_between_the_force_and_the_position(
    model: ModelFactory,
) -> None:
    """Proven by breaking the product: with the line ``if step.write and facts.stop_latched:``
    of ``_work`` changed to ``if False:`` and ``_discard_writes`` (called by ``_latched``) not
    cancelling a move (``if self._active not in ("move", "force"):`` changed to ``if True:``)
    the rig's guard reports a write while the latch is set."""
    rig = homed(model)
    assert rig.manager.move(300, 80) is None
    before = len(rig.calls)
    rig.cycle()
    assert rig.commands(before) == ["SetHoldRegs(0,257,1,{80},U16)"]
    rig.facts.stop_latched = True
    rig.run_for(3.0)  # at rest: reads are allowed, writes are not
    rig.facts.stop_latched = False
    rig.run_for(5.0)
    assert [w for w in rig.writes(before) if ",259," in w] == []


def test_a_write_sent_before_the_latch_is_still_followed_by_its_read_back(
    model: ModelFactory,
) -> None:
    """gripper.md 6: a write "followed by its read-back as the next exchange"; section 9 only
    discards the WAITING move and forbids starting a write. A read-back is not a write, and the
    latch at rest allows reads, so the read-back of a write already sent should still be made.
    """
    rig = homed(model)
    assert rig.manager.move(300, 80) is None
    before = len(rig.calls)
    rig.cycle()
    assert rig.commands(before) == ["SetHoldRegs(0,257,1,{80},U16)"]
    rig.facts.stop_latched = True  # latched, the arm already at rest: reads may start
    rig.cycle()
    assert rig.commands(before) == ["SetHoldRegs(0,257,1,{80},U16)", "GetHoldRegs(0,257,1,U16)"]


def test_a_home_requested_before_the_latch_ends_not_started_with_nothing_written(
    model: ModelFactory,
) -> None:
    """Ruling 120(b)."""
    rig = connected(model)
    assert rig.manager.home() is None
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False
    rig.run_for(1.0)
    rig.facts.stop_latched = False
    rig.facts.may_exchange = True
    rig.run_for(20.0)
    assert rig.writes() == []
    assert ("home_failed", "not_started") in rig.ee_events()
    assert (rig.view().homing, rig.view().homed) == (False, False)


def test_a_home_whose_write_went_out_is_followed_by_reads_after_the_latch(
    model: ModelFactory,
) -> None:
    """gripper.md 7 and 9: the home is followed to its end by reads once the sequence is at
    rest, and its time limit of step 4 does not run while exchanges may not start."""
    rig = connected(model)
    assert rig.manager.home() is None
    rig.cycle()  # the write of register 256
    rig.cycle()  # register 256 read at once: 1
    assert rig.calls[-1].command == "GetHoldRegs(0,256,1,U16)"
    assert rig.calls[-1].outcome == ok("1")
    rig.facts.stop_latched = True
    rig.facts.may_exchange = False  # the Stop sequence: longer than HOME_TIMEOUT_S
    no_command_for(rig, HOME_TIMEOUT_S + 5.0)
    rig.facts.may_exchange = True  # at rest, still latched
    rig.run_until(lambda: not rig.view().homing, within_s=2.0)
    assert rig.view().homed is True
    assert rig.writes() == ["SetHoldRegs(0,256,1,{1},U16)"]


# == criterion 4: polling ======================================================================


def test_the_poll_period_is_counted_from_the_end_of_a_poll(model: ModelFactory) -> None:
    rig = model(exchange_s=0.2, gripper_initialised=True)
    rig.connect_ok(within_s=5.0)
    rig.run_for(5.0)
    seen = polls(rig.calls[len(connect_commands()) :])
    assert len(seen) >= 5
    last_connect_read = rig.calls[len(connect_commands()) - 1]
    assert seconds(seen[0].start_ns, last_connect_read.end_ns) == pytest.approx(
        POLL_IDLE_S, abs=EE_WAKE_SLICE_S
    )
    for previous, poll in itertools.pairwise(seen):
        assert seconds(poll.start_ns, previous.end_ns) >= POLL_IDLE_S
        assert seconds(poll.start_ns, previous.end_ns) <= POLL_IDLE_S + EE_WAKE_SLICE_S
        assert seconds(poll.start_ns, previous.start_ns) >= POLL_IDLE_S + 0.2


def test_polls_are_active_while_moving_and_for_5_s_after_a_write(model: ModelFactory) -> None:
    rig = homed(model)
    rig.run_for(6.0)  # 5 s after the home's write have passed
    idle = polls(rig.calls[-4:])
    assert seconds(idle[-1].start_ns, idle[-2].end_ns) == pytest.approx(POLL_IDLE_S, abs=0.021)
    assert rig.manager.move(0, None) is None
    rig.run_until(lambda: "moved" in rig.whats(), within_s=1.0)
    write_ns = next(c.start_ns for c in reversed(rig.calls) if c.write)
    rig.run_for(8.0)
    after = [c for c in polls(rig.calls) if c.start_ns > write_ns]
    active = idle_seen = 0
    for previous, poll in itertools.pairwise(after):
        gap = seconds(poll.start_ns, previous.end_ns)
        if seconds(previous.end_ns, write_ns) < 4.9:
            assert gap == pytest.approx(POLL_ACTIVE_S, abs=0.001)
            active += 1
        elif seconds(previous.end_ns, write_ns) > 5.0 and previous.outcome == ok("1,1,0"):
            assert gap == pytest.approx(POLL_IDLE_S, abs=0.001)
            idle_seen += 1
    assert active >= 40, active
    assert idle_seen >= 3, idle_seen


@pytest.mark.parametrize("open_at_1000", [True, False])
def test_the_status_is_decoded_into_the_view(model: ModelFactory, open_at_1000: bool) -> None:
    rig = model(
        config=ee_config(open_at_1000=open_at_1000),
        gripper_initialised=True,
        gripper_open_at_1000=open_at_1000,
    )
    rig.connect_ok()
    rig.home_ok()
    assert rig.manager.move(250, None) is None
    rig.run_for(2.0)
    view = rig.view()
    assert (view.grasp, view.opening_permille, view.target_permille) == ("at_target", 250, 250)
    physical = rig.model.gripper.view()
    assert physical.opening_permille == 250
    assert physical.reference == (250 if open_at_1000 else 750)


def test_grasp_events_once_each(model: ModelFactory) -> None:
    rig = homed(model)
    rig.model.gripper.set_object(400)
    assert rig.manager.move(380, None) is None  # closes onto the object
    rig.run_for(3.0)
    assert rig.view().grasp == "holding"
    assert rig.whats().count("object_caught") == 1
    assert rig.whats().count("moved") == 1
    rig.model.gripper.set_object(None)  # the object is pulled out: 20 per mille to go
    rig.run_for(3.0)
    assert rig.view().grasp == "dropped"
    assert rig.whats().count("object_dropped") == 1
    assert rig.whats().count("object_caught") == 1
    dropped = [e for e in rig.all_events() if e.data.get("what") == "object_dropped"]
    assert dropped[0].level == "warning"


def test_grasp_events_from_scripted_states(scripted: ScriptFactory) -> None:
    states = ["1,1,1000", "1,0,700", "1,2,400", "1,2,400", "1,3,0", "1,3,0", "1,2,300"]
    rig = scripted([*connect_script(), *[ok(s) for s in states]], default=ok("1,2,300"))
    rig.connect_ok()
    rig.run_for(POLL_IDLE_S * 8)
    assert rig.whats().count("object_caught") == 2  # moving->holding, dropped->holding
    assert rig.whats().count("object_dropped") == 1


def test_no_object_caught_on_the_first_read_after_connect(scripted: ScriptFactory) -> None:
    """Ruling 120(b)."""
    rig = scripted(connect_script(status="1,2,400"), default=ok("1,2,400"))
    rig.connect_ok()
    rig.run_for(3.0)
    assert rig.view().grasp == "holding"
    assert "object_caught" not in rig.whats()


def test_t_poll_moves_only_on_success(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    rig.run_for(1.0)
    t_poll = rig.view().t_poll_ns
    assert t_poll is not None
    rig.model.when(POLL, REJECTED)
    rig.run_until(lambda: rig.calls[-1].outcome == REJECTED, within_s=1.0)
    assert rig.view().t_poll_ns == t_poll
    rig.run_until(lambda: rig.calls[-1].outcome == ok("1,1,1000"), within_s=1.0)
    assert rig.view().t_poll_ns == rig.calls[-1].end_ns


# == criterion 5: home =========================================================================


def test_home_writes_256_reads_it_at_once_then_reads_every_active_period(
    model: ModelFactory,
) -> None:
    rig = connected(model)
    assert rig.manager.home() is None
    assert (rig.view().homing, rig.view().homed) == (True, False)
    before = len(rig.calls)
    rig.run_until(lambda: not rig.view().homing, within_s=5.0)
    calls = rig.calls[before:]
    commands = [c.command for c in calls]
    assert commands[:2] == ["SetHoldRegs(0,256,1,{1},U16)", "GetHoldRegs(0,256,1,U16)"]
    assert calls[1].start_ns == calls[0].end_ns  # at once
    pairs = commands[2:]
    assert len(pairs) % 2 == 0
    assert len(pairs) >= 4
    assert pairs == ["GetHoldRegs(0,256,1,U16)", POLL] * (len(pairs) // 2)
    for index in range(2, len(calls), 2):
        assert seconds(calls[index].start_ns, calls[index - 1].end_ns) == pytest.approx(
            POLL_ACTIVE_S, abs=0.001
        )
    reads_256 = [c.outcome for c in calls if c.command == "GetHoldRegs(0,256,1,U16)"]
    assert ok("1") in reads_256  # register 256 reads 1 while homing
    assert reads_256[-1] == ok("0")
    assert rig.view().homed is True
    assert rig.whats()[-2:] == ["homing", "homed"]


@pytest.mark.parametrize(
    ("setup", "reason", "low_s", "high_s"),
    [
        ({"gripper_write_ignored": True}, "not_started", HOME_START_TIMEOUT_S, 1.65),
        ({"gripper_home_never_finishes": True}, "timeout", HOME_TIMEOUT_S, HOME_TIMEOUT_S + 0.15),
        ({"gripper_home_stops_at": 500}, "no_end", 1.4, 1.75),
    ],
)
def test_home_failures_with_their_timing(
    model: ModelFactory, setup: dict[str, Any], reason: str, low_s: float, high_s: float
) -> None:
    rig = connected(model)
    for name, value in setup.items():
        setattr(rig.model.faults, name, value)
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=HOME_TIMEOUT_S + 2.0)
    write = next(c for c in rig.calls if c.write)
    failed = [e for e in rig.all_events() if e.data.get("what") == "home_failed"]
    assert [e.data["reason"] for e in failed] == [reason]
    took = seconds(rig.clock(), write.start_ns)
    assert low_s < took <= high_s, took
    assert (rig.view().homing, rig.view().homed, rig.view().comms) == (False, False, "ok")
    assert not rig.confirmation.exists()
    assert rig.writes() == ["SetHoldRegs(0,256,1,{1},U16)"]
    if reason == "no_end":
        assert "500 per mille" in failed[0].message
    if reason == "timeout":
        assert "15 seconds" in failed[0].message


@pytest.mark.parametrize(
    ("open_at_1000", "stops_at", "passes"),
    [(True, 950, True), (True, 949, False), (False, 950, True), (False, 949, False)],
)
def test_the_direction_finding_at_the_edge_of_the_end_band(
    model: ModelFactory, open_at_1000: bool, stops_at: int, passes: bool
) -> None:
    """gripper.md 7: an end is within ``END_BAND_PERMILLE`` (50) of 0 or 1000 (register 950
    and above, or 50 and below)."""
    rig = model(config=ee_config(open_at_1000=open_at_1000), gripper_open_at_1000=open_at_1000)
    rig.connect_ok()
    rig.model.faults.gripper_home_stops_at = stops_at  # the physical opening where it stops
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=5.0)
    assert rig.view().homed is passes
    assert rig.whats()[-1] == ("homed" if passes else "home_failed")
    assert rig.confirmation.exists() is passes


def test_the_home_timeout_is_not_reported_early_by_one_cycle(model: ModelFactory) -> None:
    rig = connected(model)
    rig.model.faults.gripper_home_never_finishes = True
    assert rig.manager.home() is None
    rig.cycle()
    write = rig.calls[-1]
    rig.run_for(HOME_TIMEOUT_S - 0.11 - seconds(rig.clock(), write.start_ns))
    assert rig.view().homing is True


def test_a_gripper_set_to_home_by_closing_is_refused_with_nothing_written(
    model: ModelFactory,
) -> None:
    rig = connected(model, gripper_init_direction=1)
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=1.0)
    rig.run_for(2.0)
    assert rig.writes() == []
    assert rig.ee_events()[-1] == ("home_failed", "direction_not_open")
    failed = [e for e in rig.all_events() if e.data.get("what") == "home_failed"]
    assert "reads 1" in failed[0].message
    assert rig.view().homed is False


def test_direction_mismatch_removes_the_stored_confirmation(model: ModelFactory) -> None:
    rig = connected(model, gripper_open_at_1000=False)  # the register runs the other way
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_text(json.dumps(stored_document()), encoding="utf-8")
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=5.0)
    assert rig.ee_events()[-1] == ("home_failed", "direction_mismatch")
    failed = [e for e in rig.all_events() if e.data.get("what") == "home_failed"]
    assert "reads 0" in failed[0].message
    assert not rig.confirmation.exists()
    assert rig.view().homed is False


def test_a_rejected_homing_write_fails_rejected(model: ModelFactory) -> None:
    rig = connected(model)
    rig.model.when("SetHoldRegs(0,256,", REJECTED)
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=1.0)
    assert rig.ee_events()[-1] == ("home_failed", "rejected")
    assert (rig.view().comms, rig.view().homed) == ("ok", False)


@pytest.mark.parametrize(("answer", "comms_reason"), [(REJECTED, "rejected"), (TIMEOUT, "timeout")])
def test_comms_failing_during_a_home_ends_it_with_comms(
    model: ModelFactory, answer: ExchangeOutcome, comms_reason: str
) -> None:
    rig = connected(model)
    assert rig.manager.home() is None
    rig.cycle()  # the write
    rig.model.when(lambda c: c.startswith("GetHoldRegs"), answer, times=-1)
    rig.run_until(lambda: rig.view().comms == "failed", within_s=2.0)
    assert ("comms_failed", comms_reason) in rig.ee_events()
    assert rig.ee_events()[-1] == ("home_failed", "comms")
    assert (rig.view().homing, rig.view().homed) == (False, False)
    assert not rig.confirmation.exists()


def test_every_reason_is_one_of_the_named() -> None:
    assert set(HOME_FAILURE_REASONS) == {
        "direction_not_open",
        "rejected",
        "not_started",
        "timeout",
        "no_end",
        "direction_mismatch",
        "comms",
    }
    assert set(COMMS_REASONS) == {
        "no_master",
        "no_answer",
        "rejected",
        "timeout",
        "write_not_verified",
        "connect_timeout",
        "link_lost",
        "powered_off",
    }


def test_busy_while_homing(model: ModelFactory) -> None:
    rig = connected(model)
    assert rig.manager.home() is None
    for _ in range(3):
        assert rig.manager.home() == "busy"
        assert rig.manager.move(500, None) == "busy"
        assert rig.manager.set_force(50) == "busy"
        assert rig.manager.connect() == "busy"
        rig.cycle()


def test_homed_is_false_after_a_failed_home_even_when_it_was_homed(model: ModelFactory) -> None:
    rig = homed(model)
    rig.model.faults.gripper_write_ignored = True
    assert rig.manager.home() is None
    assert rig.view().homed is False
    rig.run_until(lambda: not rig.view().homing, within_s=3.0)
    rig.run_for(2.0)
    assert rig.view().homed is False
    assert rig.manager.move(500, None) == "not_homed"


def test_home_and_move_before_connect_are_refused(model: ModelFactory) -> None:
    rig = model()
    assert rig.manager.home() == "end_effector_down"
    assert rig.manager.move(0, None) == "end_effector_down"
    assert rig.manager.set_force(50) == "end_effector_down"


# -- the stored confirmation (gripper.md 5; criteria 5 and 6) ----------------------------------


def stored_document(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "format_version": 1,
        "robot_id": "cr3",
        "host": "127.0.0.1",
        "driver": "dh_ag145",
        "slave_id": 1,
        "open_at_1000": True,
        "register_after_home": 1000,
        "confirmed_utc": "2026-11-24T17:05:00Z",
        "server_version": "0.1.0",
    }
    document.update(changes)
    return document


def test_a_passed_home_stores_the_confirmation_with_every_field(model: ModelFactory) -> None:
    rig = homed(model)
    assert rig.confirmation == confirmation_path(rig.data_dir, "cr3", simulated=True)
    assert rig.confirmation.parent.name == "sim"
    document = json.loads(rig.confirmation.read_text(encoding="utf-8"))
    stamp = document.pop("confirmed_utc")
    assert document == {
        "format_version": 1,
        "robot_id": "cr3",
        "host": "127.0.0.1",
        "driver": "dh_ag145",
        "slave_id": 1,
        "open_at_1000": True,
        "register_after_home": 1000,
        "server_version": __version__,
    }
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp)
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - when).total_seconds()) < 120
    # written atomically: no temporary file is left beside it
    assert [p.name for p in rig.confirmation.parent.iterdir()] == ["cr3.json"]


def test_a_real_robots_confirmation_is_outside_sim(model: ModelFactory) -> None:
    rig = model(rig={"simulated": False, "host": "192.168.5.11"})
    rig.connect_ok()
    rig.home_ok()
    path = rig.data_dir / "state" / "end-effector" / "cr3.json"
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["host"] == "192.168.5.11"
    assert not (rig.data_dir / "state" / "end-effector" / "sim").exists()


def test_open_at_0_homes_and_stores_register_after_home_0(model: ModelFactory) -> None:
    rig = model(config=ee_config(open_at_1000=False), gripper_open_at_1000=False)
    rig.connect_ok()
    rig.home_ok()
    document = json.loads(rig.confirmation.read_text(encoding="utf-8"))
    assert (document["open_at_1000"], document["register_after_home"]) == (False, 0)
    assert rig.view().opening_permille == 1000


def test_a_new_manager_is_homed_without_a_write_when_the_gripper_is_still_initialised(
    model: ModelFactory,
) -> None:
    """Criterion 6: a server restart does not force a new Home.

    Proven by breaking the product: with ``self._confirmed = self._load_confirmation()`` of the
    open procedure replaced by ``self._confirmed = False`` this fails (homed false).
    """
    rig = homed(model)
    rig.restart()
    before = len(rig.calls)
    rig.connect_ok()
    rig.run_for(2.0)
    assert rig.view().homed is True
    assert rig.writes(before) == []
    assert rig.manager.move(500, None) is None


def test_not_homed_when_the_gripper_reads_not_initialised(model: ModelFactory) -> None:
    rig = homed(model)
    rig.restart()
    rig.model.gripper.reset()  # the gripper lost power
    rig.connect_ok()
    assert rig.view().homed is False
    assert rig.confirmation.exists()  # kept: only the gripper's state disagrees


def test_homed_turns_false_when_the_gripper_loses_its_initialisation(model: ModelFactory) -> None:
    rig = homed(model)
    rig.model.gripper.reset()
    rig.run_for(1.0)
    assert rig.view().homed is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("robot_id", "other"),
        ("host", "192.168.5.12"),
        ("driver", "dh_other"),
        ("slave_id", 2),
        ("open_at_1000", False),
        ("slave_id", "1"),  # a value of another type is not equal
        ("open_at_1000", 1),
    ],
)
def test_not_homed_when_a_bound_field_of_the_file_differs(
    model: ModelFactory, field: str, value: Any
) -> None:
    """Criterion 6: the five bound fields.

    Proven by breaking the product: with ``"host": self._host`` removed from ``_binding`` the
    ``host`` case fails (homed true).
    """
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_text(json.dumps(stored_document(**{field: value})), encoding="utf-8")
    rig.connect_ok()
    assert rig.view().homed is False


def test_a_matching_file_written_by_hand_counts(model: ModelFactory) -> None:
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_text(json.dumps(stored_document()), encoding="utf-8")
    rig.connect_ok()
    assert rig.view().homed is True


@pytest.mark.parametrize(
    "change",
    [{"host": "192.168.5.12"}, {"config": ee_config(open_at_1000=False)}, {"robot_id": "arm2"}],
)
def test_not_homed_when_the_configuration_no_longer_matches(
    model: ModelFactory, change: dict[str, Any]
) -> None:
    rig = homed(model)
    rig.restart(**change)
    rig.connect_ok()
    assert rig.view().homed is False


@pytest.mark.parametrize("first_simulated", [True, False])
def test_a_simulated_robots_file_never_counts_for_a_real_one_nor_the_other_way(
    model: ModelFactory, first_simulated: bool
) -> None:
    rig = model(rig={"simulated": first_simulated})
    rig.connect_ok()
    rig.home_ok()
    rig.restart(simulated=not first_simulated)
    rig.connect_ok()
    assert rig.view().homed is False
    rig.restart(simulated=first_simulated)
    rig.connect_ok()
    assert rig.view().homed is True


SET_ASIDE_CASES = [
    pytest.param(json.dumps(stored_document(format_version=2)).encode(), "newer", id="newer"),
    pytest.param(b"{not json", "corrupt", id="unreadable"),
    pytest.param(b"[]", "corrupt", id="not-a-document"),
    pytest.param(b"\xff\xfe\x00", "corrupt", id="not-utf8"),
]


@pytest.mark.parametrize(("content", "kind"), SET_ASIDE_CASES)
def test_a_newer_or_unreadable_file_is_no_confirmation_and_reading_never_renames_it(
    model: ModelFactory, content: bytes, kind: str
) -> None:
    """Ruling 120(a)."""
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_bytes(content)
    rig.connect_ok()
    rig.run_for(2.0)
    assert rig.view().homed is False
    rig.restart()
    rig.connect_ok()
    assert rig.view().homed is False
    assert [p.name for p in rig.confirmation.parent.iterdir()] == ["cr3.json"]
    assert not list(rig.confirmation.parent.glob(f"*.{kind}-*"))  # not renamed by reading
    assert rig.confirmation.read_bytes() == content
    assert rig.notices() == []


@pytest.mark.parametrize(("content", "kind"), SET_ASIDE_CASES)
def test_a_passed_home_sets_a_newer_or_unreadable_file_aside_with_a_notice(
    model: ModelFactory, content: bytes, kind: str
) -> None:
    """Ruling 120(a): renamed ``.newer-<UTC>`` or ``.corrupt-<UTC>``, a ``warning`` notice
    ``end_effector_confirmation_set_aside`` names both files, and the new one is written."""
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_bytes(content)
    rig.connect_ok()
    rig.home_ok()
    names = sorted(p.name for p in rig.confirmation.parent.iterdir())
    assert len(names) == 2
    assert names[0] == "cr3.json"
    assert re.fullmatch(rf"cr3\.json\.{kind}-\d{{8}}T\d{{6}}Z", names[1]), names
    assert (rig.confirmation.parent / names[1]).read_bytes() == content
    assert json.loads(rig.confirmation.read_text(encoding="utf-8"))["format_version"] == 1
    notices = rig.notices()
    assert len(notices) == 1
    assert notices[0].level == "warning"
    assert notices[0].data["code"] == "end_effector_confirmation_set_aside"
    assert "cr3.json" in notices[0].message
    assert names[1] in notices[0].message
    rig.restart()
    rig.connect_ok()
    assert rig.view().homed is True


def test_a_readable_older_file_is_replaced_in_place_without_a_notice(model: ModelFactory) -> None:
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    rig.confirmation.write_text(json.dumps(stored_document(host="elsewhere")), encoding="utf-8")
    rig.connect_ok()
    rig.home_ok()
    assert [p.name for p in rig.confirmation.parent.iterdir()] == ["cr3.json"]
    assert json.loads(rig.confirmation.read_text(encoding="utf-8"))["host"] == "127.0.0.1"
    assert rig.notices() == []


def test_if_setting_aside_fails_nothing_is_written(
    model: ModelFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling 120(a): the old file is set aside BEFORE a new one is written; if the rename
    fails, nothing is written and no notice is published."""
    rig = model(gripper_initialised=True)
    rig.confirmation.parent.mkdir(parents=True)
    content = json.dumps(stored_document(format_version=2)).encode()
    rig.confirmation.write_bytes(content)
    target = rig.confirmation
    original = Path.replace

    def refuse(self: Path, other: Any) -> Path:
        if self == target:
            raise PermissionError("held by another program")
        return original(self, other)

    monkeypatch.setattr(Path, "replace", refuse)
    rig.connect_ok()
    assert rig.manager.home() is None
    rig.run_until(lambda: not rig.view().homing, within_s=5.0)
    assert [p.name for p in target.parent.iterdir()] == ["cr3.json"]
    assert target.read_bytes() == content
    # ruling 123(e): the gripper is homed for this run, and the operator is told that the
    # confirmation was not stored (no notice claims that a file was set aside)
    assert rig.view().homed is True
    notices = rig.notices()
    assert [n.data.get("code") for n in notices] == ["end_effector_confirmation_not_stored"]
    assert notices[0].level == "warning"


# == criterion 7: moves =========================================================================


def test_a_move_writes_the_force_then_the_position_each_read_back(model: ModelFactory) -> None:
    rig = homed(model)
    before = len(rig.calls)
    assert rig.manager.move(300, 80) is None
    rig.run_until(lambda: "moved" in rig.whats(), within_s=1.0)
    assert rig.commands(before) == [
        "SetHoldRegs(0,257,1,{80},U16)",
        "GetHoldRegs(0,257,1,U16)",
        "SetHoldRegs(0,259,1,{300},U16)",
        "GetHoldRegs(0,259,1,U16)",
    ]
    assert [c.origin for c in rig.calls[before:]] == ["operator"] * 4
    assert [c.write for c in rig.calls[before:]] == [True, False, True, False]
    assert (rig.view().force_percent, rig.view().target_permille) == (80, 300)
    assert rig.whats().count("moved") == 1


@pytest.mark.parametrize("force", [None, 50])
def test_a_force_absent_or_equal_to_the_last_read_is_not_written(
    model: ModelFactory, force: int | None
) -> None:
    rig = homed(model)
    before = len(rig.calls)
    assert rig.manager.move(300, force) is None
    rig.run_until(lambda: "moved" in rig.whats(), within_s=1.0)
    assert rig.commands(before) == ["SetHoldRegs(0,259,1,{300},U16)", "GetHoldRegs(0,259,1,U16)"]


def test_set_force_is_a_verified_write_of_257(model: ModelFactory) -> None:
    rig = homed(model)
    before = len(rig.calls)
    assert rig.manager.set_force(20) is None
    rig.run_for(0.05)
    assert rig.commands(before)[:2] == ["SetHoldRegs(0,257,1,{20},U16)", "GetHoldRegs(0,257,1,U16)"]
    assert rig.view().force_percent == 20


def test_set_force_is_accepted_before_homing(model: ModelFactory) -> None:
    rig = connected(model)
    assert rig.manager.set_force(50) is None  # gripper.md 8: the robot test's first write
    rig.run_for(0.05)
    assert rig.writes() == ["SetHoldRegs(0,257,1,{50},U16)"]


@pytest.mark.parametrize(
    ("move", "expected"),
    [
        ((300, None), ["SetHoldRegs(0,259,1,{300},U16)", "GetHoldRegs(0,259,1,U16)"]),
        ((300, 80), ["SetHoldRegs(0,257,1,{80},U16)", "GetHoldRegs(0,257,1,U16)"]),
    ],
)
def test_a_read_back_that_differs_fails_write_not_verified_and_is_not_repeated(
    model: ModelFactory, move: tuple[int, int | None], expected: list[str]
) -> None:
    """Criterion 7.

    Proven by breaking the product: with ``if read != value:`` of ``_verified_write`` changed
    to ``if False:`` this fails (comms stays ok and the move goes on).
    """
    rig = homed(model)
    rig.model.faults.gripper_write_ignored = True  # acknowledged, not applied
    kept = rig.model.gripper.view()
    before = len(rig.calls)
    assert rig.manager.move(*move) is None
    rig.run_until(lambda: rig.view().comms == "failed", within_s=1.0)
    assert rig.view().reason == "write_not_verified"
    rig.run_for(1.0)
    assert rig.commands(before) == [*expected, CLOSE0]
    failed = [e for e in rig.all_events() if e.data.get("what") == "comms_failed"]
    register, wrote, read = (259, 300, kept.reference) if move[1] is None else (257, 80, kept.force)
    assert f"register {register}: wrote {wrote}, read {read}" in failed[-1].message
    no_command_for(rig)
    assert "moved" not in rig.whats()


def test_a_move_waits_its_spacing_and_the_latest_wins(model: ModelFactory) -> None:
    rig = homed(model)
    assert rig.manager.move(100, None) is None
    rig.run_until(lambda: "moved" in rig.whats(), within_s=1.0)
    first = next(c for c in reversed(rig.calls) if c.write)
    assert rig.manager.move(200, None) is None
    assert rig.manager.move(300, None) is None
    rig.run_for(0.2)
    assert [c.command for c in rig.calls if c.write][-1] == first.command
    rig.run_for(1.0)
    positions = [c for c in rig.calls if c.write and ",259," in c.command]
    assert [c.command for c in positions] == [
        "SetHoldRegs(0,259,1,{100},U16)",
        "SetHoldRegs(0,259,1,{300},U16)",
    ]
    gap = seconds(positions[1].start_ns, positions[0].start_ns)
    assert MOVE_MIN_INTERVAL_S <= gap <= MOVE_MIN_INTERVAL_S + 0.02


def test_moves_arriving_before_any_cycle_replace_each_other(model: ModelFactory) -> None:
    rig = homed(model)
    for opening in (100, 200, 300):
        assert rig.manager.move(opening, None) is None
    rig.run_for(1.0)
    assert [c for c in rig.writes() if ",259," in c] == ["SetHoldRegs(0,259,1,{300},U16)"]


def test_a_move_before_homing_is_refused_not_homed(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    assert rig.view().homed is False
    assert rig.manager.move(500, None) == "not_homed"
    rig.run_for(2.0)
    assert rig.writes() == []


@pytest.mark.parametrize(
    "call",
    [
        ("move", (-1, None)),
        ("move", (1001, None)),
        ("move", (True, None)),
        ("move", (500.0, None)),
        ("move", (500, 19)),
        ("move", (500, 101)),
        ("move", (500, True)),
        ("move", (500, 50.0)),
        ("set_force", (19,)),
        ("set_force", (101,)),
        ("set_force", (False,)),
        ("set_force", (60.0,)),
    ],
)
def test_values_out_of_range_are_refused_with_value_error_and_nothing_is_sent(
    model: ModelFactory, call: tuple[str, tuple[Any, ...]]
) -> None:
    rig = homed(model)
    name, args = call
    before = len(rig.calls)
    with pytest.raises(ValueError, match=r"."):
        getattr(rig.manager, name)(*args)
    rig.run_for(1.0)
    assert rig.writes(before) == []


def test_both_directions_of_open_at_1000(model: ModelFactory) -> None:
    rig = model(config=ee_config(open_at_1000=False), gripper_open_at_1000=False)
    rig.connect_ok()
    rig.home_ok()
    for opening, register in ((1000, 0), (0, 1000), (250, 750)):
        before = len(rig.calls)
        assert rig.manager.move(opening, None) is None
        rig.run_for(2.0)
        assert rig.writes(before) == [f"SetHoldRegs(0,259,1,{{{register}}},U16)"]
        view = rig.view()
        assert (view.target_permille, view.opening_permille) == (opening, opening)
        assert rig.model.gripper.view().opening_permille == opening  # the physical jaws


# == criterion 8: a lost link, a changed connection, a session reset ===========================


def test_a_changed_dashboard_connection_while_connected_is_a_lost_link(
    model: ModelFactory,
) -> None:
    """Criterion 8: no exchange on the new connection (the master is bound to the one it was
    made on)."""
    rig = connected(model, gripper_initialised=True)
    rig.facts.dashboard_connection += 1  # link_up stays true
    before = len(rig.calls)
    rig.cycle()
    view = rig.view()
    assert (view.comms, view.reason, view.connecting) == ("not_connected", "link_lost", False)
    assert rig.ee_events()[-1] == ("disconnected", "link_lost")
    no_command_for(rig)
    assert rig.commands(before) == []
    rig.connect_ok()
    assert rig.commands(before)[:2] == [CLOSE0, CREATE]


def test_a_link_down_while_connected_is_a_lost_link_and_nothing_follows(
    model: ModelFactory,
) -> None:
    rig = connected(model, gripper_initialised=True)
    rig.facts.drop_link()
    before = len(rig.calls)
    rig.run_for(5.0)
    rig.facts.link_back()
    rig.run_for(QUIET_S)
    assert rig.commands(before) == []
    assert (rig.view().comms, rig.view().reason) == ("not_connected", "link_lost")
    assert rig.manager.home() == "end_effector_down"


def test_a_link_lost_during_connect_remembers_the_returned_index_as_stale(
    scripted: ScriptFactory,
) -> None:
    rig = scripted([ok("3")])
    assert rig.manager.connect() is None
    rig.cycle()  # ModbusCreate answered 3
    rig.facts.drop_link()
    rig.cycle()
    assert (rig.view().comms, rig.view().reason, rig.view().connecting) == (
        "not_connected",
        "link_lost",
        False,
    )
    rig.facts.link_back()
    no_command_for(rig, 5.0)
    rig.link.add(OK, *connect_script(index=0))
    rig.connect_ok()
    assert rig.commands()[1:] == ["ModbusClose(3)", *connect_commands(index=0)]


def test_a_changed_connection_before_the_last_read_of_connect_is_a_lost_link(
    scripted: ScriptFactory,
) -> None:
    rig = scripted(connect_script()[:4])
    assert rig.manager.connect() is None
    for _ in range(4):
        rig.cycle()
    rig.facts.dashboard_connection += 1
    rig.cycle()
    assert rig.commands() == connect_commands()[:4]
    assert (rig.view().comms, rig.view().reason) == ("not_connected", "link_lost")


@pytest.mark.parametrize("step", [0, 1, 4])
def test_a_connect_whose_own_exchange_timed_out_is_failed_timeout(
    scripted: ScriptFactory, step: int
) -> None:
    rig = scripted([*connect_script()[:step], TIMEOUT])
    assert rig.manager.connect() is None
    rig.run_until(lambda: not rig.view().connecting, within_s=2.0)
    assert (rig.view().comms, rig.view().reason) == ("failed", "timeout")
    rig.facts.link_back()
    no_command_for(rig, 5.0)
    assert rig.commands() == connect_commands()[: step + 1]


def test_a_session_reset_on_the_same_connection_keeps_the_master(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    before = len(rig.calls)
    for enabled in (True, False, True, False):  # Enable, then a disable, an alarm, ...
        rig.facts.session_enabled = enabled
        rig.run_for(2.0)
    assert set(rig.commands(before)) == {POLL}
    assert rig.view().comms == "ok"
    assert rig.model.masters_held == 1


# == criterion 9: release; nothing written from Stop, disable, the idle timer or shutdown ======


def test_nothing_is_written_while_stopped_disabled_idle_or_shut_down(model: ModelFactory) -> None:
    """gripper.md 9: a gripper holding an object keeps holding it."""
    rig = homed(model)
    rig.model.gripper.set_object(400)
    assert rig.manager.move(0, None) is None
    rig.run_until(lambda: rig.view().grasp == "holding", within_s=3.0)
    before = len(rig.calls)
    rig.facts.session_enabled = True
    rig.run_for(5.0)
    rig.facts.stop_latched, rig.facts.may_exchange = True, False  # Stop
    rig.run_for(5.0)
    rig.facts.may_exchange = True  # at rest
    rig.run_for(5.0)
    rig.facts.session_enabled = False  # disable, or the idle timer's auto_disable
    rig.run_for(5.0)
    rig.facts.stop_latched = False
    rig.run_for(5.0)
    assert rig.manager.release(1.0) is True  # shutdown step 5
    rig.run_for(10.0)
    assert rig.writes(before) == []
    assert [c for c in rig.commands(before) if c != POLL] == [CLOSE0]
    assert rig.model.gripper.view().object_permille == 400
    assert rig.model.gripper.view().state == 2


def test_release_sends_exactly_one_close_and_then_nothing(model: ModelFactory) -> None:
    rig = homed(model)
    before = len(rig.calls)
    assert rig.manager.release(1.0) is True
    assert rig.commands(before) == [CLOSE0]
    assert rig.calls[-1].origin == "server"
    assert rig.calls[-1].cycle == -1  # not from the manager's thread
    assert rig.model.masters_held == 0
    rig.run_for(10.0)
    assert rig.commands(before) == [CLOSE0]
    assert rig.manager.connect() == "busy"  # shutting down


def test_release_with_no_master_sends_nothing(model: ModelFactory) -> None:
    rig = model()
    assert rig.manager.release(1.0) is True
    assert rig.calls == []


def test_release_after_a_failure_closes_the_master_still_held(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    rig.model.when(POLL, REJECTED, times=3)
    rig.run_until(lambda: rig.view().comms == "failed", within_s=3.0)
    before = len(rig.calls)
    assert rig.manager.release(1.0) is True
    rig.run_for(5.0)
    assert rig.commands(before) == [CLOSE0]


@pytest.mark.serial  # a: the release returns within its timeout
def test_release_returns_within_its_timeout_when_the_link_never_answers(tmp_path: Path) -> None:
    gate = threading.Event()
    clock = FakeClock()

    class Blocking:
        def __init__(self) -> None:
            self.answers = connect_script()

        def exchange(self, _command: str, *, write: bool, origin: str) -> ExchangeOutcome:
            del write, origin
            if self.answers:
                return self.answers.pop(0)  # type: ignore[return-value]
            gate.wait(10.0)
            return TIMEOUT

    manager = build_manager(tmp_path, Blocking(), clock)
    assert manager.connect() is None
    for _ in range(5):
        manager.cycle()
    assert manager.view().comms == "ok"
    start = time.perf_counter()
    assert manager.release(0.2) is False
    took = time.perf_counter() - start
    gate.set()
    assert 0.15 <= took < 0.5, took


# == the view, the events, diagnostics =========================================================


def test_every_change_of_the_view_is_published(model: ModelFactory) -> None:
    rig = model(gripper_initialised=True)
    assert rig.manager.connect() is None
    for _ in range(40):
        rig.cycle()
        assert rig.published
        assert rig.published[-1] == rig.view()
        rig.clock.advance(0.05)
    assert rig.manager.home() is None
    for _ in range(60):
        rig.cycle()
        assert rig.published[-1] == rig.view()
        rig.clock.advance(0.05)
    assert rig.view().homed is True


def test_events_carry_the_state_and_their_reason(model: ModelFactory) -> None:
    rig = connected(model, gripper_initialised=True)
    restored = next(e for e in rig.all_events() if e.data.get("what") == "comms_restored")
    assert restored.kind == "end_effector"
    assert restored.robot_id == "cr3"
    assert restored.message == "The gripper is connected."
    state = restored.data["state"]
    assert (state["comms"], state["connecting"], state["reason"]) == ("ok", False, None)
    rig.facts.dashboard_connection += 1
    rig.cycle()
    lost = rig.all_events()[-1]
    assert lost.data["reason"] == "link_lost"
    assert lost.level == "warning"
    assert "Press Connect gripper" in lost.message


def test_diagnostics_are_plain_values(model: ModelFactory) -> None:
    rig = homed(model)
    diagnostics = rig.manager.diagnostics()
    json.dumps(diagnostics)
    assert diagnostics["master_index"] == 0
    assert diagnostics["connect_pressed"] is True
    assert diagnostics["exchanges"][-1]["command"] == rig.calls[-1].command


# == run on a real thread (the one test with real time) ========================================


def build_manager(
    data_dir: Path, link: Any, clock: Callable[[], int], **facts: Any
) -> EndEffectorManager:
    values = {
        "link_up": True,
        "powered": True,
        "may_exchange": True,
        "stop_latched": False,
        "session_enabled": False,
        "dashboard_connection": 1,
    }
    values.update(facts)
    return EndEffectorManager(
        DhAg145Driver(),
        ee_config(),
        robot_id="cr3",
        host="127.0.0.1",
        simulated=True,
        data_dir=data_dir,
        link=link,
        facts=lambda: EndEffectorFacts(**values),
        publish=lambda _view: None,
        events=EventBus(),
        clock_ns=clock,
    )


@pytest.mark.serial  # a: the thread stops promptly (a bound in seconds)
def test_run_on_a_thread_sends_nothing_before_connect_polls_after_and_stops_promptly(
    tmp_path: Path,
) -> None:
    sent: list[str] = []
    answers = connect_script()

    class Link:
        def exchange(self, command: str, *, write: bool, origin: str) -> ExchangeOutcome:
            del write, origin
            sent.append(command)
            return answers.pop(0) if answers else ok("1,1,1000")  # type: ignore[return-value]

    manager = build_manager(tmp_path, Link(), time.perf_counter_ns)
    stopping = threading.Event()
    thread = threading.Thread(target=manager.run, args=(stopping,), name="cr3-ee-test")
    thread.start()
    try:
        time.sleep(0.5)
        assert sent == []
        assert manager.connect() is None
        deadline = time.perf_counter() + 3.0
        while sent.count(POLL) < 3 and time.perf_counter() < deadline:
            time.sleep(0.01)
        assert sent[:5] == connect_commands()
        assert sent.count(POLL) >= 3
    finally:
        stopping.set()
        start = time.perf_counter()
        thread.join(1.0)
    assert not thread.is_alive()
    assert time.perf_counter() - start < 0.2


@pytest.mark.serial  # a: the calls return at once (a bound in seconds)
def test_the_core_facing_calls_return_at_once_while_the_link_is_blocked(tmp_path: Path) -> None:
    gate = threading.Event()
    blocked = threading.Event()
    answers = connect_script()

    class Link:
        def exchange(self, _command: str, *, write: bool, origin: str) -> ExchangeOutcome:
            del write, origin
            if answers:
                return answers.pop(0)  # type: ignore[return-value]
            blocked.set()
            gate.wait(5.0)
            return ok("1,1,1000")

    manager = build_manager(tmp_path, Link(), time.perf_counter_ns)
    stopping = threading.Event()
    thread = threading.Thread(target=manager.run, args=(stopping,), name="cr3-ee-test")
    thread.start()
    try:
        assert manager.connect() is None
        assert blocked.wait(3.0)  # the first poll is in flight and does not come back
        for call in (
            manager.view,
            manager.connect,
            manager.home,
            lambda: manager.move(500, None),
            lambda: manager.set_force(50),
            manager.diagnostics,
        ):
            start = time.perf_counter()
            call()
            assert time.perf_counter() - start < 0.05
    finally:
        gate.set()
        stopping.set()
        thread.join(2.0)
    assert not thread.is_alive()


# == the API's view of the end effector (routes_views; M6 section 7) ===========================


def test_the_api_computes_age_ms_from_t_poll_ns(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    builder = StateBuilder(config, start_ns=0)
    link = LinkStatus("dashboard", LinkState.UP, None, 0, 0, None)

    def snapshot(view: EndEffectorView) -> RobotSnapshot:
        zeros = dict.fromkeys(HealthCounters.__dataclass_fields__, 0)
        return RobotSnapshot(
            robot_id="cr3",
            seq=1,
            t_ns=0,
            state=RobotState.DISABLED,
            reason=None,
            message="m",
            dashboard=link,
            feedback_link=LinkStatus("feedback", LinkState.UP, None, 0, 0, None),
            motion_link=LinkStatus("motion", LinkState.UP, None, 0, 0, None),
            feedback=None,
            alarms=AlarmView(None, (), None, False),
            control=ControlView(
                session_enabled=False,
                session_epoch=0,
                stop=StopView(False, None, None),
                external_latched=False,
                external_reason=None,
                speed_fraction=0.25,
                operation=None,
                motion=None,
                drag_ours=False,
                at_rest=True,
            ),
            end_effector=view,
            recording=None,
            health=HealthCounters(**zeros),
        )

    view = EndEffectorView(
        comms="failed",
        homed=True,
        grasp="holding",
        opening_permille=400,
        target_permille=0,
        force_percent=80,
        reason="write_not_verified",
        homing=False,
        t_poll_ns=5 * NS,
        connecting=False,
    )
    state = builder.state_arguments(snapshot(view), 5 * NS + 250 * MS)["end_effector"]
    assert state.age_ms == pytest.approx(250.0)
    assert (state.comms, state.reason, state.homing, state.connecting) == (
        "failed",
        "write_not_verified",
        False,
        False,
    )
    assert (state.grasp, state.opening_permille, state.target_permille, state.force_percent) == (
        "holding",
        400,
        0,
        80,
    )
    never = EndEffectorView(
        comms="not_connected",
        homed=None,
        grasp=None,
        opening_permille=None,
        target_permille=None,
        force_percent=None,
        connecting=True,
    )
    state = builder.state_arguments(snapshot(never), 9 * NS)["end_effector"]
    assert state.age_ms is None
    assert state.connecting is True
    assert state.reason is None
