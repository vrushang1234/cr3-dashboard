"""Replies on the motion port that arrive after their stream has ended (BOARD.md ruling 112(c)).

Replies on port 30003 are not paired with the commands they answer. An error reply to the last
`ServoJ` of a jog can arrive after that jog has ended; it belongs to no stream. It must never
fault the next jog, it is counted in the motion health, and it is reported as a warning. Ruling
114(f): after a motion that ended normally the warning says that no motion was stopped for it;
after a motion ended by `servoj_rejected` it no longer says so (the replies carry no number).

How the late reply is made: at the release of jog A the fake robot stops reading its motion port,
so A's last commands wait unread in its socket while A ends. The fake is then told to answer the
last of them with an error and reads again: that reply reaches the core after A has ended.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.conftest import CoreFactory
from tests.motionrig import enabled_rig
from tests.support import wait_until

pytestmark = pytest.mark.serial

NOTHING_STOPPED = "No motion was stopped"  # the stable part of the notice after a normal end


def late_error_reply_after_a_jog(rig: Any) -> float:
    """Jog A, released, with an error reply to its last `ServoJ` arriving after it has ended.
    Returns the `perf_counter` time at which A had ended."""
    faults = rig.fake.faults
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_servoj(3, t0)
    time.sleep(0.3)
    faults.motion_no_read = True  # A's remaining ServoJ wait unread in the fake's socket
    rig.release(motion_id)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id)
    ended_s = time.perf_counter()
    assert end.data["end_reason"] == "released"
    assert rig.record(motion_id)["fault"] is None
    time.sleep(0.06)  # the first idle tick's drain has run, with nothing waiting yet
    sent = motion_health(rig)["loop"]["sends"]
    buffered = sent - rig.fake.snapshot().servoj_total
    assert buffered >= 1, "precondition: some of A's ServoJ are still unread in the fake"
    faults.servoj_error_count = 1
    faults.servoj_error_after = buffered  # only the last ServoJ of A is answered with an error
    faults.motion_no_read = False
    wait_until(lambda: rig.fake.snapshot().servoj_total == sent, 2.0, "A's ServoJ all read")
    return ended_s


def motion_health(rig: Any) -> dict[str, Any]:
    health = rig.core.diagnostics_view().motion_health
    assert health is not None
    return dict(health)


def late_reply_notices(rig: Any) -> list[Any]:
    return [e for e in rig.events_of("notice") if e.data.get("code") == "motion_late_reply"]


def test_a_late_error_reply_does_not_fault_the_next_jog(core_factory: CoreFactory) -> None:
    rig = enabled_rig(core_factory)
    rig.set_speed(0.2)
    ended_s = late_error_reply_after_a_jog(rig)
    time.sleep(0.03)  # the error reply has crossed localhost and waits on the core's socket
    rig.fake.faults.servoj_error_after = None
    t1 = time.perf_counter_ns()
    since_end_s = time.perf_counter() - ended_s
    assert since_end_s < 0.5, "precondition: jog B starts before the idle drain would run"
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_servoj(3, t1)
    time.sleep(0.2)
    rig.release(motion_id)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id)
    record = rig.record(motion_id)
    health = motion_health(rig)
    # jog B ran and ended by its release: the reply of A's command is none of its business
    assert end.data["end_reason"] == "released", (end.data, record.get("fault_detail"))
    assert record["fault"] is None
    assert not rig.snap().control.stop.latched
    # it was discarded when B was admitted, not handed to the loop as a reply of B
    assert health["motion_port"]["late_error_replies"] == 1
    assert health["motion_port"]["late_replies"] >= 1
    assert health["loop"]["error_replies"] == 0
    wait_until(lambda: len(late_reply_notices(rig)) >= 1, 1.0, "the notice to be published")
    notices = late_reply_notices(rig)
    assert len(notices) == 1
    assert notices[0].level == "warning"
    assert "ServoJ" in notices[0].message  # the reply's text is quoted
    # ruling 114(f): after a motion that ended normally the notice says what it said before
    assert NOTHING_STOPPED in notices[0].message, notices[0].message


def test_a_late_error_reply_read_by_the_idle_drain_is_reported_and_latches_nothing(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    rig.set_speed(0.2)
    late_error_reply_after_a_jog(rig)
    wait_until(
        lambda: motion_health(rig)["motion_port"]["late_error_replies"] == 1,
        3.0,
        "the idle drain to read the late reply",
    )
    rig.fake.faults.servoj_error_after = None
    health = motion_health(rig)
    assert health["loop"]["error_replies"] == 1  # the loop's own idle count keeps its meaning
    # the motion thread only queues the notice; the supervisor's next cycle publishes it
    wait_until(lambda: len(late_reply_notices(rig)) >= 1, 1.0, "the notice to be published")
    notices = late_reply_notices(rig)
    assert len(notices) == 1
    assert notices[0].level == "warning"
    assert NOTHING_STOPPED in notices[0].message, notices[0].message
    assert not rig.snap().control.stop.latched
    rig.jog_works()


def test_late_error_replies_after_a_servoj_rejected_end_do_not_claim_nothing_was_stopped(
    core_factory: CoreFactory,
) -> None:
    """Ruling 114(f): replies carry no number, so after a motion ended by `servoj_rejected`
    further late error replies may belong to that motion or to an earlier one; their notice no
    longer says that no motion was stopped, and names the refusal that ended the motion. Made
    with the fake robot's delayed error replies: four `ServoJ` in a row are refused and each
    refusal arrives 150 ms after its command, so the first ends the jog and the later ones come
    after it has ended."""
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    faults.servoj_error_reply_delay_s = 0.15
    faults.servoj_error_count = 4
    faults.servoj_error_after = 1
    try:
        end = rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    assert rig.record(motion_id)["fault"] == "servoj_rejected", end.data
    wait_until(
        lambda: motion_health(rig)["motion_port"]["late_error_replies"] >= 1,
        3.0,
        "a late error reply read after the jog ended",
    )
    wait_until(lambda: len(late_reply_notices(rig)) >= 1, 1.0, "the notice to be published")
    faults.servoj_error_after = None
    faults.servoj_error_reply_delay_s = 0.0
    notices = [n for n in late_reply_notices(rig) if n.t_ns > t0]
    assert notices
    for notice in notices:
        assert NOTHING_STOPPED not in notice.message, (
            f"after a servoj_rejected end the notice still says no motion was stopped: "
            f"{notice.message}"
        )
        assert "servoj_rejected" in notice.message, notice.message
