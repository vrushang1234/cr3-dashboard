"""The discard at a stream's first send (BOARD.md ruling 112(c)) when the motion connection is
bad, through the real core against the fake robot.

When a stream is admitted, whatever waits on the motion port is read and discarded before the
first send. If that read finds the connection broken (a malformed reply, or the robot closed the
connection), the stream ends with `motion_link_lost` (a fault latch, ruling 73) and nothing of its
first command is written. The product reads the idle motion port only once a second, so the
connection is broken right after an idle read and the next jog is admitted before the next one:
the discard is the first read to meet it.

To place the fault right after an idle read the test reads the loop's time of its last idle read
(`MotionLoop._last_idle_drain_ns`, one attribute, never written): that moment cannot be seen from
outside, and without it the idle read would meet the fault first in about one run in ten and
close the link before the jog. Nothing of the product is replaced.

Real time against the idle read's period: the serial pass.
"""

from __future__ import annotations

import time

import pytest

from backend.core.snapshot import LinkState
from tests.conftest import CoreFactory
from tests.motionrig import MotionRig, enabled_rig
from tests.support import wait_until

pytestmark = pytest.mark.serial

MALFORMED = b"this is not a reply;"


def _just_after_an_idle_read(rig: MotionRig, after_ns: int) -> None:
    loop = rig.core._loop
    assert loop is not None

    def read_since() -> bool:
        last = loop._last_idle_drain_ns
        return last is not None and last > after_ns

    wait_until(read_since, 2.0, "an idle read of the motion port")


@pytest.mark.parametrize("fault", ["malformed_reply", "connection_closed"])
def test_a_bad_connection_met_by_the_first_send_discard_ends_the_stream_with_nothing_sent(
    core_factory: CoreFactory, fault: str
) -> None:
    rig = enabled_rig(core_factory)
    rig.jog_works(joint=1, hold_s=0.1)
    _just_after_an_idle_read(rig, time.perf_counter_ns())
    if fault == "malformed_reply":
        reached = rig.fake.send_unsolicited("motion", MALFORMED)
        assert reached == 1, "precondition: one motion connection open on the fake robot"
    else:
        rig.fake.drop_connections("motion")
    time.sleep(0.02)  # the bytes, or the close, cross localhost
    assert rig.snap().motion_link.state is LinkState.UP, "precondition: not noticed yet"
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, -1)
    assert result.accepted, result
    try:
        end = rig.wait_motion_end(motion_id, 2.0)
    finally:
        rig.stop_heartbeats()
    record = rig.record(motion_id)
    assert (end.data["end_reason"], record["fault"]) == ("fault", "motion_link_lost"), (
        end.data,
        record.get("fault"),
        record.get("fault_detail"),
    )
    detail = record["fault_detail"]
    assert detail["sent"] is False, detail
    expected = "MalformedReply" if fault == "malformed_reply" else "ConnectionClosed"
    assert expected in detail["error"], f"not the discard's read that failed: {detail}"
    time.sleep(0.1)
    assert not rig.servojs(t0), f"{len(rig.servojs(t0))} ServoJ of the new stream were written"
    stop = rig.snap().control.stop
    assert (stop.latched, stop.cause) == (True, "motion_link_lost"), stop
    # the link comes back and the next jog works
    rig.wait_core_at_rest()
    rig.recover()
    rig.jog_works(joint=1)
