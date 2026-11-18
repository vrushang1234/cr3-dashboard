"""T5.11 criteria 3 and 5 (M5 section 7.2) and the effective send time (`session.md` 6), in real time.

Criterion 3: "a heartbeat is passed to the core within 5 ms of receipt with the event loop under a
30 Hz telemetry load". The test measures from just before the client sends the heartbeat (a
loopback send takes well under a millisecond) to the call of the registry's `submit` that the
control socket makes for it, which is the hand-over to the core.

Criterion 5: "with the event loop blocked for 1 s by a test hook mid-jog, the arm stops by the
watchdog and does not move again when the loop resumes". The hook is `time.sleep(1.0)` run on the
server's event loop thread (`uvicorn.Server.servers[0].get_loop()`), which leaves the core's
threads running, exactly the situation of a stalled web layer.

Both are marked `serial`: they measure real time and must not share the machine.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from backend.core.state_machine import CommandKind
from tests.conftest import ServerFactory
from tests.serverutil import ServerRig
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, server_extra, server_fake
from tests.wsutil import telemetry

pytestmark = pytest.mark.serial


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


@pytest.fixture
def one(server_factory: ServerFactory) -> ServerRig:
    return server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())


def motion_record(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    holder: list[dict[str, Any]] = []

    def found() -> bool:
        rows = rig.runtime.registry.unit("r0").diagnostics_view().motion_records
        holder[:] = [dict(r) for r in rows if r.get("motion_id") == motion_id]
        return bool(holder)

    wait_until(found, 4.0, "the motion record")
    return holder[0]


class SubmitTap:
    """Records when the control socket hands a motion command to the core (the registry)."""

    def __init__(self, rig: ServerRig) -> None:
        self.registry = rig.runtime.registry
        self.original = self.registry.submit
        self.calls: list[tuple[int, CommandKind, dict[str, Any]]] = []
        self.registry.submit = self._submit  # type: ignore[method-assign]

    def _submit(self, command: Any) -> Any:
        self.calls.append((time.perf_counter_ns(), command.kind, dict(command.params)))
        return self.original(command)

    def restore(self) -> None:
        self.registry.submit = self.original  # type: ignore[method-assign]


# -- the effective send time ---------------------------------------------------------------------------


def test_the_effective_time_is_the_time_the_tab_sent_not_the_time_the_server_read(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = Tab(one, "tab-a")
    tabs.append(a)
    enable_robot(one, "tab-a")
    time.sleep(0.2)
    before_ns = time.perf_counter_ns()
    motion_id = a.start_jog(1, 1, age_ms=100)  # the message left the tab 100 ms before it arrives
    after_ns = time.perf_counter_ns()
    a.wait_motion(motion_id, "started")
    # never heartbeated: the watchdog ends it, counted from the effective time (receipt less 100 ms)
    wait_until(
        lambda: any(
            e.kind == "motion" and e.data["motion_id"] == motion_id and e.data["what"] == "ended"
            for e in one.runtime.registry.events.since(0, limit=5000)[0]
        ),
        3.0,
        "the watchdog",
    )
    record = motion_record(one, motion_id)
    assert record["end_reason"] == "heartbeat_lost"
    effective_ns = record["request"]["effective_ns"]
    # receipt was within [before, after + a few ms]; the effective time is 100 ms (rounded up) earlier
    assert before_ns - 100_000_000 - 3_000_000 <= effective_ns <= after_ns + 8_000_000 - 100_000_000
    stop_after_s = (record["stop_begin_ns"] - effective_ns) / 1e9
    assert 0.300 <= stop_after_s <= 0.360, stop_after_s
    # so the stop began only 200 to 260 ms after the server read the message
    assert 0.18 <= (record["stop_begin_ns"] - before_ns) / 1e9 <= 0.30


# -- criterion 3: heartbeats under a telemetry load ----------------------------------------------------------


def test_a_heartbeat_reaches_the_core_within_5_ms_under_a_30_hz_telemetry_load(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a = Tab(one, "tab-a")
    tabs.append(a)
    enable_robot(one, "tab-a")
    # the load: telemetry clients that read what the server pushes at 30 Hz (state) and 10 Hz (plot)
    watchers = []
    readers = []
    stop_readers = threading.Event()
    counts = [0, 0]
    for index in range(2):
        watcher, _welcome = telemetry(one, client_id=f"tel-{index}", plots=True)
        watchers.append(watcher)

        def drain(w: Any = watcher, i: int = index) -> None:
            while not stop_readers.is_set():
                try:
                    w.recv(0.2)
                    counts[i] += 1
                except TimeoutError:
                    continue
                except Exception:  # noqa: BLE001
                    return

        thread = threading.Thread(target=drain, daemon=True)
        thread.start()
        readers.append(thread)
    tap = SubmitTap(one)
    sent_ns: dict[int, int] = {}
    try:
        motion_id = a.start_jog(1, 1)
        a.wait_motion(motion_id, "started")
        for n in range(1, 71):  # seven seconds of heartbeats at 10 Hz
            sent_ns[n] = time.perf_counter_ns()
            a.send(
                {"type": "motion_heartbeat", "robot_id": "r0", "motion_id": motion_id, "n": n}
            )
            time.sleep(0.1)
        a.stop_motion(motion_id)
        a.wait_motion(motion_id, "ended")
    finally:
        tap.restore()
        stop_readers.set()
        for reader in readers:
            reader.join(2.0)
        for watcher in watchers:
            watcher.close()
    # the telemetry load really was about 30 messages a second per client
    assert min(counts) > 70 * 0.1 * 30 * 0.6, counts
    beats = [(t, p) for t, kind, p in tap.calls if kind is CommandKind.MOTION_HEARTBEAT]
    assert len(beats) >= 68
    # the n-th heartbeat's effective time is its send time (age near 0): pair them by order
    delays_ms = [(t - s) / 1e6 for (t, _), s in zip(beats, sent_ns.values(), strict=False)]
    assert statistics.median(delays_ms) < 2.0, delays_ms
    delays_ms.sort()
    p99 = delays_ms[int(0.99 * (len(delays_ms) - 1))]
    assert p99 <= 5.0, (p99, delays_ms[-5:])


# -- criterion 5: the event loop blocked for 1 s ---------------------------------------------------------------


def test_with_the_event_loop_blocked_for_a_second_the_arm_stops_and_does_not_move_again(
    one: ServerRig, tabs: list[Tab]
) -> None:
    assert one.uvicorn_server is not None
    loop = one.uvicorn_server.servers[0].get_loop()
    a = Tab(one, "tab-a")
    tabs.append(a)
    enable_robot(one, "tab-a")
    motion_id = a.start_jog(1, 1)
    a.wait_motion(motion_id, "started")
    beats = a.heartbeats(motion_id)  # the tab keeps beating all the time, as a healthy one does
    wait_until(
        lambda: abs(one.fakes[0].snapshot().joint_speeds_deg_s[0]) > 3.0, 3.0, "the arm moving"
    )
    blocked_ns = time.perf_counter_ns()
    loop.call_soon_threadsafe(time.sleep, 1.0)  # the test hook: the loop does nothing for 1 s
    resumed_ns = blocked_ns + 1_000_000_000
    time.sleep(1.15)
    # while the loop slept, the watchdog in the motion thread ended the motion
    record = motion_record(one, motion_id)
    assert record["end_reason"] == "heartbeat_lost"
    begin_after_s = (record["stop_begin_ns"] - blocked_ns) / 1e9
    assert begin_after_s <= 0.45, begin_after_s  # the last heartbeat read was <= 100 ms before
    assert record["stop_begin_ns"] < resumed_ns  # before the loop was back
    assert record["fault"] is None
    # nothing moves after the loop is back, although the tab's heartbeats now arrive in a burst
    sent_at_resume = one.fakes[0].snapshot().servoj_total
    joints_at_resume = one.fakes[0].snapshot().joints_deg
    time.sleep(1.0)
    beats.set()
    after = one.fakes[0].snapshot()
    assert after.servoj_total == sent_at_resume
    assert after.joints_deg == pytest.approx(joints_at_resume, abs=0.05)
    assert max(abs(v) for v in after.joint_speeds_deg_s) < 0.2
    ended = a.wait_motion(motion_id, "ended")
    assert ended["end_reason"] == "heartbeat_lost"
    assert one.runtime.registry.snapshot("r0").control.stop.latched is False
    assert one.runtime.registry.snapshot("r0").control.motion is None
    a.check_one_answer_and_one_end()
    # and the tab can start a new motion once the loop is back (a new press)
    again = a.start_jog(1, -1)
    assert a.wait_motion(again, "started")["code"] is None
    a.stop_motion(again)
    a.wait_motion(again, "ended")
