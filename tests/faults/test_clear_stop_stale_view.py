"""T7.16g, BOARD.md rulings 179 and 181: Clear Stop after an interrupted command, with feedback
that arrives late. Through `RobotCore` on the fake robot, black box (`tests/stalefeedutil.py`).

The fault (ruling 179(a)): guard G2 settled an interrupted command with the first view RECEIVED
after the command's exchange had ended. A packet's content is older than its receipt, so a packet
the robot sampled before the command took effect, received just after its reply, settled it: in
the gate's serial pass Clear Stop was accepted 2.2 ms after a `StartDrag()` exchange ended, the
arm in drag mode and enabled. The rule (ruling 179(b)): **a view settles a command's end only if
the robot sent it after that end.** The fix (T7.12j, `backend/core/tracker.py` `sent_after`)
puts the packet's controller timestamp on the host clock with the tracker's least offset over its
30 s window and asks for more than 10 ms after the end.

On the fake robot a packet is sent when its state is read (`FeedbackSample.sampled_ns`);
`feedback_delay_s` is the time it then spends on its way, plus a draw from 0 to
`feedback_jitter_s`, in order, with the content and the controller timestamp of the moment it was
read (fake-robot.md 6). The command's end is taken from the fake: its held reply is written
`HELD_S` after the command arrived, after the command has taken effect (fake-robot.md 6: the delay
comes before the command is carried out), so `arrival + HELD_S` is never later than the real end;
it can be earlier by the fake's lateness in waking from the hold (measured up to 0.15 ms), so for
a command the fake carries out at once a sample taken before the first sample that shows its
effect also counts as taken before the end (`Case.settled_by_a_view_sent_after_the_end`).

**Which delay.** Every delay here but the last test's is set MID-STREAM: after the core has
received `MID_STREAM_PACKETS` packets at the true offset, so that the tracker's window holds that
offset and the delay reads as lag (`set_latency`). The delays, `DELAYS`, are inside what the
freshness rules accept (`core.md` 4.3: F3, lag at most 50 ms; F1 counts from the receipt): 4,
12, 30 and 45 ms, and a jitter of 0 to 30 ms per packet. A delay CONSTANT from the first packet
of a connection cannot be told from the clock offset (`core.md` 4.3's known limit, ruling 181);
the fix covers it up to 2 ms. The last test pins that limit as a limit: a strict expected failure.

Measured before the fix (the report of T7.16g; 20 runs of each variant and delay): settled by a
view sent before the end in 20 of 20 at 12 ms in all four variants and 17 to 20 of 20 at 4 ms;
where `StopDrag()` is ignored, and with the reserved connection where it is obeyed, each such run
also accepted Clear Stop with the arm in drag mode and enabled and left drag mode on with no
latch. At no delay the same happened in 1 run of 80 here and 1 of 60 of
`test_clear_stop_window.py`'s case alone. `EnableRobot()`, `PowerOn()` and `ClearError()` were
settled by a stale view as often; `StopDrag()` never was.
"""

from __future__ import annotations

import functools
import statistics
import time
from collections.abc import Callable
from typing import Any

import pytest

from tests.batchutil import Attach, Batches, chunked
from tests.conftest import CoreFactory, FakeRobotFactory
from tests.motionrig import FAST
from tests.stalefeedutil import (
    INTERRUPTED,
    Delay,
    Interrupted,
    Poller,
    drag,
    ms,
    other_case,
    set_latency,
    start_drag_case,
)
from tests.support import wait_until

DELAYS = [
    Delay("4ms", 0.004),
    Delay("12ms", 0.012),
    Delay("30ms", 0.030),
    Delay("45ms", 0.045),
    Delay("jitter-0-30ms", 0.0, 0.030),
]
# Ruling 144, as measured on the fake robot: Clear Stop accepted 0.50 s after the latch where the
# latch's `StopDrag()` is obeyed, 3.05 s where it is ignored and the sequence disables the arm
# (with the fix, T7.12j measured 0.515 / 0.534 s and 3.071 / 3.049 s).
RULING_144_OBEYED_S = 0.50
RULING_144_IGNORED_S = 3.05
# What the fix may add beyond the delay itself: `sent_after`'s 10 ms, the next packet after that
# (one period, 8 ms), and a restart that the later view causes (the latch's `StopDrag()` again).
ALLOWANCE_S = 0.25
# The other commands: accepted, before the fix, 2.6 to 39 ms after the end; with it, the next
# packet sent more than 10 ms after the end, plus the delay.
OTHER_BOUND_S = 0.25
NOTHING_BOUND_S = 0.060  # nothing in flight: as in test_clear_stop_window.py, at every delay
NOTHING_RUNS = 20
LIMIT_DELAY = Delay("20ms-from-the-first-packet", 0.020)
RESTART_CODE = "stop_sequence_restarted"  # motion.md 12
QUIET_S = 1.0  # "no restart": a bounded wait by nature, after the sequence is at rest


def _start_drag_scene(
    core_factory: CoreFactory, reserved: bool, ignored: bool, delay: Delay
) -> None:
    rig, case = start_drag_case(core_factory, reserved=reserved, ignored=ignored, delay=delay)
    seen = case.describe()
    accepted = case.accepted
    assert accepted is not None, f"Clear Stop never accepted: {seen}"
    assert not case.accepted_while_dragging, f"accepted with the arm in drag mode: {seen}"
    assert case.settled_by_a_view_sent_after_the_end(), (
        f"settled by a view sent before the end: {seen}"
    )
    assert case.polled.codes() == {"stop_in_progress"}, seen
    bound_s = (RULING_144_IGNORED_S if ignored else RULING_144_OBEYED_S) + delay.most_s
    bound_s += ALLOWANCE_S
    assert (accepted.done_ns - case.latched_ns) / 1e9 <= bound_s, (bound_s, seen)
    assert case.drag_free_ns is None, f"the arm in drag mode with no latch: {seen}"
    assert not rig.fake.snapshot().dragging, seen


def _other_scene(core_factory: CoreFactory, item: Interrupted, delay: Delay) -> None:
    rig, case = other_case(core_factory, item, delay)
    seen = case.describe()
    accepted = case.accepted
    assert accepted is not None, f"Clear Stop never accepted: {seen}"
    assert case.polled.codes() == {"stop_in_progress"}, seen
    assert case.settled_by_a_view_sent_after_the_end(), (
        f"settled by a view sent before the end: {seen}"
    )
    assert (accepted.done_ns - case.ended_ns) / 1e9 <= OTHER_BOUND_S + delay.most_s, seen
    wait_until(lambda: item.ends_as_specified(rig), 2.0, f"the arm as {item.command} left it")
    rig.wait_state(item.end_state, 3.0)
    assert not rig.snap().control.stop.latched
    assert case.drag_free_ns is None, f"the arm in drag mode with no latch: {seen}"


@pytest.mark.serial  # a: Clear Stop within 0.060 s of the latch at every delay
@pytest.mark.parametrize("delay", DELAYS, ids=[d.name for d in DELAYS])
def test_with_nothing_interrupted_a_delay_adds_nothing(
    core_factory: CoreFactory, delay: Delay
) -> None:
    """Ruling 144's "with nothing in flight Clear Stop is accepted as before", the delay set
    MID-STREAM: `NOTHING_RUNS` Stops on an enabled arm at rest, Clear Stop every 2 ms from each
    latch: accepted within `NOTHING_BOUND_S` of the latch every time, nothing added for the
    delay, every refusal `stop_in_progress`. The measured times are printed."""
    rig = drag(core_factory)
    set_latency(rig, delay.delay_s, delay.jitter_s)
    measured_ms: list[float] = []
    for _ in range(NOTHING_RUNS):
        rig.wait_core_at_rest()
        rig.wait_no_operation()
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
        with Poller(rig, 1.0) as poller:
            polled = poller.result()
        latched = rig.wait_stop_event("latched", t0)
        accepted = polled.accepted
        assert accepted is not None, polled.show(latched.t_ns)
        assert polled.codes() <= {"stop_in_progress"}, polled.show(latched.t_ns)
        measured_ms.append(ms(accepted.done_ns, latched.t_ns))
    summary = (
        f"delay {delay.name}: Clear Stop accepted after the latch, ms: min {min(measured_ms)}, "
        f"median {statistics.median(measured_ms)}, max {max(measured_ms)}; all {measured_ms}"
    )
    print(summary)
    assert max(measured_ms) <= NOTHING_BOUND_S * 1e3, summary


@pytest.mark.serial  # a: Clear Stop within 0.060 s of the sequence at rest
@pytest.mark.parametrize("delay", DELAYS, ids=[d.name for d in DELAYS])
def test_a_stop_in_drag_mode_is_not_restarted_by_a_view_sent_before_its_stop_drag_took_effect(
    core_factory: CoreFactory, delay: Delay
) -> None:
    """Ruling 179(b) for the drag-on-under-Stop rule (`motion.md` 12, ruling 134(b)): drag mode
    of ours on, the delay set MID-STREAM; Stop pressed; the latch's `StopDrag()` is obeyed. The
    packets sent before it took effect still show drag mode on and arrive after its reply; they
    must not count as "drag mode on after the latch's `StopDrag()` was settled": no restart (no
    notice `stop_sequence_restarted`), exactly one `StopDrag()`, nothing else sent, drag mode
    off; Clear Stop accepted within `NOTHING_BOUND_S` of the sequence's `at_rest`.

    Proven by breaking the product: the receipt comparison put back in
    `_drag_on_under_stop_locked` (`view.t_rx_ns > settled[2]` for `sent_after`) made it fail
    (catalogue)."""
    rig = drag(core_factory)
    rig.start_drag()
    set_latency(rig, delay.delay_s, delay.jitter_s)
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    at_rest = rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    time.sleep(QUIET_S)
    sent = [
        (r.name, ms(r.time_ns, t0))
        for r in rig.dashboard_received(t0)
        if r.name not in ("geterrorid", "robotmode")
    ]
    seen = {"sent": sent, "at_rest_ms": ms(at_rest.t_ns, t0)}
    assert not rig.notices(RESTART_CODE, t0), f"a restart for a view sent before: {seen}"
    assert [name for name, _ in sent] == ["stopdrag"], seen
    assert not rig.fake.snapshot().dragging, seen
    with Poller(rig, 1.0) as poller:
        polled = poller.result()
    accepted = polled.accepted
    assert accepted is not None, (polled.show(t0), seen)
    assert polled.codes() <= {"stop_in_progress"}, polled.show(t0)


@pytest.mark.serial  # a: the scene's timing (Clear Stop every 2 ms around the end)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="ruling 181(c), core.md 4.3's known limit: a delay constant from the first packet of "
    "a connection cannot be told from the clock offset; covered only up to 2 ms",
)
def test_the_known_limit_a_delay_constant_from_the_first_packet_is_not_seen(
    core_factory: CoreFactory, fake_robot_factory: FakeRobotFactory
) -> None:
    """PINS A LIMIT, not a guarantee. The delay is set BEFORE the core connects (20 ms, constant
    from the first packet of the connection): the tracker takes it for clock offset (no lag), so
    `sent_after` cannot tell a packet read before `StartDrag()` took effect from one read after,
    beyond its 2 ms allowance. The scene is the reserved connection with `StopDrag()` ignored.
    Only the ruling-179(b) assertion is made, and it is expected to FAIL (a strict expected
    failure): the day the limit is closed this test turns red and is turned into a test of the
    rule. Anything else going wrong fails the test outright (`pytest.fail`)."""
    fake = fake_robot_factory(FAST)
    _, case = start_drag_case(
        core_factory,
        reserved=True,
        ignored=True,
        delay=LIMIT_DELAY,
        fake_before_connect=fake,
    )
    seen = case.describe()
    if case.accepted is None:
        pytest.fail(f"Clear Stop never accepted: {seen}")
    if case.polled.codes() != {"stop_in_progress"}:
        pytest.fail(f"a refusal other than stop_in_progress: {seen}")
    assert case.settled_by_a_view_sent_after_the_end(), (
        f"settled by a view sent before the end: {seen}"
    )


# M7 6.3 method 1: the scenes of the two tests above at the delays of 4 and 12 ms run four at a
# time, each on its own fake robot and core (`tests/batchutil.py`); each test reads its own scene's
# outcome. The scenes at 30 ms, 45 ms and 0 to 30 ms of jitter run alone: their feedback is within
# 20 ms or less of the freshness rule's 50 ms of lag (F3), a margin below the method's 50 ms (one
# batched scene at 45 ms got `feedback_not_fresh` with a stall of 45.5 ms in its batch).
_DELAY = {d.name: d for d in DELAYS}
_ITEM = {c.op: c for c in INTERRUPTED}
_BATCHED_DELAYS = ("4ms", "12ms")


def _groups(keys: list[Any]) -> list[list[Any]]:
    """The keys at the batched delays in fours; every other key alone."""
    alone = [[k] for k in keys if k[-1] not in _BATCHED_DELAYS]
    return chunked([k for k in keys if k[-1] in _BATCHED_DELAYS]) + alone


_START_DRAG_KEYS = [(r, i, d.name) for r in (False, True) for i in (False, True) for d in DELAYS]
_OTHER_KEYS = [(c.op, d.name) for c in INTERRUPTED for d in DELAYS]


def _scene(key: Any) -> Callable[..., None]:
    if len(key) == 3:
        reserved, ignored, delay = key
        return functools.partial(
            _start_drag_scene, reserved=reserved, ignored=ignored, delay=_DELAY[delay]
        )
    return functools.partial(_other_scene, item=_ITEM[key[0]], delay=_DELAY[key[1]])


SCENES = Batches(_groups(_START_DRAG_KEYS) + _groups(_OTHER_KEYS), _scene)


@pytest.mark.serial  # a: Clear Stop accepted within ruling 144's time plus the delay
@pytest.mark.parametrize("delay", DELAYS, ids=[d.name for d in DELAYS])
@pytest.mark.parametrize("ignored", [False, True], ids=["stop-drag-obeyed", "stop-drag-ignored"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_an_interrupted_start_drag_is_settled_only_by_a_view_sent_after_its_end(
    core_factory: CoreFactory,
    reserved: bool,
    ignored: bool,
    delay: Delay,
    report_attachments: Attach,
) -> None:
    """Ruling 179(b) on ruling 179(a)'s scene, `test_clear_stop_window.py`'s first test with every
    feedback packet delivered late, the delay set MID-STREAM (it reads as lag): `StartDrag()`
    written, its reply and effect held `HELD_S`; Stop pressed at rest; Clear Stop every 2 ms from
    the latch.

    - Clear Stop is never accepted while the fake arm is in drag mode and enabled (read at once
      after the acceptance, in the polling thread);
    - the view that let it through was sent after the `StartDrag()` exchange's end and after
      the effect (where the latch's `StopDrag()` follows the reply on the one connection and is
      obeyed, this is the only check that can fail: drag mode is on for under a millisecond);
    - every refusal is `stop_in_progress`;
    - Clear Stop IS accepted, within ruling 144's time plus the delay plus `ALLOWANCE_S` of the
      latch;
    - for 1.5 s after, the arm is never in drag mode without a latch.

    Proven by breaking the product: the comparison of ruling 143(a) put back in
    `_interrupted_command_unsettled_locked` (`view.t_rx_ns > ended_ns` for `sent_after`) made
    every variant fail at 12 ms (catalogue)."""
    SCENES.run((reserved, ignored, delay.name), core_factory, attach=report_attachments)


@pytest.mark.serial  # a: Clear Stop within 0.25 s of the end plus the delay
@pytest.mark.parametrize("delay", DELAYS, ids=[d.name for d in DELAYS])
@pytest.mark.parametrize("item", INTERRUPTED, ids=[c.op for c in INTERRUPTED])
def test_another_interrupted_command_is_settled_only_by_a_view_sent_after_its_end(
    core_factory: CoreFactory, item: Interrupted, delay: Delay, report_attachments: Attach
) -> None:
    """Ruling 179(b) for the other commands of `test_clear_stop_window.py`'s `INTERRUPTED`
    (`EnableRobot()`, `PowerOn()`, `ClearError()`, the `StopDrag()` of an operator's
    `drag_stop`), each written and its reply held `HELD_S`, Stop pressed, Clear Stop every 2 ms,
    the delay set MID-STREAM: Clear Stop is accepted, within `OTHER_BOUND_S` plus the delay of
    the end; every refusal is `stop_in_progress`; the view that let it through was sent after the
    end; the arm ends as the command leaves it, and the latch is clear.

    Measured before the fix (20 runs each at no delay, 4 and 12 ms): `EnableRobot()`, `PowerOn()`
    and `ClearError()` were settled by a view sent before the end in 20 of 20 runs at 12 ms (19,
    20 and 20 of 20 at 4 ms; 1, 2 and 0 at none), Clear Stop accepted 2.6 to 9.4 ms after the
    end, with no other consequence seen: the arm ended as specified every time. `StopDrag()`
    never was: a view sent before its end shows drag mode on with the arm enabled, which refuses
    Clear Stop by itself (guard G2, ruling 137(i)); accepted 11 to 39 ms after the end."""
    SCENES.run((item.op, delay.name), core_factory, attach=report_attachments)
