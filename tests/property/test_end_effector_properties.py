"""Property tests of the end-effector manager (M6 section 7; gripper.md 3 to 9).

For random sequences of the core's requests (connect, home, move, force, with values in and out
of range), of the facts (link, power, streams and Stop sequences, the latch, session resets, new
dashboard connections), of answers the gripper model cannot give (rejected, timeout, closed,
unsent, malformed) and of what happens to the gripper itself (objects, a power cycle, faults),
run against the fake robot's gripper model with an injected clock:

- no cycle makes two exchanges; none is made while the facts of that cycle say the link is down
  or exchanges may not start; no write while the Stop latch is set (the rig's guard,
  ``tests/eeutil.py``);
- every command text is on the allow-list: writes only to 256 with 1, 257 with 20 to 100 and
  259 with 0 to 1000, reads only of the readable set; the model counts no forbidden write;
- nothing is sent before the first accepted ``connect``;
- after a failure or a loss, nothing but at most one ``ModbusClose`` until ``connect`` is
  accepted again (ruling 117(a));
- a write answered ok is read back before any other write (gripper.md 6), unless the Stop latch
  intervened (that case is a test of its own in ``tests/unit/core/test_end_effector.py``);
- a value out of range is refused with ``ValueError`` and nothing else happens.

The expectations are written from the specification, not from the product's code. Deterministic:
the repository's hypothesis profile derandomizes (``tests/conftest.py``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import event, example, given, settings
from hypothesis import strategies as st

from backend.core.config import EndEffectorConfig
from backend.core.end_effector import ExchangeOutcome
from tests.eeutil import (
    CLOSED,
    REJECTED,
    TIMEOUT,
    UNSENT,
    FakeClock,
    ModelLink,
    Rig,
    ok,
    parse,
    read_target,
    use_clock,
    write_target,
)

ANSWERS: dict[str, ExchangeOutcome] = {
    "rejected": REJECTED,
    "timeout": TIMEOUT,
    "closed": CLOSED,
    "unsent": UNSENT,
    "malformed": ok("1,x"),
    "out_of_range": ok("7,9,5000"),
}

move = st.tuples(
    st.just("move"),
    st.sampled_from([-1, 0, 250, 250, 1000, 1001, True]),
    st.sampled_from([None, None, 19, 20, 50, 80, 101]),
)
# The latch and the stream are weighted up: the rules about them need a request and a change
# of these facts close together in one sequence.
fact = st.tuples(
    st.just("fact"),
    st.sampled_from(
        ["stop_latched"] * 3 + ["may_exchange"] * 2 + ["link_up", "powered", "session_enabled"]
    ),
    st.booleans(),
)
operation = st.one_of(
    st.just(("connect",)),
    st.just(("home",)),
    move,
    move,
    st.tuples(st.just("force"), st.sampled_from([19, 20, 70, 101, 50.0])),
    fact,
    fact,
    st.just(("new_connection",)),
    st.tuples(
        st.just("answer"),
        st.sampled_from(sorted(ANSWERS)),
        st.sampled_from(["", "GetHoldRegs", "SetHoldRegs", "ModbusCreate", "ModbusClose"]),
    ),
    st.tuples(
        st.just("gripper"),
        st.sampled_from(["object", "no_object", "reset", "ignore_writes", "stops_at", "normal"]),
    ),
    st.tuples(st.just("run"), st.sampled_from([0.0, 0.0, 0.05, 0.3, 1.0, 3.0, 11.0])),
)


class WatchedRig(Rig):
    """A rig that also checks the rules that span several exchanges (module docstring)."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.connect_accepted = False
        self.quiet_from: int | None = None  # index in calls where a failure began
        self.unread_write: tuple[int, int] | None = None  # (index, address) awaiting read-back
        self.latch_seen = False

    def exchange(self, command: str, *, write: bool, origin: str) -> ExchangeOutcome:
        assert self.connect_accepted, f"{command} sent before any connect was accepted"
        if self.quiet_from is not None:
            sent = [*self.commands(self.quiet_from), command]
            assert len(sent) == 1, f"after a failure, before connect: {sent}"
            assert parse(command).name == "ModbusClose", f"after a failure: {sent}"
        if write and self.unread_write is not None and not self.latch_seen:
            raise AssertionError(f"{command} before the read-back of {self.unread_write}")
        target = read_target(command)
        if target is not None and self.unread_write == (target[0], target[1]):
            self.unread_write = None
        outcome = super().exchange(command, write=write, origin=origin)
        written = write_target(command)
        if written is not None and outcome.kind == "ok":
            self.unread_write = (written[0], written[1])
            self.latch_seen = False
        return outcome

    def cycle(self) -> int:
        due = super().cycle()
        if self.facts.last is not None and self.facts.last.stop_latched:
            self.latch_seen = True
        view = self.view()
        failed = view.comms != "ok" and not view.connecting and self.connect_accepted
        if failed and self.quiet_from is None:
            self.quiet_from = len(self.calls)
            self.unread_write = None
        return due


def out_of_range(opening: Any, force: Any) -> bool:
    def bad(value: Any, low: int, high: int) -> bool:
        return type(value) is not int or not low <= value <= high

    return bad(opening, 0, 1000) or (force is not None and bad(force, 20, 100))


def apply(rig: WatchedRig, op: tuple[Any, ...]) -> None:
    manager = rig.manager
    kind = op[0]
    if kind == "connect":
        was_ok = rig.view().comms == "ok"
        if manager.connect() is None and not was_ok:
            rig.connect_accepted = True
            rig.quiet_from = None
    elif kind == "home":
        manager.home()
    elif kind == "move":
        _, opening, force = op
        if out_of_range(opening, force):
            before = len(rig.calls)
            with pytest.raises(ValueError, match=r"."):
                manager.move(opening, force)
            assert len(rig.calls) == before
        else:
            manager.move(opening, force)
    elif kind == "force":
        if out_of_range(500, op[1]):
            with pytest.raises(ValueError, match=r"."):
                manager.set_force(op[1])
        else:
            manager.set_force(op[1])
    elif kind == "fact":
        setattr(rig.facts, op[1], op[2])
    elif kind == "new_connection":
        rig.facts.dashboard_connection += 1
    elif kind == "answer":
        rig.model.when(op[2], ANSWERS[op[1]])
    elif kind == "gripper":
        gripper = rig.model.gripper
        faults = rig.model.faults
        action = op[1]
        if action == "object":
            gripper.set_object(400)
        elif action == "no_object":
            gripper.set_object(None)
        elif action == "reset":
            gripper.reset()
        elif action == "ignore_writes":
            faults.gripper_write_ignored = True
        elif action == "stops_at":
            faults.gripper_home_stops_at = 500
        else:
            faults.gripper_write_ignored = False
            faults.gripper_home_stops_at = None
    elif kind == "run":
        if op[1] == 0.0:
            rig.cycle()
        else:
            rig.run_for(op[1])


START = [("connect",), ("run", 1.0)]
HOMED_START = [*START, ("home",), ("run", 3.0)]


# Sequences that must be in every run, whatever hypothesis draws (the rules of section 7
# criterion 3 need a request and a latch close together).
@example(
    start=HOMED_START,
    ops=[("move", 250, None), ("fact", "stop_latched", True), ("run", 1.0)],
    initialised=False,
    open_at_1000=True,
)
@example(
    start=HOMED_START,
    ops=[("move", 250, 80), ("run", 0.0), ("fact", "stop_latched", True), ("run", 1.0)],
    initialised=True,
    open_at_1000=False,
)
@example(
    start=START,
    ops=[("fact", "may_exchange", False), ("run", 3.0), ("fact", "may_exchange", True)],
    initialised=True,
    open_at_1000=True,
)
@settings(max_examples=300)
@given(
    start=st.sampled_from([[], START, HOMED_START, HOMED_START]),
    ops=st.lists(operation, min_size=1, max_size=40),
    initialised=st.booleans(),
    open_at_1000=st.booleans(),
)
def test_the_manager_keeps_its_exchange_rules_whatever_happens(
    tmp_path_factory: pytest.TempPathFactory,
    start: list[tuple[Any, ...]],
    ops: list[tuple[Any, ...]],
    initialised: bool,
    open_at_1000: bool,
) -> None:
    """Proven by breaking the product, each change on its own:

    - ``self._connect_requested_ns`` initialised to ``clock_ns()`` in ``__init__``: fails
      (a command sent before any connect was accepted);
    - the last line of ``_work`` changed to ``return self._work(facts, self._clock_ns())``:
      fails (two exchanges in one cycle);
    - ``facts.may_exchange`` taken out of the condition of ``_work``: fails (an exchange while
      not allowed);
    - in ``_latched`` the slot kept and the move not cancelled, and the write check of ``_work``
      changed to ``if False:``: fails (a write while the Stop latch is set), on the explicit
      examples; hypothesis alone needed about 3000 examples to find it.
    """
    clock = FakeClock()
    with pytest.MonkeyPatch.context() as patch:
        use_clock(patch, clock)
        link = ModelLink(clock, gripper_initialised=initialised, gripper_open_at_1000=open_at_1000)
        rig = WatchedRig(
            link,
            clock,
            Path(tmp_path_factory.mktemp("ee")),
            config=EndEffectorConfig(driver="dh_ag145", open_at_1000=open_at_1000),
        )
        seen: set[str] = set()
        for op in [*start, *ops, ("fact", "link_up", True), ("run", 3.0)]:
            apply(rig, op)
            if not rig.connect_accepted:
                assert rig.calls == []
            if rig.view().homed:
                seen.add("homed")
            if rig.writes():
                seen.add("wrote")
            if rig.view().comms == "failed":
                seen.add("failed")
        for name in sorted(seen):
            event(name)
        assert link.gripper.view().forbidden_writes == 0
