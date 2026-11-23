"""T7.16g, BOARD.md ruling 179: Clear Stop after an interrupted command, with feedback that arrives
late. Through `RobotCore` on the fake robot, black box (`tests/stalefeedutil.py`).

The fault (ruling 179(a)): guard G2 settled an interrupted command with the first view RECEIVED
after the command's exchange had ended. A packet's content is older than its receipt, so a packet
the robot sampled before the command took effect, received just after its reply, settled it: in
the gate's serial pass Clear Stop was accepted 2.2 ms after a `StartDrag()` exchange ended, the
arm in drag mode and enabled. The rule (ruling 179(b)): **a view settles a command's end only if
the robot sent it after that end.** On the fake robot a packet is sent when its state is read
(`FeedbackSample.sampled_ns`); `feedback_delay_s` is the time it then spends on its way, in order,
with the content and the controller timestamp of that moment (fake-robot.md 6). The command's end
is taken from the fake: its held reply is written `HELD_S` after the command arrived, after the
command has taken effect (fake-robot.md 6: the delay comes before the command is carried out), so
`arrival + HELD_S` is never later than the real end; it can be earlier by the fake's lateness in
waking from the hold (measured up to 0.15 ms), so for a command the fake carries out at once a
sample taken before the first sample that shows its effect also counts as taken before the end
(`Case.settled_by_a_view_sent_after_the_end`).

The latencies used, `LATENCIES_S`, are inside what the freshness rules accept (`core.md` 4.3: a
latency set on a running connection reads as a lag of that size, under F3's 50 ms; F1 counts from
the receipt). At 12 ms, more than one feedback period, a packet read before the command took
effect is on its way whenever the reply is written.

Written before the fix (T7.12j), measured on the product as it was at ruling 179 (20 runs of each
variant and latency, the report of T7.16g): settled by a view sent before the end in 20 of 20 at
12 ms in all four variants, and in 17 to 20 of 20 at 4 ms; where `StopDrag()` is ignored, and
with the reserved connection where it is obeyed, each such run also accepted Clear Stop with the
arm in drag mode and enabled and left drag mode on with no latch. At no latency the same
happened in 1 run of 80 here and 1 of 60 of `test_clear_stop_window.py`'s case alone. The test of
nothing interrupted passes before and after.
"""

from __future__ import annotations

import statistics
import time

import pytest

from tests.conftest import CoreFactory
from tests.stalefeedutil import (
    INTERRUPTED,
    Interrupted,
    Poller,
    drag,
    ms,
    other_case,
    set_latency,
    start_drag_case,
)
from tests.support import wait_until

LATENCIES_S = (0.004, 0.012)
# Ruling 144, as measured on the fake robot: Clear Stop accepted 0.50 s after the latch where the
# latch's `StopDrag()` is obeyed, 3.05 s where it is ignored and the sequence disables the arm.
RULING_144_OBEYED_S = 0.50
RULING_144_IGNORED_S = 3.05
# What the fix may add beyond the latency itself: the next packet sent after the end (one period,
# 8 ms), a restart that the later view causes (the latch's `StopDrag()` again), and the margin of
# ruling 179(c) for the controller's own delay in showing the drag flag (a named constant of the
# fix). 0.25 s; to be compared with that constant once it exists.
ALLOWANCE_S = 0.25
OTHER_LATENCY_S = 0.012
# The other commands: accepted, today, 2.6 to 39 ms after the end; with the fix, the next packet
# sent after the end, the latency and ruling 179(c)'s margin.
OTHER_BOUND_S = 0.25
NOTHING_BOUND_S = 0.060  # nothing in flight: as in test_clear_stop_window.py (19 to 23 ms)
NOTHING_RUNS = 20


@pytest.mark.serial  # a: Clear Stop accepted within ruling 144's time plus the latency
@pytest.mark.parametrize("latency_s", LATENCIES_S, ids=lambda s: f"{s * 1e3:g}ms")
@pytest.mark.parametrize("ignored", [False, True], ids=["stop-drag-obeyed", "stop-drag-ignored"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_an_interrupted_start_drag_is_settled_only_by_a_view_sent_after_its_end(
    core_factory: CoreFactory, reserved: bool, ignored: bool, latency_s: float
) -> None:
    """Ruling 179(b) on ruling 179(a)'s scene, `test_clear_stop_window.py`'s first test with every
    feedback packet delivered `latency_s` after it was sampled: `StartDrag()` written, its reply
    and effect held `HELD_S`; Stop pressed at rest; Clear Stop every 2 ms from the latch.

    - Clear Stop is never accepted while the fake arm is in drag mode and enabled (read at once
      after the acceptance, in the polling thread);
    - the view that let it through was sent after the `StartDrag()` exchange's end (where the
      latch's `StopDrag()` follows the reply on the one connection and is obeyed, this is the
      only check that can fail: drag mode is on for under a millisecond);
    - every refusal is `stop_in_progress`;
    - Clear Stop IS accepted, within ruling 144's time plus the latency plus `ALLOWANCE_S` of the
      latch;
    - for 1.5 s after, the arm is never in drag mode without a latch."""
    rig, case = start_drag_case(
        core_factory, reserved=reserved, ignored=ignored, latency_s=latency_s
    )
    seen = case.describe()
    accepted = case.accepted
    assert accepted is not None, f"Clear Stop never accepted: {seen}"
    assert not case.accepted_while_dragging, f"accepted with the arm in drag mode: {seen}"
    assert case.settled_by_a_view_sent_after_the_end(), (
        f"settled by a view sent before the end: {seen}"
    )
    assert case.polled.codes() == {"stop_in_progress"}, seen
    bound_s = (RULING_144_IGNORED_S if ignored else RULING_144_OBEYED_S) + latency_s + ALLOWANCE_S
    assert (accepted.done_ns - case.latched_ns) / 1e9 <= bound_s, (bound_s, seen)
    assert case.drag_free_ns is None, f"the arm in drag mode with no latch: {seen}"
    snap = rig.fake.snapshot()
    assert not snap.dragging, seen


@pytest.mark.serial  # a: Clear Stop within 0.060 s plus the latency of the latch
@pytest.mark.parametrize("latency_s", LATENCIES_S, ids=lambda s: f"{s * 1e3:g}ms")
def test_with_nothing_interrupted_the_latency_adds_at_most_itself(
    core_factory: CoreFactory, latency_s: float
) -> None:
    """Ruling 144's "with nothing in flight Clear Stop is accepted as before", under a feedback
    latency: `NOTHING_RUNS` Stops on an enabled arm at rest, Clear Stop every 2 ms from each
    latch: accepted within `NOTHING_BOUND_S` plus the latency every time, every refusal
    `stop_in_progress`. The measured times are printed."""
    rig = drag(core_factory)
    set_latency(rig, latency_s)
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
        f"latency {latency_s * 1e3:g} ms: Clear Stop accepted after the latch, ms: min "
        f"{min(measured_ms)}, median {statistics.median(measured_ms)}, max {max(measured_ms)}; "
        f"all {measured_ms}"
    )
    print(summary)
    assert max(measured_ms) <= (NOTHING_BOUND_S + latency_s) * 1e3, summary


@pytest.mark.serial  # a: Clear Stop accepted within 0.25 s of the end plus the latency
@pytest.mark.parametrize("item", INTERRUPTED, ids=[c.op for c in INTERRUPTED])
def test_another_interrupted_command_is_settled_only_by_a_view_sent_after_its_end(
    core_factory: CoreFactory, item: Interrupted
) -> None:
    """Ruling 179(b) for the other commands of `test_clear_stop_window.py`'s `INTERRUPTED`
    (`EnableRobot()`, `PowerOn()`, `ClearError()`, the `StopDrag()` of an operator's
    `drag_stop`), each written and its reply held `HELD_S`, Stop pressed, Clear Stop every 2 ms,
    every feedback packet `OTHER_LATENCY_S` late: Clear Stop is accepted, within `OTHER_BOUND_S`
    plus the latency of the end; every refusal is `stop_in_progress`; the view that let it
    through was sent after the end; the arm ends as the command leaves it, and the latch is
    clear.

    Measured on the product at ruling 179 (20 runs each at no latency, 4 and 12 ms):
    `EnableRobot()`, `PowerOn()` and `ClearError()` were settled by a view sent before the end in
    20 of 20 runs at 12 ms (19, 20 and 20 of 20 at 4 ms; 1, 2 and 0 at none), Clear Stop accepted
    2.6 to 9.4 ms after the end, with no other consequence seen: the arm ended as specified every
    time. `StopDrag()` never was: a view sent before its end shows drag mode on with the arm
    enabled, which refuses Clear Stop by itself (guard G2, ruling 137(i)); accepted 11 to 39 ms
    after the end."""
    rig, case = other_case(core_factory, item, OTHER_LATENCY_S)
    seen = case.describe()
    accepted = case.accepted
    assert accepted is not None, f"Clear Stop never accepted: {seen}"
    assert case.polled.codes() == {"stop_in_progress"}, seen
    assert case.settled_by_a_view_sent_after_the_end(), (
        f"settled by a view sent before the end: {seen}"
    )
    assert (accepted.done_ns - case.ended_ns) / 1e9 <= OTHER_BOUND_S + OTHER_LATENCY_S, seen
    wait_until(lambda: item.ends_as_specified(rig), 2.0, f"the arm as {item.command} left it")
    rig.wait_state(item.end_state, 3.0)
    assert not rig.snap().control.stop.latched
    assert case.drag_free_ns is None, f"the arm in drag mode with no latch: {seen}"
