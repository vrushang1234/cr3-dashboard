"""T5.7 acceptance (1) to (10) for ``backend/control/loop.py``, with BOARD.md rulings 41, 50 and 51
(motion.md 4, 6 to 11, 18; M5 section 6).

The loop is driven tick by tick (``tests/looputil.py``): a scripted clock, a recording sink, a
host whose samples come from a first-order arm that follows the last target sent, and no thread
or socket. Where the specification fixes the series of targets exactly (one period of profile per
sending tick; the planned stop begun at step 3 of the tick that read the request), the targets
are compared with a reference ``PathProfile`` run here, so a loop that advances by elapsed time,
starts the stop a tick late or skips a period fails.
"""

from __future__ import annotations

import builtins
import gc
import io
import json
import logging
import math
import os
import socket
import statistics
import threading
import time
import tracemalloc
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.loop import (
    HEARTBEAT_TIMEOUT_MS,
    MAX_SEND_GAP_S,
    PLAN_SPEED_FACTOR,
    SETTLE_TIMEOUT_S,
    START_TOL_DEG,
    TICK_RING_SIZE,
    LoopSample,
    MotionLoop,
    stall_lag_ticks,
)
from backend.control.path import JointPath, PathLimits, path_limits, path_metrics
from backend.control.profile import PathProfile, ProfileState
from backend.control.ticker import Tick
from backend.robot.errors import ConnectionClosed, MalformedReply
from backend.safety.guard import Thresholds, guard_window_deg
from backend.safety.limits import JointLimits
from backend.safety.stop import STOP_PLANNED_TIMEOUT_S
from tests.looputil import (
    GOOD_GATE,
    HARD_FAILURES,
    HOME,
    JOG_CAPS,
    LIMITS,
    MS,
    PERIOD_NS,
    PERIOD_S,
    JumpingProfile,
    RecordingSink,
    Rig,
    SinkFault,
    check_invariants,
    jog_limits,
    line_path,
    make_reply,
    parse_servoj,
)

SECTION_16_FIELDS = ("lag_s", "stop_time_s", "stop_distance_deg", "settle_time_s", "speed_deg_s")
GATE_FAILED_ROWS = {
    "wrong_robot": "wrong_robot",
    "not_enabled": "not_enabled",
    "mode": "mode",
    "queue_stopped": "queue_stopped",
}


def near_limit(joint: int, direction: int, room_deg: float) -> tuple[float, ...]:
    """HOME with ``joint`` placed ``room_deg`` short of its soft limit in ``direction``."""
    q = list(HOME)
    q[joint] = (
        LIMITS.soft_upper(joint) - room_deg
        if direction > 0
        else LIMITS.soft_lower(joint) + room_deg
    )
    return tuple(q)


def reference(
    path: JointPath, pl: PathLimits, ticks: int, *, stop_at: int | None = None
) -> list[tuple[float, ...]]:
    """The generator targets of ``ticks`` sending ticks, the stop begun before tick ``stop_at``."""
    profile = PathProfile(path.length, pl)
    out = []
    for k in range(ticks):
        if stop_at is not None and k == stop_at:
            profile.begin_stop()
        out.append(path.at(profile.step().s))
    return out


def assert_series(got: list[tuple[float, ...]], want: list[tuple[float, ...]]) -> None:
    """The same targets, as ``ServoJ`` carries them (six decimals, protocol.md 5)."""
    assert len(got) == len(want), (len(got), len(want))
    for k, (a, b) in enumerate(zip(got, want, strict=True)):
        for j in range(6):
            assert abs(a[j] - b[j]) <= 5.1e-7, f"tick {k}, joint {j + 1}: {a[j]} vs {b[j]}"


def end_tick(rig: Rig) -> int:
    assert len(rig.host.records) == 1, rig.host.records
    return rig.host.records[0][0]


def assert_silent_after_end(rig: Rig, extra: int = 10) -> None:
    """After the motion record nothing more is sent, and the last status is ``None``."""
    ended = end_tick(rig)
    assert all(no <= ended for no, _ in rig.sends), (ended, rig.sends[-3:])
    count = len(rig.sink.sent)
    rig.run(extra)
    assert len(rig.sink.sent) == count
    assert rig.last_status() is None


def reason_of(record: dict[str, Any]) -> set[str]:
    """The names a record gives for its end: the end reason and, for a fault, the fault."""
    return {str(record.get("end_reason")), str(record.get("fault"))}


# -- construction ----------------------------------------------------------------------------------


def test_constants_are_those_of_motion_md() -> None:
    assert MAX_SEND_GAP_S == 0.150
    assert PLAN_SPEED_FACTOR == 0.95
    assert START_TOL_DEG == 0.1
    assert HEARTBEAT_TIMEOUT_MS == 300.0
    assert SETTLE_TIMEOUT_S == 1.0
    assert TICK_RING_SIZE == 2000
    assert STOP_PLANNED_TIMEOUT_S == 1.5


@pytest.mark.parametrize(
    "kwargs",
    [
        {"heartbeat_timeout_ms": 0.0},
        {"heartbeat_timeout_ms": -5.0},
        {"heartbeat_timeout_ms": math.nan},
        {"settle_timeout_s": 0.0},
        {"settle_timeout_s": math.inf},
        {"settle_timeout_s": math.nan},
    ],
)
def test_unusable_timeouts_are_refused(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError, match=r"."):
        MotionLoop(RecordingSink(), Rig().host, limits=LIMITS, thresholds=Thresholds(), **kwargs)


# -- (1) tick order, stream states, one period per sending tick ------------------------------------


def test_with_no_stream_tick_sends_nothing() -> None:
    rig = Rig()
    rig.run(100)
    assert rig.sink.sent == []
    assert rig.host.statuses == []
    assert rig.host.records == []
    assert rig.host.faults == []


def test_each_tick_reads_the_clock_once() -> None:
    rig = Rig()
    rig.jog(2, +1)
    for _ in range(10):
        before = rig.clock.reads
        rig.heartbeat("m1")
        rig.step()
        assert rig.clock.reads - before == 1


def test_a_jog_sends_one_period_of_profile_per_tick() -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.25)
    rig.run(60, heartbeat="m1")
    path, pl = jog_limits(0, +1, HOME, fraction=0.25)
    assert_series(rig.targets, reference(path, pl, 60))
    assert [no for no, _ in rig.sends] == list(range(60))


@pytest.mark.parametrize("pattern", ["every_second_skipped", "jitter", "late_by_100ms"])
def test_skipped_and_late_ticks_give_the_same_series_later(pattern: str) -> None:
    rig = Rig()
    rig.jog(2, -1, fraction=0.5)
    steps = 50
    for k in range(steps):
        rig.heartbeat("m1")
        if pattern == "every_second_skipped":
            rig.step(dt_ns=2 * PERIOD_NS, skipped=1)
        elif pattern == "jitter":
            dt_ms = (31, 17, 45, 90, 30, 120, 24)[k % 7]
            rig.step(dt_ns=dt_ms * MS, skipped=dt_ms // 31)
        else:
            rig.step(dt_ns=PERIOD_NS, late_ns=100 * MS)
    path, pl = jog_limits(2, -1, HOME, fraction=0.5)
    assert len(rig.targets) == steps
    assert_series(rig.targets, reference(path, pl, steps))
    assert rig.host.faults == []


def test_stream_states_reach_the_host_once_per_change() -> None:
    rig = Rig(q0=near_limit(3, +1, 4.0))
    rig.jog(3, +1, fraction=1.0, motion_id="mx")
    rig.run(8, heartbeat="mx")
    assert rig.host.statuses == [(0, "mx", "running")]
    rig.loop.end("mx", "released")
    rig.run_until_ended()
    statuses = [(m, s) for _, m, s in rig.host.statuses]
    assert statuses == [("mx", "running"), ("mx", "stopping"), (None, None)]
    assert rig.host.statuses[1][0] == 8  # the stop begins on the tick that read the request
    assert rig.host.statuses[2][0] == end_tick(rig)


def test_an_end_request_begins_the_stop_on_the_next_tick_exactly() -> None:
    rig = Rig()
    rig.jog(1, -1, fraction=1.0)
    rig.run(12, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run(30)
    path, pl = jog_limits(1, -1, HOME, fraction=1.0)
    want = reference(path, pl, 42, stop_at=12)
    got = rig.targets
    # The stop follows the reference to its end; afterwards the last target is held.
    stop_end = next(i for i in range(13, 42) if want[i] == want[i - 1])
    assert_series(got[:stop_end], want[:stop_end])
    assert all(t == got[stop_end - 1] for t in got[stop_end:])


# -- (2) jog ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("direction", [+1, -1])
@pytest.mark.parametrize("joint", range(6))
def test_a_jog_moves_one_joint_within_its_cap_and_arrives_at_the_soft_limit(
    joint: int, direction: int
) -> None:
    start = near_limit(joint, direction, 7.0)
    rig = Rig(q0=start)
    fraction = 1.0
    rig.jog(joint, direction, fraction=fraction)
    rig.run_until_ended(heartbeat="m1", limit=400)
    targets = rig.targets
    assert targets, "nothing was sent"
    # Starts at the measured position.
    assert all(abs(targets[0][j] - start[j]) <= START_TOL_DEG for j in range(6))
    limit = LIMITS.soft_upper(joint) if direction > 0 else LIMITS.soft_lower(joint)
    previous = start
    for target in targets:
        for j in range(6):
            if j != joint:
                assert target[j] == start[j]
        step = target[joint] - previous[joint]
        assert step * direction >= 0.0  # never backwards
        assert abs(step) <= fraction * JOG_CAPS[joint] * PERIOD_S * (1 + 1e-6)
        assert (target[joint] - limit) * direction <= 1e-9  # never past the soft limit
        previous = target
    assert targets[-1][joint] == pytest.approx(limit, abs=1e-9)
    assert rig.record["end_reason"] == "arrived"
    assert rig.host.faults == []
    assert_silent_after_end(rig)


def test_a_jog_with_no_room_ends_at_once_and_sends_nothing() -> None:
    rig = Rig(q0=near_limit(4, +1, 0.01))
    rig.jog(4, +1)
    rig.run(5, heartbeat="m1")
    assert rig.sink.sent == []
    assert len(rig.host.records) == 1
    assert rig.host.faults == []


def test_a_jog_starts_from_the_position_measured_at_its_first_tick() -> None:
    rig = Rig()
    rig.arm.q[0] = 5.0
    rig.arm.q[2] = 33.0  # the arm was moved between the admission and the first tick
    rig.jog(0, +1)
    rig.step()
    first = rig.targets[0]
    assert first[2] == 33.0
    assert abs(first[0] - 5.0) <= START_TOL_DEG


# -- (3) release at any tick -----------------------------------------------------------------------


def _short_jog() -> Rig:
    rig = Rig(q0=near_limit(2, +1, 5.0))
    rig.jog(2, +1, fraction=1.0)
    return rig


def _short_jog_ticks() -> tuple[int, int]:
    """The tick the short jog's profile arrives (its target first repeats) and the end tick."""
    rig = _short_jog()
    rig.run_until_ended(heartbeat="m1")
    targets = rig.targets
    arrived = next(i for i in range(1, len(targets)) if targets[i] == targets[i - 1])
    return arrived, end_tick(rig)


SHORT_JOG_ARRIVED, SHORT_JOG_END = _short_jog_ticks()


@pytest.mark.parametrize("release_at", range(SHORT_JOG_END + 3))
def test_release_at_any_tick_stops_along_the_path_holds_then_falls_silent(release_at: int) -> None:
    rig = _short_jog()
    rig.run(release_at, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run_until_ended(limit=200)
    path, pl = jog_limits(2, +1, near_limit(2, +1, 5.0), fraction=1.0)
    record = rig.record
    if release_at >= SHORT_JOG_ARRIVED:
        # The profile had arrived: holding, or already silent; the release changes nothing.
        assert record["end_reason"] == "arrived"
        assert all(t[2] == pytest.approx(LIMITS.soft_upper(2), abs=1e-6) for t in rig.targets[-3:])
        assert_silent_after_end(rig)
        return
    targets = rig.targets
    want = reference(path, pl, len(targets), stop_at=release_at)
    stop_end = next(
        (i for i in range(release_at + 1, len(want)) if want[i] == want[i - 1]), len(want)
    )
    assert_series(targets[:stop_end], want[:stop_end])
    # Then the last target is repeated until settled; nothing afterwards.
    assert all(t == targets[stop_end - 1] for t in targets[stop_end:])
    assert record["end_reason"] == "released"
    assert rig.host.faults == []
    for name in SECTION_16_FIELDS:
        assert name in record, name
    if release_at > 0:
        assert record["speed_deg_s"] == pytest.approx(pl.v_lim_deg_s[2])
        # stop_time_s and stop_distance_deg against what the arm did (within one tick).
        stop_tick = release_at
        settled = end_tick(rig)
        assert record["stop_time_s"] == pytest.approx((settled - stop_tick) * PERIOD_S, abs=0.031)
        q_at = {e.no: e.sample.q_actual_deg[2] for e in rig.log if e.sample is not None}
        travel = abs(q_at[settled] - q_at[stop_tick])
        per_tick = max(abs(q_at[k + 1] - q_at[k]) for k in range(stop_tick - 1, settled))
        assert abs(record["stop_distance_deg"] - travel) <= per_tick + 1e-9
    assert_silent_after_end(rig)


def test_release_before_the_first_tick_moves_at_most_a_stop_from_rest() -> None:
    rig = _short_jog()
    rig.loop.end("m1", "released")
    rig.run_until_ended(limit=200)
    start = near_limit(2, +1, 5.0)
    assert all(abs(t[2] - start[2]) <= 0.01 for t in rig.targets)
    assert reason_of(rig.record) & {"released"}
    assert rig.host.faults == []


def test_an_end_for_another_motion_is_ignored_and_none_ends_the_active_one() -> None:
    rig = _short_jog()
    rig.run(4, heartbeat="m1")
    rig.loop.end("not-this-one", "released")
    rig.run(2, heartbeat="m1")
    assert rig.host.statuses == [(0, "m1", "running")]
    rig.loop.end(None, "halted")
    rig.run_until_ended()
    assert rig.record["end_reason"] == "halted"
    assert rig.host.faults == []


def test_the_record_holds_the_request_and_section_16_fields() -> None:
    rig = Rig()
    rig.jog(2, +1, fraction=0.25)
    rig.run(40, heartbeat="m1")  # well into the cruise
    rig.loop.end("m1", "released")
    rig.run_until_ended()
    record = rig.record
    assert record["kind"] == "joint_jog"
    assert record["speed_fraction"] == 0.25
    assert record["speed_deg_s"] == pytest.approx(0.25 * JOG_CAPS[2])
    # The arm model lags by tau = 0.1 s at cruise; lag_s is its 95th percentile.
    assert 0.07 <= record["lag_s"] <= 0.13
    assert record["end_reason"] == "released"
    for name in SECTION_16_FIELDS:
        assert isinstance(record[name], float), name


# -- (4) watchdog ----------------------------------------------------------------------------------


@pytest.mark.parametrize("age_ms", [0.0, 7.0, 25.0, 269.0, 270.0])
def test_without_heartbeats_the_stop_begins_on_the_first_tick_past_the_timeout(
    age_ms: float,
) -> None:
    rig = Rig()
    request = rig.jog(0, +1, age_ms=age_ms)
    rig.run(20)
    running = [e for e in rig.log if e.no < 20]
    first_stop = rig.host.statuses[1][0]
    assert rig.host.statuses[0] == (0, "m1", "running")
    assert rig.host.statuses[1][1:] == ("m1", "stopping")
    expected = next(e.no for e in running if e.now_ns - request.effective_ns > 300 * MS)
    assert first_stop == expected
    rig.run_until_ended()
    assert rig.record["end_reason"] == "heartbeat_lost"
    assert rig.host.faults == []  # no latch


@pytest.mark.parametrize("age_ms", [271.0, 300.0, 1000.0])
def test_a_start_older_than_the_timeout_at_its_first_tick_sends_nothing(age_ms: float) -> None:
    rig = Rig()
    rig.jog(0, +1, age_ms=age_ms)  # the first tick is one period later still
    rig.run(10)
    assert rig.sink.sent == []
    assert rig.record["end_reason"] == "heartbeat_lost"
    assert rig.host.faults == []
    assert all(s != "running" for _, _, s in rig.host.statuses)


def test_a_click_motion_needs_no_heartbeat() -> None:
    start = HOME
    rig = Rig()
    rig.plan(line_path(start, (6.0, -3.0, 2.0, 0.0, 0.0, 1.0), 6), fraction=0.25, hold=False)
    rig.run_until_ended(limit=400)
    assert rig.record["end_reason"] == "arrived"
    assert rig.log[end_tick(rig)].now_ns - rig.log[0].now_ns > 1_000 * MS
    assert rig.host.faults == []


def test_a_held_plan_stops_without_heartbeats() -> None:
    rig = Rig()
    rig.plan(line_path(HOME, (20.0, 0, 0, 0, 0, 0), 10), kind="goto_joint", hold=True)
    rig.run_until_ended(limit=400)
    assert rig.record["end_reason"] == "heartbeat_lost"


def _first_stop_tick(rig: Rig) -> int:
    return next(no for no, _, s in rig.host.statuses if s == "stopping")


def test_heartbeats_extend_by_their_effective_time_not_their_arrival() -> None:
    rig = Rig()
    request = rig.jog(0, +1)
    rig.run(5)
    # Delivered now, sent 120 ms ago: alive until (now - 120 ms) + 300 ms.
    rig.heartbeat("m1", age_ms=120.0)
    eff = rig.clock.now_ns - 120 * MS
    assert eff > request.effective_ns
    rig.run(20)
    expected = next(e.no for e in rig.log if e.now_ns - eff > 300 * MS)
    assert _first_stop_tick(rig) == expected


def test_heartbeats_older_than_the_start_extend_nothing() -> None:
    rig = Rig()
    rig.jog(0, +1)
    for _ in range(8):
        rig.step()
        rig.loop.heartbeat("m1", rig.log[0].now_ns - 200 * MS)  # a late burst of old ones
    rig.run(10)
    assert _first_stop_tick(rig) == 10  # 330 ms after the start; tick k is at (k + 1) * 30 ms


def test_heartbeats_out_of_order_keep_the_newest_effective_time() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(6)  # now = start + 180 ms
    newest = rig.clock.now_ns
    rig.loop.heartbeat("m1", newest)
    rig.loop.heartbeat("m1", newest - 150 * MS)  # an older one arrives after it
    rig.run(20)
    expected = next(e.no for e in rig.log if e.now_ns - newest > 300 * MS)
    assert _first_stop_tick(rig) == expected


def test_heartbeats_for_another_motion_extend_nothing() -> None:
    rig = Rig()
    rig.jog(0, +1, motion_id="mine")
    for _ in range(20):
        rig.loop.heartbeat("other", rig.clock.now_ns)
        rig.step()
    assert _first_stop_tick(rig) == 10


def test_a_heartbeat_after_the_stop_began_never_restarts_the_motion() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(12)
    assert rig.last_status() == "stopping"
    rig.run_until_ended(heartbeat="m1", limit=200)
    assert [s for _, _, s in rig.host.statuses] == ["running", "stopping", None]
    assert rig.record["end_reason"] == "heartbeat_lost"


def test_a_heartbeat_for_an_ended_motion_does_not_start_a_new_one() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run_until_ended(limit=200)
    count = len(rig.sink.sent)
    for _ in range(5):
        rig.heartbeat("m1")
        rig.step()
    assert len(rig.sink.sent) == count


@pytest.mark.parametrize("gap_ms", [100, 250])
def test_heartbeats_that_stop_end_the_motion_one_timeout_after_the_last(gap_ms: int) -> None:
    rig = Rig()
    rig.jog(0, +1)
    for _ in range(15):
        rig.heartbeat("m1")
        rig.step()
    last = rig.clock.now_ns
    # Heartbeats keep coming, but late: each one was sent gap_ms before it arrives.
    for _ in range(20):
        rig.step()
        if gap_ms < 300:
            rig.loop.heartbeat("m1", last)
    expected = next(e.no for e in rig.log if e.now_ns - last > 300 * MS)
    assert _first_stop_tick(rig) == expected


def test_heartbeat_timeout_is_the_configured_one() -> None:
    rig = Rig(heartbeat_timeout_ms=200.0)
    request = rig.jog(0, +1)
    rig.run(12)
    expected = next(e.no for e in rig.log if e.now_ns - request.effective_ns > 200 * MS)
    assert _first_stop_tick(rig) == expected


# -- (5) readiness gate ----------------------------------------------------------------------------


def _jog_for_positions() -> Rig:
    rig = Rig(q0=near_limit(2, -1, 5.0))
    rig.jog(2, -1, fraction=1.0)
    return rig


def _positions() -> dict[str, int]:
    """Ticks of one short jog released at tick 6: running, stopping, holding, last."""
    rig = _jog_for_positions()
    rig.run(6, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run_until_ended()
    targets = rig.targets
    holding = next(i for i in range(7, len(targets)) if targets[i] == targets[i - 1])
    return {"first": 0, "running": 3, "stopping": 7, "holding": holding + 1, "last": end_tick(rig)}


POSITIONS = _positions()
RELEASE_TICK = 6  # the jog of _run_with_change_at is released here; a later fault ends a stop


def _run_with_change_at(at: int, change: Any, *, ticks: int = 60) -> Rig:
    rig = _jog_for_positions()
    for k in range(ticks):
        if k == RELEASE_TICK:
            rig.loop.end("m1", "released")
        if k == at:
            change(rig)
        rig.heartbeat("m1")
        rig.step()
    return rig


@pytest.mark.parametrize("position", sorted(POSITIONS))
@pytest.mark.parametrize("row", sorted(HARD_FAILURES))
def test_a_hard_gate_failure_aborts_with_nothing_sent_on_that_tick_or_later(
    row: str, position: str
) -> None:
    at = POSITIONS[position]
    rig = _run_with_change_at(at, lambda r: r.set_gate(**HARD_FAILURES[row]))
    assert all(no < at for no, _ in rig.sends), (row, position, rig.sends[-2:])
    assert len(rig.host.records) == 1
    record = rig.record
    if end_tick(rig) < at:
        return  # the motion had already ended
    assert end_tick(rig) == at
    assert record["end_reason"] in (("fault",) if at <= RELEASE_TICK else ("fault", "released"))
    assert rig.last_status() is None
    if row in GATE_FAILED_ROWS:
        assert rig.fault_causes == ["gate_failed"]
        assert GATE_FAILED_ROWS[row] in rig.host.faults[0][2].values()
    assert len(rig.host.faults) <= 1


@pytest.mark.parametrize("row", sorted(HARD_FAILURES))
def test_after_a_hard_gate_failure_the_next_motion_runs(row: str) -> None:
    rig = _run_with_change_at(3, lambda r: r.set_gate(**HARD_FAILURES[row]), ticks=6)
    rig.set_gate()
    count = len(rig.sink.sent)
    rig.jog(0, +1, motion_id="m2")
    rig.run(5, heartbeat="m2")
    assert len(rig.sink.sent) == count + 5


def test_a_latched_stop_refuses_the_start_and_is_skipped_during_a_stream() -> None:
    rig = Rig()
    rig.set_gate(stop_latched=True)
    rig.jog(0, +1)
    rig.run(5, heartbeat="m1")
    assert rig.sink.sent == []
    assert rig.record["end_reason"] == "fault"
    # During a stream R8 is not checked: the Stop ends a stream through end().
    rig2 = Rig()
    rig2.jog(0, +1)
    rig2.run(3, heartbeat="m1")
    rig2.set_gate(stop_latched=True)
    rig2.run(3, heartbeat="m1")
    assert len(rig2.sink.sent) == 6


@pytest.mark.parametrize("position", ["first", "running", "stopping", "holding"])
def test_a_missing_sample_is_a_hard_stale_feedback(position: str) -> None:
    at = POSITIONS[position]

    def lose(r: Rig) -> None:
        r.sample_missing = True

    rig = _run_with_change_at(at, lose)
    assert all(no < at for no, _ in rig.sends)
    assert end_tick(rig) == at
    assert rig.record["end_reason"] in (("fault",) if at <= RELEASE_TICK else ("fault", "released"))
    assert rig.fault_causes == ["stale_feedback"]


def test_stale_feedback_stops_guarded_against_the_last_fresh_position_and_times_out() -> None:
    rig = Rig(settle_timeout_s=0.5)
    rig.jog(0, +1, fraction=1.0)
    rig.run(15, heartbeat="m1")
    last_fresh = rig.log[-1].sample.q_actual_deg
    rig.set_gate(fresh=False)
    rig.measured_offset[0] = 50.0  # the stale view's numbers are not to be trusted
    rig.run_until_ended(heartbeat="m1", limit=200)
    assert rig.fault_causes[0] == "stale_feedback"
    assert rig.record["end_reason"] == "fault"
    pl = jog_limits(0, +1, HOME, fraction=1.0)[1]
    window = guard_window_deg(pl.v_lim_deg_s, Thresholds())
    stale_sends = [q for no, q in rig.sends if no >= 15]
    assert stale_sends, "the planned stop sent nothing"
    for q in stale_sends:
        for j in range(6):
            assert abs(q[j] - last_fresh[j]) <= window[j] + 1e-9
    statuses = [s for _, _, s in rig.host.statuses]
    assert statuses == ["running", "stopping", None]
    # It cannot settle on stale data: it ends at settle_timeout_s after the stop came to rest.
    targets = rig.targets
    rest = next(i for i in range(16, len(targets)) if targets[i] == targets[i - 1]) - 1
    held_s = (end_tick(rig) - rest) * PERIOD_S
    assert 0.5 - 2 * PERIOD_S <= held_s <= 0.5 + 2 * PERIOD_S


def test_stale_feedback_at_the_first_tick_is_handled_like_mid_stream() -> None:
    rig = Rig(settle_timeout_s=0.5)
    rig.set_gate(fresh=False)
    rig.jog(0, +1)
    rig.run(40, heartbeat="m1")
    assert rig.fault_causes[:1] == ["stale_feedback"]
    assert all(abs(q[0] - HOME[0]) <= START_TOL_DEG for q in rig.targets)
    assert len(rig.host.records) == 1


# Ruling 202(a), motion.md 7 "Order of judgement", I12: R10 (drag) is judged before R9 (fresh).


def test_a_stale_view_in_drag_mode_aborts_a_running_jog_with_drag_and_sends_nothing() -> None:
    """Proven by breaking the product: with R9 (fresh) judged before R10 (drag) in ``check_gate``,
    the old order, this fails: the stale view in drag mode is the soft ``stale_feedback`` and the
    planned stop's target is sent on that tick."""
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    rig.run(10, heartbeat="m1")
    assert len(rig.sink.sent) == 10
    assert rig.last_status() == "running"
    at = rig.tick_no + 1
    rig.set_gate(fresh=False, drag_status=1)  # robot_mode 7: a streaming mode
    rig.run(10, heartbeat="m1")
    assert all(no < at for no, _ in rig.sends), rig.sends[-2:]
    assert end_tick(rig) == at
    assert rig.record["end_reason"] == "fault"
    assert rig.last_status() is None
    assert [(cause, detail["failure"]) for _, cause, detail in rig.host.faults] == [
        ("gate_failed", "drag")
    ]


def test_a_stale_view_in_drag_mode_refuses_a_streams_first_tick_with_drag() -> None:
    rig = Rig()
    rig.set_gate(fresh=False, drag_status=1)
    rig.jog(0, +1)
    rig.run(10, heartbeat="m1")
    assert rig.sink.sent == []
    assert rig.record["end_reason"] == "fault"
    assert [(cause, detail["failure"]) for _, cause, detail in rig.host.faults] == [
        ("gate_failed", "drag")
    ]


def test_the_control_a_stale_view_without_drag_is_still_the_soft_planned_stop() -> None:
    """The control beside the two above: ``drag_status`` 0 keeps the soft ``stale_feedback``,
    and the planned stop's target is sent on that same tick (motion.md 7)."""
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    rig.run(10, heartbeat="m1")
    rig.set_gate(fresh=False, drag_status=0)
    entry = rig.step()
    assert len(entry.sent) == 1
    assert (None, "stopping") not in entry.statuses
    assert ("m1", "stopping") in entry.statuses
    assert rig.fault_causes == ["stale_feedback"]
    assert rig.host.records == []


# -- (6) guard -------------------------------------------------------------------------------------


@pytest.mark.parametrize("jump_at", [1, 2, 5, 12])
def test_a_generator_jump_is_not_sent_and_raises_guard_violation_step(
    jump_at: int,
) -> None:
    """Ruling 91 (replaces the clamp of motion.md 8.2 for a jump): the generator jumps to the far
    end of a 30 deg path. The guard's window would allow a clamped target, but that target is
    farther than the step bound from the previous one, so nothing is sent on that tick: the
    stream ends with ``guard_violation``, detail ``step``, the limit and the excess, and nothing
    is ever sent again. The robot's joint speed cap here is the built-in 36 deg/s
    (``Thresholds()``), so the bound is 36 x 0.030 x 1.05 = 1.134 deg."""
    profiles: list[JumpingProfile] = []

    def factory(length: float, limits: PathLimits) -> JumpingProfile:
        profiles.append(JumpingProfile(length, limits, at=jump_at))
        return profiles[-1]

    rig = Rig(profile_factory=factory)  # type: ignore[arg-type]
    path = line_path(HOME, (30.0, 0, 0, 0, 0, 0), 15)
    rig.plan(path, fraction=0.5)
    rig.run_until_ended(limit=300)
    assert profiles
    assert profiles[0].jumped
    pl = path_limits(
        path_metrics(path, tool_travel_mm=(0.0,) * 15),
        speed_fraction=0.5,
        joint_caps_deg_s=(18.0,) * 6,
        tool_cap_mm_s=250.0,
        factor=PLAN_SPEED_FACTOR,
    )
    window = guard_window_deg(pl.v_lim_deg_s, Thresholds())
    bound = 36.0 * PERIOD_S * 1.05
    first_bound = START_TOL_DEG + bound  # BOARD.md ruling 112(a)
    jump_tick = jump_at - 1
    # Nothing on the jump tick, nothing after it; every target before it within the bound.
    assert rig.log[jump_tick].sent == []
    assert all(no < jump_tick for no, _ in rig.sends), rig.sends
    previous = rig.log[0].sample.q_actual_deg  # the anchor
    for i, (_, target) in enumerate(rig.sends):
        limit = first_bound if i == 0 else bound
        assert max(abs(a - b) for a, b in zip(target, previous, strict=True)) <= limit + 1e-9
        previous = target
    # The step the guard refused is the window-clamped target's step from the previous target.
    measured = rig.log[jump_tick].sample.q_actual_deg
    prev_sent = rig.sends[-1][1] if rig.sends else rig.log[0].sample.q_actual_deg
    limit = first_bound if not rig.sends else bound
    refused_step = measured[0] + window[0] - prev_sent[0]
    assert refused_step > limit, "precondition: the clamped target is beyond the step bound"
    problems = check_invariants(rig.log, limits=LIMITS, windows={e.no: window for e in rig.log})
    assert problems == []
    assert rig.fault_causes == ["guard_violation"]
    tick, _, detail = rig.host.faults[0]
    assert tick == jump_tick
    assert detail["reason"] == "step", detail
    assert detail["joint"] == 1, detail
    assert detail["step_limit_deg"] == pytest.approx(limit, abs=1e-12)
    assert detail["excess_deg"] == pytest.approx(refused_step - limit, abs=1e-6)
    assert rig.record["end_reason"] == "fault"
    assert rig.record["fault"] == "guard_violation"


def test_a_guard_abort_stops_with_the_guard_fault_and_sends_nothing() -> None:
    # Ruling 41: joint 2 is inside its soft range near the top; it is then measured 5 deg past
    # the soft limit, farther than its 2 deg window: nothing is both in the window and allowed.
    q0 = list(HOME)
    q0[1] = LIMITS.soft_upper(1) - 0.5
    rig = Rig(q0=q0)
    rig.jog(0, -1)
    rig.run(5, heartbeat="m1")
    rig.arm.q[1] = LIMITS.soft_upper(1) + 5.0
    rig.run(10, heartbeat="m1")
    assert all(no < 5 for no, _ in rig.sends)
    assert rig.fault_causes == ["guard_violation"]
    assert end_tick(rig) == 5
    assert rig.record["end_reason"] == "fault"


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_measured_angle_that_is_not_finite_aborts_with_the_guard_fault(bad: float) -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(5, heartbeat="m1")
    rig.measured_offset[4] = bad
    rig.run(5, heartbeat="m1")
    assert all(no < 5 for no, _ in rig.sends)
    assert len(rig.host.faults) == 1
    assert rig.record["end_reason"] == "fault"


# -- (7) monitors ----------------------------------------------------------------------------------


@pytest.mark.parametrize("fraction", [0.05, 0.25, 0.5, 1.0])
@pytest.mark.parametrize("joint", [0, 2])
def test_an_arm_that_does_not_move_stalls_or_trips_tracking_within_one_second(
    joint: int, fraction: float
) -> None:
    rig = Rig()
    rig.arm.frozen = True
    rig.jog(joint, +1, fraction=fraction)
    rig.run(40, heartbeat="m1")
    assert rig.host.faults, "no monitor fired"
    tick, cause, _ = rig.host.faults[0]
    assert cause in ("stalled", "tracking_error")
    assert (tick + 1) * PERIOD_S <= 1.0 + 1e-9
    assert all(no <= tick + 1 or rig.last_status() != "running" for no, _ in rig.sends)


def decimal_lag_ticks(track_lag_s: float) -> int:
    """``L = ceil(track_lag_s / TICK_PERIOD_S)`` (motion.md 10) on the decimal values the numbers
    are written as, so that 0.27 s is exactly 9 ticks of 0.030 s."""
    return math.ceil(Fraction(repr(track_lag_s)) / Fraction("0.030"))


@pytest.mark.parametrize(
    ("track_lag_s", "ticks"),
    [(0.03, 1), (0.05, 2), (0.20, 7), (0.21, 7), (0.27, 9), (0.39, 13), (0.40, 14)],
)
def test_the_stall_lag_is_the_tracking_lag_in_ticks_rounded_up(
    track_lag_s: float, ticks: int
) -> None:
    """Ruling 125(a): ``L = ceil(track_lag_s / TICK_PERIOD_S)``, robust to floating point: in
    doubles 0.27 / 0.03 is 9.000000000000002 and 0.39 / 0.03 is 13.000000000000002, where a plain
    ``ceil`` gives 10 and 14; 0.21 s is 7 ticks exactly; 0.40 s is 13.3 ticks, so 14."""
    assert math.ceil(0.27 / 0.03) == 10, "precondition: the floating-point trap is real"
    assert decimal_lag_ticks(track_lag_s) == ticks
    assert stall_lag_ticks(track_lag_s) == ticks


@settings(max_examples=400)
@given(st.floats(0.05, 0.40))
def test_the_stall_lag_covers_the_tracking_lag_by_less_than_one_tick(track_lag_s: float) -> None:
    """Over the allowed range of ``track_lag_s`` (0.05 to 0.40 s): ``L`` ticks cover the lag (to
    within 1e-12 s, the floating-point allowance) and ``L - 1`` ticks do not."""
    lag = stall_lag_ticks(track_lag_s)
    assert lag * PERIOD_S >= track_lag_s - 1e-12
    assert (lag - 1) * PERIOD_S < track_lag_s


@given(st.integers(50, 400))
def test_the_stall_lag_of_every_whole_millisecond_lag_is_the_decimal_ceiling(ms_: int) -> None:
    assert stall_lag_ticks(ms_ / 1000) == math.ceil(Fraction(ms_, 30))


@pytest.mark.parametrize("track_lag_s", [0.05, 0.20, 0.27, 0.39, 0.40])
def test_the_loop_gives_the_stall_monitor_the_lag_of_its_own_thresholds(
    track_lag_s: float,
) -> None:
    """A loop built with these thresholds, a frozen follower jogged at about 1 deg/s (so the
    tracking monitor, ``1.0 + track_lag x v`` deg, is far from tripping): the stall monitor's
    first decision is update ``W = 20 + L`` of the stream (the oldest 20 changes then hold
    0.5 deg or more of command), so ``stalled`` comes exactly ``20 + L`` ticks after the first
    tick, with ``L`` from these thresholds (2, 7, 9, 13, 14). Proven by breaking the product: the
    loop building the monitor without ``L`` (the default 7), or ``L`` taken as the floor or as a
    plain ``ceil`` of the quotient, each fails here."""
    thresholds = Thresholds(
        track_lag_s=track_lag_s,
        guard_lag_s=max(0.30, track_lag_s + 0.05),
        joint_speed_cap_deg_s=18.0,
    )
    rig = Rig(thresholds=thresholds)
    rig.arm.frozen = True
    rig.jog(0, +1, fraction=1.0 / JOG_CAPS[0])
    rig.run(20 + 14 + 5, heartbeat="m1")
    first_tick = rig.sends[0][0]
    assert rig.host.faults, "nothing reported"
    tick, cause, detail = rig.host.faults[0]
    assert (cause, detail.get("joint")) == ("stalled", 1)
    assert tick - first_tick == 20 + decimal_lag_ticks(track_lag_s)


def test_a_still_joint_drifting_by_1_5_deg_trips_tracking_within_three_ticks() -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.25)
    rig.run(10, heartbeat="m1")
    rig.measured_offset[3] = 1.5
    rig.run(6, heartbeat="m1")
    assert rig.fault_causes[:1] == ["tracking_error"]
    assert 12 <= rig.host.faults[0][0] <= 13  # three fresh ticks: 10, 11, 12


def test_a_still_joint_drifting_by_0_5_deg_trips_nothing() -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.25)
    rig.run(10, heartbeat="m1")
    rig.measured_offset[3] = 0.5
    rig.run(30, heartbeat="m1")
    assert rig.host.faults == []


@pytest.mark.parametrize(("factor", "faults"), [(1.3, True), (1.1, False)])
def test_tool_positions_above_the_cap_give_tool_speed_after_two_ticks(
    factor: float, faults: bool
) -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.05, tool_cap=200.0)
    rig.run(10, heartbeat="m1")
    start = rig.tick_no
    per_tick_mm = factor * 200.0 * PERIOD_S
    rig.tool_xyz = lambda r: (300.0 + per_tick_mm * (r.tick_no - start), 0.0, 400.0)
    rig.run(20, heartbeat="m1")
    if not faults:
        assert rig.host.faults == []
        return
    assert rig.fault_causes[:1] == ["tool_speed"]
    # The first moving tick counts once, the second faults (reported then or at the next tick).
    assert start + 2 <= rig.host.faults[0][0] <= start + 3


def test_the_tool_speed_limit_is_the_configured_cap_not_the_cap_times_the_slider() -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.05, tool_cap=200.0)
    rig.run(10, heartbeat="m1")
    start = rig.tick_no
    per_tick_mm = 1.15 * 200.0 * PERIOD_S  # far above 0.05 * cap, below 1.2 * cap
    rig.tool_xyz = lambda r: (300.0 + per_tick_mm * (r.tick_no - start), 0.0, 400.0)
    rig.run(20, heartbeat="m1")
    assert rig.host.faults == []


# -- (8) faults from the sink and the clock --------------------------------------------------------


def _closed() -> ConnectionClosed:
    return ConnectionClosed("closed", host="127.0.0.1", port=30003, sent=True)


@pytest.mark.parametrize("position", sorted(POSITIONS))
@pytest.mark.parametrize("where", ["send", "drain", "partial_send", "malformed"])
def test_a_lost_motion_link_gives_motion_link_lost_and_no_further_send(
    where: str, position: str
) -> None:
    at = POSITIONS[position]

    def fail(r: Rig) -> None:
        if where == "send":
            r.sink.raise_on_send = ConnectionClosed("x", host="h", port=1, sent=False)
        elif where == "partial_send":
            r.sink.raise_on_send = _closed()  # ruling 33: part of a command went out
        elif where == "drain":
            r.sink.raise_on_drain = _closed()
        else:
            r.sink.raise_on_drain = MalformedReply("bad", text="x")
        r.sink.connected = False if where != "malformed" else r.sink.connected

    rig = _run_with_change_at(at, fail)
    if end_tick(rig) < at:
        return
    sent_on_failing_tick = 1 if where in ("drain", "malformed") else 0
    assert all(no < at + sent_on_failing_tick for no, _ in rig.sends)
    assert rig.sink.sends_after_close <= (1 if where in ("send", "partial_send") else 0)
    assert rig.record["end_reason"] in (("fault",) if at <= RELEASE_TICK else ("fault", "released"))
    assert len(rig.host.faults) == 1
    if where != "malformed":
        assert rig.fault_causes == ["motion_link_lost"]


@pytest.mark.parametrize("error_id", [-1, -2, 1])
def test_an_error_reply_gives_servoj_rejected_and_a_planned_stop(error_id: int) -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    rig.run(10, heartbeat="m1")
    rig.sink.replies.append(make_reply(error_id))
    rig.run(4, heartbeat="m1")
    assert rig.fault_causes == ["servoj_rejected"]
    fault_tick = rig.host.faults[0][0]
    assert fault_tick == 10
    assert ("m1", "stopping") in [(m, s) for _, m, s in rig.host.statuses]
    stop_tick = _first_stop_tick(rig)
    assert stop_tick == 11  # takes effect at step 3 of the next tick
    rig.run_until_ended(heartbeat="m1", limit=200)
    path, pl = jog_limits(0, +1, HOME, fraction=1.0)
    want = reference(path, pl, len(rig.targets), stop_at=11)
    n = next(i for i in range(12, len(want)) if want[i] == want[i - 1])
    assert_series(rig.targets[:n], want[:n])
    assert rig.record["end_reason"] == "fault"
    assert len(rig.host.faults) == 1  # once per motion


def test_ok_replies_are_counted_and_change_nothing() -> None:
    rig = Rig()
    rig.jog(0, +1)
    for _ in range(10):
        rig.sink.replies.append(make_reply(0))
        rig.heartbeat("m1")
        rig.step()
    assert rig.host.faults == []
    assert rig.last_status() == "running"


def test_a_not_tcp_mode_reply_is_rejected() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(3, heartbeat="m1")
    rig.sink.replies.append(make_reply(-1, "Control Mode Is Not Tcp"))
    rig.run(3, heartbeat="m1")
    assert rig.fault_causes == ["servoj_rejected"]


@pytest.mark.parametrize("gap_ms", [160, 200, 1000])
def test_a_clock_jump_gives_loop_stalled_and_a_frozen_profile(gap_ms: int) -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    rig.run(10, heartbeat="m1")
    rig.heartbeat("m1")
    rig.step(dt_ns=gap_ms * MS, skipped=gap_ms // 30)
    rig.run(40, heartbeat="m1")
    assert rig.fault_causes[:1] == ["loop_stalled"]
    assert rig.host.faults[0][0] == 10
    # Frozen at its present position: from the stall on, the target never moves again.
    before = [q for no, q in rig.sends if no < 10]
    after = [q for no, q in rig.sends if no >= 10]
    assert after
    assert all(q == before[-1] for q in after)
    assert rig.record["end_reason"] == "fault"


@pytest.mark.parametrize("gap_ms", [60, 120, 140])
def test_gaps_up_to_the_limit_are_not_a_stall(gap_ms: int) -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    for _ in range(10):
        rig.heartbeat("m1")
        rig.step(dt_ns=gap_ms * MS, skipped=gap_ms // 31)
    assert rig.host.faults == []


# -- ruling 50: the loop bounds its own stopping ---------------------------------------------------


class NeverStops:
    """A profile whose planned stop never finishes: it creeps on at a constant small speed."""

    def __init__(self, length: float, limits: PathLimits) -> None:
        self.inner = PathProfile(length, limits)
        self._stopping = False
        self.s = 0.0
        self.length = length

    def step(self) -> Any:
        if not self._stopping:
            state = self.inner.step()
            self.s = state.s
            return state
        self.s = min(self.length, self.s + 1e-4)
        return ProfileState(s=self.s, v=1e-4 / PERIOD_S, a=0.0, finished=False)

    def begin_stop(self) -> None:
        self._stopping = True

    def freeze(self) -> None:
        self.inner.freeze()

    @property
    def stopping(self) -> bool:
        return self._stopping

    @property
    def error(self) -> str | None:
        return None


def _overrun_rig() -> Rig:
    rig = Rig(profile_factory=NeverStops)  # type: ignore[arg-type]
    rig.jog(0, +1, fraction=0.25)
    rig.run(5, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.step()  # tick 5: the stop begins
    assert rig.last_status() == "stopping"
    return rig


@pytest.mark.parametrize(("step_ms", "skipped"), [(30, 0), (60, 1), (120, 3), (140, 4), (29, 0)])
def test_a_planned_stop_that_overruns_ends_with_stop_overrun(step_ms: int, skipped: int) -> None:
    rig = _overrun_rig()
    began = rig.log[5].now_ns
    for _ in range(int(2.0 / (step_ms / 1000)) + 3):
        rig.step(dt_ns=step_ms * MS, skipped=skipped)
    limit_ns = int(STOP_PLANNED_TIMEOUT_S * 1e9)
    for entry in rig.log[6:]:
        if entry.now_ns - began <= limit_ns:
            assert entry.sent, f"silent at {(entry.now_ns - began) / 1e6} ms, inside the bound"
        else:
            assert not entry.sent, f"sent at {(entry.now_ns - began) / 1e6} ms, past the bound"
    assert rig.fault_causes == ["stop_overrun"]
    over = next(e.no for e in rig.log if e.now_ns - began > limit_ns)
    assert rig.host.faults[0][0] == over
    assert end_tick(rig) == over
    assert rig.record["end_reason"] in ("fault", "released")  # see the module docstring


@pytest.mark.parametrize(("offset_ms", "sends"), [(-1, True), (1, False)])
def test_the_stop_bound_just_inside_and_just_past_1_5_s(offset_ms: int, sends: bool) -> None:
    rig = _overrun_rig()
    began = rig.log[5].now_ns
    # Ticks of 125 ms up to 1.375 s, then one landing 1 ms inside or past 1.5 s.
    for _ in range(11):
        rig.step(dt_ns=125 * MS, skipped=3)
    target = began + int(1.5e9) + offset_ms * MS
    entry = rig.step(dt_ns=target - rig.clock.now_ns, skipped=3)
    assert bool(entry.sent) is sends
    assert (rig.fault_causes == ["stop_overrun"]) is (not sends)


# -- (9) abort, no stream, never raises, no I/O ----------------------------------------------------


@pytest.mark.parametrize("position", sorted(POSITIONS))
def test_after_abort_nothing_is_sent(position: str) -> None:
    at = POSITIONS[position]
    rig = _run_with_change_at(at, lambda r: r.loop.abort())
    assert all(no < at for no, _ in rig.sends)
    assert len(rig.host.records) == 1
    if end_tick(rig) == at:
        assert rig.record["end_reason"] in ("fault", "released")
        assert rig.host.faults == []  # a session reset adds no latch
    assert rig.last_status() is None


def test_abort_with_no_stream_and_then_a_new_motion() -> None:
    rig = Rig()
    rig.loop.abort()
    rig.run(3)
    assert rig.sink.sent == []
    rig.jog(0, +1)
    rig.run(3, heartbeat="m1")
    assert len(rig.sink.sent) == 3


def test_abort_posted_with_the_start_sends_nothing() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.loop.abort()
    rig.run(5, heartbeat="m1")
    assert rig.sink.sent == []


@pytest.mark.parametrize(
    "breakage",
    ["sample_raises", "send_raises", "drain_raises", "profile_raises", "fault_raises"],
)
def test_tick_never_raises_and_an_unexpected_error_ends_the_stream_with_nothing_sent(
    breakage: str,
) -> None:
    # Ruling 51: an unexpected error inside a tick ends the stream with nothing sent.
    def bad_factory(length: float, limits: PathLimits) -> PathProfile:  # noqa: ARG001
        raise RuntimeError("profile factory broke")

    def raising(*args: Any) -> None:  # noqa: ARG001
        raise RuntimeError("host broke")

    rig = Rig(profile_factory=bad_factory if breakage == "profile_raises" else None)  # type: ignore[arg-type]
    rig.jog(0, +1)
    at = 0 if breakage == "profile_raises" else 4
    for k in range(12):
        if k == at:
            if breakage == "sample_raises":
                rig.sample_raises = RuntimeError("host broke")
            elif breakage == "send_raises":
                rig.sink.raise_on_send = SinkFault("boom")
            elif breakage == "drain_raises":
                rig.sink.raise_on_drain = ZeroDivisionError()
            elif breakage == "fault_raises":
                rig.host.fault = raising  # type: ignore[method-assign]
                rig.measured_offset[3] = 1.5  # a tracking fault, reported 2 ticks later
        rig.heartbeat("m1")
        rig.step()  # must not raise
    last_allowed = {"drain_raises": at, "fault_raises": at + 3}.get(breakage, at - 1)
    assert all(no <= last_allowed for no, _ in rig.sends), (breakage, rig.sends[-2:])
    assert rig.last_status() is None or breakage == "profile_raises"


@pytest.mark.parametrize("status", ["running", "stopping"])
def test_a_host_that_raises_on_a_status_change_ends_the_stream(status: str) -> None:
    # Ruling 51 for an error raised by the host's stream_status (step 9). The send of that tick
    # has happened; nothing may follow it.
    rig = Rig()
    original = rig.host.stream_status

    def raising(motion_id: str | None, value: str | None) -> None:
        original(motion_id, value)
        if value == status:
            raise RuntimeError("status broke")

    rig.host.stream_status = raising  # type: ignore[method-assign]
    rig.jog(0, +1)
    rig.run(4, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run(20, heartbeat="m1")
    at = next(no for no, _, s in rig.host.statuses if s == status)
    assert all(no <= at for no, _ in rig.sends), (status, at, rig.sends[-1][0])


def test_a_host_that_raises_on_motion_ended_leaves_the_loop_usable() -> None:
    rig = Rig()

    def raising(record: Any) -> None:  # noqa: ARG001
        raise RuntimeError("record broke")

    rig.host.motion_ended = raising  # type: ignore[method-assign]
    rig.jog(0, +1)
    rig.run(4, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run(40)
    count = len(rig.sink.sent)
    rig.run(5)
    assert len(rig.sink.sent) == count
    rig.jog(1, +1, motion_id="m2")
    rig.run(3, heartbeat="m2")
    assert len(rig.sink.sent) == count + 3


def test_tick_does_no_file_logging_json_dns_or_blocking_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=1.0)
    rig.run(3, heartbeat="m1")
    rig.loop.tick_ring()  # copies are made outside ticks
    calls: list[str] = []

    ticking = threading.get_ident()

    def forbid(name: str, real: Any) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            # Only the thread that runs the ticks is judged: another thread of the test process
            # (the harness's own watchers) may sleep or wait whenever it likes.
            if threading.get_ident() != ticking:
                return real(*args, **kwargs)
            calls.append(name)
            raise AssertionError(f"{name} called inside tick")

        return call

    for target, attr in [
        (builtins, "open"),
        (io, "open"),
        (os, "open"),
        (time, "sleep"),
        (json, "dumps"),
        (json, "dump"),
        (socket, "getaddrinfo"),
        (socket, "create_connection"),
        (logging.Handler, "handle"),
        (logging.Handler, "emit"),
        (logging.StreamHandler, "emit"),
        (logging.FileHandler, "emit"),
        (threading.Event, "wait"),
        (threading.Condition, "wait"),
    ]:
        name = f"{getattr(target, '__name__', target)}.{attr}"
        monkeypatch.setattr(target, attr, forbid(name, getattr(target, attr)))
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.DEBUG)
    # A whole motion, with a fault and its stop, a second motion and an abort.
    rig.run(10, heartbeat="m1")
    rig.sink.replies.append(make_reply(-1))
    rig.run_until_ended(heartbeat="m1", limit=200)
    rig.jog(0, -1, motion_id="m2")
    rig.run(3, heartbeat="m2")
    rig.measured_offset[2] = 1.5
    rig.run(5, heartbeat="m2")
    rig.loop.abort()
    rig.run(3)
    monkeypatch.undo()
    assert calls == []
    assert len(rig.host.records) == 2


# -- ruling 51 -------------------------------------------------------------------------------------


def test_a_second_start_while_a_motion_is_active_is_refused_with_motion_active() -> None:
    rig = Rig()
    rig.jog(0, +1, motion_id="first")
    rig.run(5, heartbeat="first")
    rig.jog(1, +1, motion_id="second")
    rig.run(5, heartbeat="first")
    assert len(rig.host.records) == 1
    record = rig.host.records[0][1]
    assert "motion_active" in reason_of(record)
    assert record.get("motion_id", "second") == "second"
    # The first goes on, moving only its own joint.
    assert len(rig.sink.sent) == 10
    assert all(q[1] == HOME[1] for q in rig.targets)
    assert rig.host.faults == []


def test_a_start_while_the_previous_stream_is_still_holding_is_refused() -> None:
    rig = Rig()
    rig.jog(0, +1, motion_id="first", fraction=1.0)
    rig.run(10, heartbeat="first")
    rig.loop.end("first", "released")
    rig.run(10)
    assert rig.host.records == []  # still stopping or holding
    rig.jog(1, +1, motion_id="second")
    rig.run_until_ended(limit=100, motion=2)
    reasons = [reason_of(r) for _, r in rig.host.records]
    assert any("motion_active" in r for r in reasons)
    assert all(q[1] == HOME[1] for q in rig.targets)


@pytest.mark.parametrize(
    ("offset", "runs"), [(0.04, True), (-0.04, True), (0.25, False), (-3.0, False)]
)
def test_a_plan_runs_only_from_within_start_tol_of_the_measured_position(
    offset: float, runs: bool
) -> None:
    rig = Rig()
    start = list(HOME)
    start[4] += offset
    rig.plan(line_path(start, (0.0, 4.0, 0, 0, 0, 0), 4))
    rig.run(3)
    if runs:
        assert len(rig.sink.sent) == 3
        assert all(abs(rig.targets[0][j] - HOME[j]) <= START_TOL_DEG for j in range(6))
    else:
        assert rig.sink.sent == []
        assert "arm_moved" in reason_of(rig.record)


@pytest.mark.parametrize(("age_ms", "runs"), [(240.0, True), (290.0, False)])
def test_the_start_age_rule_applies_to_click_motions(age_ms: float, runs: bool) -> None:
    rig = Rig()
    rig.plan(line_path(HOME, (3.0, 0, 0, 0, 0, 0), 4), age_ms=age_ms, hold=False)
    rig.run(3)
    assert bool(rig.sink.sent) is runs
    if not runs:
        assert rig.record["end_reason"] == "heartbeat_lost"


def test_a_planned_path_runs_to_its_last_sample_with_the_plan_factor() -> None:
    path = line_path(HOME, (6.0, -4.0, 3.0, 2.0, -1.0, 5.0), 6)
    rig = Rig()
    rig.plan(path, fraction=0.5, cap=18.0)
    rig.run_until_ended(limit=400)
    assert rig.record["end_reason"] == "arrived"
    assert rig.targets[-1] == path.samples[-1]
    pl = path_limits(
        path_metrics(path, tool_travel_mm=(0.0,) * 6),
        speed_fraction=0.5,
        joint_caps_deg_s=(18.0,) * 6,
        tool_cap_mm_s=250.0,
        factor=PLAN_SPEED_FACTOR,
    )
    n = len(rig.targets)
    want = reference(path, pl, n)
    moving = next(i for i in range(1, n) if want[i] == want[i - 1])
    assert_series(rig.targets[:moving], want[:moving])


def test_a_path_that_needs_no_motion_ends_at_once_with_arrived() -> None:
    rig = Rig()
    rig.plan(JointPath(samples=(HOME, HOME)))
    rig.run(3)
    assert rig.sink.sent == []
    assert rig.record["end_reason"] == "arrived"


def test_joints_in_fault_details_are_numbered_from_one() -> None:
    rig = Rig()
    rig.jog(0, +1, fraction=0.25)
    rig.run(10, heartbeat="m1")
    rig.measured_offset[5] = 1.5  # joint 6
    rig.run(5, heartbeat="m1")
    detail = rig.host.faults[0][2]
    assert detail.get("joint") == 6


# -- (10) cost and memory --------------------------------------------------------------------------


def _long_jog() -> Rig:
    limits = JointLimits(lower_deg=(-360.0,) * 6, upper_deg=(360.0,) * 6, margin_deg=2.0)
    q0 = list(HOME)
    q0[2] = -340.0
    rig = Rig(q0=q0, limits=limits)
    rig.jog(2, +1, fraction=0.05, caps=(18.0,) * 6)
    return rig


@pytest.mark.serial  # a: under 1 ms a tick at the median
def test_ten_thousand_ticks_cost_under_a_millisecond_each_at_the_median() -> None:
    rig = _long_jog()
    durations = []
    for _ in range(10_000):
        rig.heartbeat("m1")
        rig.tick_no += 1
        rig.clock.now_ns += PERIOD_NS
        rig.arm.advance(PERIOD_S)
        rig.seq += 1
        rig.timestamp_ms += 30
        rig.current_sample = LoopSample(
            packet_seq=rig.seq,
            t_rx_ns=rig.clock.now_ns,
            timestamp_ms=rig.timestamp_ms,
            q_actual_deg=tuple(rig.arm.q),  # type: ignore[arg-type]
            tool_xyz_mm=(300.0, 0.0, 400.0),
            tcp_speed_reported=(0.0,) * 6,
            gate=GOOD_GATE,
        )
        tick = Tick(index=rig.tick_no, due_ns=rig.clock.now_ns, woke_ns=rig.clock.now_ns, skipped=0)
        before = len(rig.sink.sent)
        t0 = time.perf_counter_ns()
        rig.loop.tick(tick)
        durations.append(time.perf_counter_ns() - t0)
        if len(rig.sink.sent) > before:
            rig.arm.target = parse_servoj(rig.sink.sent[-1][1])
    assert rig.host.records == []
    assert len(rig.sink.sent) == 10_000
    assert statistics.median(durations) < 1_000_000


def test_ten_thousand_ticks_do_not_grow_memory() -> None:
    rig = _long_jog()
    rig.step()  # the first tick builds the stream
    rig.sink.sent.clear()
    for _ in range(3000):
        rig.heartbeat("m1")
        rig.step()
    rig.log.clear()
    rig.sink.sent.clear()
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.take_snapshot()
        for k in range(7000):
            rig.heartbeat("m1")
            rig.step()
            if k % 500 == 0:
                rig.log.clear()
                rig.sink.sent.clear()
        rig.log.clear()
        rig.sink.sent.clear()
        gc.collect()
        after = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()
    grown = sum(
        stat.size_diff
        for stat in after.compare_to(base, "filename")
        if "backend" in str(stat.traceback)
    )
    assert rig.host.records == []
    assert grown < 64 * 1024, grown
    assert len(rig.loop.tick_ring()) == TICK_RING_SIZE


def test_the_tick_ring_is_a_bounded_copy() -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(20, heartbeat="m1")
    ring = rig.loop.tick_ring()
    assert len(ring) == 20
    rig.run(5, heartbeat="m1")
    assert len(ring) == 20  # a copy, not a view
    stats = rig.loop.statistics()
    assert isinstance(stats, dict) or hasattr(stats, "keys")


# -- end reasons, and sink and clock faults at every position --------------------------------------


@pytest.mark.parametrize("reason", ["released", "connection_closed", "lock_lost", "halted", "stop"])
@pytest.mark.parametrize("motion_id", ["m1", None])
def test_every_planned_end_reason_is_recorded_without_a_fault(
    reason: str, motion_id: str | None
) -> None:
    rig = Rig()
    rig.jog(0, +1)
    rig.run(8, heartbeat="m1")
    rig.loop.end(motion_id, reason)
    rig.run_until_ended(heartbeat="m1")
    assert rig.record["end_reason"] == reason
    assert rig.host.faults == []  # the core latches a Stop itself; a planned end is no fault
    assert [s for _, _, s in rig.host.statuses] == ["running", "stopping", None]


@pytest.mark.parametrize("position", ["first", "running", "stopping", "holding"])
def test_an_error_reply_at_any_position_is_reported_once_and_never_restarts_motion(
    position: str,
) -> None:
    at = POSITIONS[position]
    rig = _run_with_change_at(at, lambda r: r.sink.replies.append(make_reply(-1)))
    assert rig.fault_causes == ["servoj_rejected"]
    assert rig.host.faults[0][0] == at
    statuses = [s for _, _, s in rig.host.statuses]
    assert statuses == ["running", "stopping", None]
    assert len(rig.host.records) == 1


@pytest.mark.parametrize("position", ["running", "stopping", "holding"])
def test_a_loop_stall_at_any_position_freezes_the_target_and_ends(position: str) -> None:
    at = POSITIONS[position]

    def stall(r: Rig) -> None:
        r.clock.now_ns += 200 * MS

    rig = _run_with_change_at(at, stall)
    assert rig.fault_causes == ["loop_stalled"]
    before = [q for no, q in rig.sends if no < at]
    after = [q for no, q in rig.sends if no >= at]
    assert all(q == before[-1] for q in after)
    assert len(rig.host.records) == 1
