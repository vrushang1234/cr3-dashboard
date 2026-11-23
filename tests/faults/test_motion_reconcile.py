"""BOARD.md ruling 89 (A8), as built by ruling 104(c): the supervisor reconciles the core's record
of a running motion with the motion loop.

If the core shows a motion and the loop has had no stream for two supervisor cycles in a row,
counted only once the motion was admitted at least two tick periods ago, the motion is ended
with fault ``internal``, Stop is latched as a fault (``ResetRobot()`` at once, the fence up), and
an ``error`` notice ``motion_state_mismatch`` is published. A late end report from the loop for
a motion the core already ended publishes nothing more.

These tests reach inside the core (BOARD.md ruling 112(d)): with a working core the loop always
reports the end of its stream, so the disagreement cannot be produced through the core's
commands, the API or the fake robot. The failure reproduced is the closest to a real one, a lost
end report: the core's two handlers of the loop's end report (``_on_stream_status`` with no
status, and ``_on_motion_ended``) are replaced by ones that drop it for one motion, and the
stream is then ended at the loop (``MotionLoop.abort``, the loop's own mailbox). Everything else
is the real core on the fake robot.

Real time against the supervisor's period: the serial pass.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from typing import Any, Literal

import pytest

from backend.core.state_machine import CommandKind
from tests.conftest import CoreFactory
from tests.motionrig import (
    SLACK_S,
    SUPERVISOR_S,
    TICK_S,
    MotionRig,
    enabled_rig,
    ms,
)

GRACE_S = 2 * TICK_S  # ruling 104(c): a cycle counts only from two tick periods after admission
CYCLES = 2  # ruling 89: two supervisor cycles in a row
RECONCILED_WITHIN_S = CYCLES * SUPERVISOR_S + SLACK_S


class LostEndReport:
    """The core's handlers of the loop's end report, replaced by ones that drop the report of
    one motion (and pass every other report on). Keeps the dropped record and when it came."""

    def __init__(self, rig: MotionRig, monkeypatch: pytest.MonkeyPatch, motion_id: str) -> None:
        core = rig.core
        self.motion_id = motion_id
        self.real_stream_status = core._on_stream_status
        self.real_motion_ended = core._on_motion_ended
        self.dropped_status = 0
        self.record: Mapping[str, Any] | None = None
        self.lost_ns: int | None = None
        self.lost = threading.Event()
        monkeypatch.setattr(core, "_on_stream_status", self.stream_status)
        monkeypatch.setattr(core, "_on_motion_ended", self.motion_ended)

    def stream_status(self, motion_id: str | None, status: Any) -> None:
        if status is None and self.record is None:
            # the end of whatever stream is active: the stream of the motion this test loses
            self.dropped_status += 1
            if self.lost_ns is None:
                self.lost_ns = time.perf_counter_ns()
            return
        self.real_stream_status(motion_id, status)

    def motion_ended(self, record: Mapping[str, Any]) -> None:
        if record.get("motion_id") == self.motion_id and self.record is None:
            if self.lost_ns is None:
                self.lost_ns = time.perf_counter_ns()
            self.record = dict(record)
            self.lost.set()
            return
        self.real_motion_ended(record)


def _ended_events(rig: MotionRig, motion_id: str) -> list[Any]:
    return [
        e
        for e in rig.events_of("motion")
        if e.data.get("motion_id") == motion_id and e.data.get("what") == "ended"
    ]


def _lose_a_jog(
    rig: MotionRig, monkeypatch: pytest.MonkeyPatch, when: Literal["streaming", "at_admission"]
) -> tuple[str, LostEndReport, int]:
    """Start a jog and end its stream at the loop with the end report lost. ``streaming``: the
    jog has moved the fake arm for a while first; ``at_admission``: the stream is ended at once,
    in the loop's mailbox right behind the start. Returns the motion id, the lost report, and the
    moment the core admitted the motion."""
    t0 = time.perf_counter_ns()
    motion_id = f"m-lost-{when}"
    lost: LostEndReport | None = None
    if when == "at_admission":
        lost = LostEndReport(rig, monkeypatch, motion_id)
    motion_id, result = rig.jog(1, 1, motion_id=motion_id)
    assert result.accepted, result
    admitted_ns = rig.core._motion_admitted_ns
    assert admitted_ns is not None
    assert admitted_ns >= t0
    loop = rig.core._loop
    assert loop is not None
    if when == "streaming":
        rig.wait_fake_moving(1, 3.0)
        time.sleep(0.2)
        assert loop.stream_active, "precondition: the loop streams the jog"
        lost = LostEndReport(rig, monkeypatch, motion_id)
    assert lost is not None
    loop.abort()
    assert lost.lost.wait(2.0), "precondition: the loop ended the stream and reported it"
    assert not loop.stream_active
    assert rig.snap().control.motion is not None, "precondition: the core still shows the motion"
    return motion_id, lost, admitted_ns


@pytest.mark.serial  # a: reconciled within RECONCILED_WITHIN_S of the grace's end
@pytest.mark.parametrize("when", ["streaming", "at_admission"])
def test_a_motion_the_loop_lost_without_telling_the_core_is_ended_as_internal(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Ruling 89 (A8) and 104(c). Reaches inside the core (ruling 112(d)): a lost end report
    cannot be produced through the core, the API or the fake robot, so the core's handlers of
    the report are replaced by ones that drop it."""
    rig = enabled_rig(core_factory)
    motion_id, lost, admitted_ns = _lose_a_jog(rig, monkeypatch, when)  # type: ignore[arg-type]
    try:
        end = rig.wait_motion_end(motion_id, 2.0)
    finally:
        rig.stop_heartbeats()
    assert lost.lost_ns is not None
    # when: within two supervisor cycles after the later of the grace and the loss
    grace_end_ns = admitted_ns + round(GRACE_S * 1e9)
    assert end.t_ns >= grace_end_ns, (
        f"reconciled {ms(end.t_ns - admitted_ns):.1f} ms after admission, inside the grace of "
        f"{GRACE_S * 1000:.0f} ms (ruling 104(c))"
    )
    late_ms = ms(end.t_ns - max(grace_end_ns, lost.lost_ns))
    assert late_ms <= RECONCILED_WITHIN_S * 1000, (
        f"reconciled {late_ms:.1f} ms after the stream was lost and the grace was over "
        f"(ruling 89: two supervisor cycles, bound {RECONCILED_WITHIN_S * 1000:.0f} ms)"
    )
    # the motion is ended in the core, with fault internal
    assert end.level == "warning"
    assert end.data["end_reason"] == "fault", end.data
    assert rig.snap().control.motion is None
    record = rig.record(motion_id)
    assert (record["end_reason"], record["fault"]) == ("fault", "internal"), record
    assert record["recorded_by"] == "core"
    # Stop latched as a fault: the reset rung at once, the fence up, no ServoJ after the reset
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == "internal", stop
    latched = rig.stop_event("latched", admitted_ns)
    assert latched is not None
    assert latched.data["cause"] == "internal", latched.data
    reset = rig.assert_reset_at_latch(latched)
    sink = rig.core._servo_sink
    assert sink is not None
    assert sink.fenced, "the fence is not up after the fault latch (ruling 83)"
    # the error notice
    notices = [
        e
        for e in rig.events_of("notice", admitted_ns)
        if e.data.get("code") == "motion_state_mismatch"
    ]
    assert len(notices) == 1, notices
    assert notices[0].level == "error"
    rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    rig.wait_fake_at_rest()
    rig.assert_no_servoj_after(reset)
    rig.assert_one_reset(admitted_ns)
    # a new jog is refused until Clear Stop ...
    refused = rig.submit(
        CommandKind.JOG_START,
        motion_id="m-refused",
        joint=1,
        direction=1,
        effective_ns=time.perf_counter_ns(),
        late=False,
    )
    assert (refused.accepted, refused.code) == (False, "state_refused"), refused
    rig.assert_quiet(0.1)
    # ... and then works
    rig.recover()
    rig.jog_works()
    assert len(_ended_events(rig, motion_id)) == 1


def test_a_late_end_report_for_a_motion_the_core_ended_publishes_nothing_more(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling 89 (A8): when the loop's report of a motion the core already ended comes after
    all, its record is kept, marked as superseded, and no second ``ended`` event is published.
    Reaches inside the core (ruling 112(d)): the report is held back by a replaced handler and
    delivered late to the core's real one."""
    rig = enabled_rig(core_factory)
    motion_id, lost, _ = _lose_a_jog(rig, monkeypatch, "streaming")
    try:
        rig.wait_motion_end(motion_id, 2.0)
    finally:
        rig.stop_heartbeats()
    assert rig.record(motion_id)["fault"] == "internal"
    events_before = len(rig.all_events())
    assert lost.record is not None
    # the loop's report, late; the core's handler publishes what it publishes before it returns
    lost.real_motion_ended(lost.record)
    ended = _ended_events(rig, motion_id)
    assert len(ended) == 1, f"a second 'ended' event for {motion_id}: {[e.data for e in ended]}"
    new_kinds = [e.kind for e in rig.all_events()[events_before:]]
    assert "motion" not in new_kinds, new_kinds
    rows = [r for r in rig.core.diagnostics_view().motion_records if r["motion_id"] == motion_id]
    assert len(rows) == 2, rows
    assert rows[0]["fault"] == "internal"
    assert rows[1].get("superseded_by_core") is True, rows[1]
    assert rig.snap().control.stop.cause == "internal"
    rig.wait_fake_at_rest()
    rig.recover()
    rig.jog_works()


JOGS = 200


@pytest.mark.serial  # a: nothing reconciled in the two tick periods after admission
def test_no_motion_is_reconciled_in_the_grace_after_admission_over_200_jogs(
    core_factory: CoreFactory,
) -> None:
    """Ruling 104(c): during the first two tick periods after admission the loop may not have
    taken the start yet, and nothing is reconciled then. 200 jogs in a row, each released at once
    after its admission: the core shows the motion, and the loop has no stream for it, until the
    loop's next tick takes the start and the release together and ends it (the window this rule
    is about, and nothing after it: a released stream would hold the arm for the rest rule's
    200 ms each time). None ends with fault ``internal``, Stop is never latched, and there is no
    ``motion_state_mismatch`` notice. No product code is replaced here."""
    rig = enabled_rig(core_factory)
    t0 = time.perf_counter_ns()
    for n in range(JOGS):
        motion_id, result = rig.jog(1, 1 if n % 2 == 0 else -1, heartbeats=False)
        assert result.accepted, (n, result)
        rig.release(motion_id)
        end = rig.wait_motion_end(motion_id, 3.0)
        assert end.data["end_reason"] == "released", (n, end.data)
        assert not rig.snap().control.stop.latched, (n, rig.snap().control.stop)
    records = [
        r for r in rig.core.diagnostics_view().motion_records if r.get("motion_id", "")[:2] == "m-"
    ]
    assert len(records) >= min(JOGS, 100), "precondition: the jogs' records are kept"
    faults = [r.get("fault") for r in records if r.get("fault") is not None]
    assert not faults, faults
    assert not [
        e for e in rig.events_of("notice", t0) if e.data.get("code") == "motion_state_mismatch"
    ]


class InjectedFault(Exception):
    """The exception the replaced later step of the supervisor's cycle raises."""


def test_the_reconciled_motions_record_is_kept_when_a_later_step_of_the_cycle_raises(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling 114(c): the reconciliation ends a motion (fault ``internal``) and a later step of
    the same supervisor cycle raises; the core's record of that motion is still kept and is in
    the diagnostics. Reaches inside the core (ruling 112(d)): besides the lost end report of the
    tests above, the step of the cycle that runs after the reconciliation (the settle window,
    ``_supervise_settle_locked``) is replaced by one that raises once, in the very cycle in which
    the reconciliation made its record; no command or fault of the fake robot makes it raise."""
    rig = enabled_rig(core_factory)
    core = rig.core
    real_reconcile = core._reconcile_motion_locked
    real_settle = core._supervise_settle_locked
    made = threading.Event()
    raised = threading.Event()

    def reconcile(now_ns: int, loop_streaming: bool, records: list[dict[str, Any]]) -> None:
        before = len(records)
        real_reconcile(now_ns, loop_streaming, records)
        if len(records) > before:
            made.set()

    def settle(now_ns: int) -> None:
        if made.is_set() and not raised.is_set():
            raised.set()
            raise InjectedFault("a later step of the cycle failed")
        real_settle(now_ns)

    monkeypatch.setattr(core, "_reconcile_motion_locked", reconcile)
    monkeypatch.setattr(core, "_supervise_settle_locked", settle)
    motion_id, _, _ = _lose_a_jog(rig, monkeypatch, "streaming")
    try:
        assert raised.wait(2.0), "precondition: the later step raised in the reconciling cycle"
        record = rig.record(motion_id, 1.0)  # fails if the record was lost with the cycle
        assert (record["fault"], record["recorded_by"]) == ("internal", "core"), record
        end = rig.wait_motion_end(motion_id, 2.0)
    finally:
        rig.stop_heartbeats()
    assert end.data["end_reason"] == "fault"
    assert rig.snap().control.stop.cause == "internal"
    assert len(_ended_events(rig, motion_id)) == 1
