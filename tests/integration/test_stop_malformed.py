"""A `motion_stop` is never discarded for what is wrong with it (BOARD.md ruling 115(f), amending
ruling 99), over `/ws/control` of a real server on a fake robot.

- From the owner of the motion, a `motion_stop` with a reason outside the list, a reason of the
  wrong type, or an unknown extra field: the motion ends at once (well before the heartbeat rule
  would end it, with the heartbeats still arriving) as `released`, `release_reason` null, in the
  `ended` event and in the record; the client is answered `bad_message`.
- A `motion_stop` whose `motion_id` is not a string stops nothing and is answered `bad_message`.
- A malformed `motion_stop` from a client that does not own the motion, or naming another robot,
  stops nothing.
- A well-formed stop is the control: the same bound, `release_reason` the page's reason.

The heartbeats are kept up throughout, so that only the stop can end the motion in time.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from backend.control.loop import HEARTBEAT_TIMEOUT_MS
from tests.conftest import ServerFactory
from tests.serverutil import ServerRig
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, server_extra, server_fake

# From the send to the `stopping` notice of the owner's motion (the arm needs about 0.5 s more to
# come to rest, whoever ends the motion). The heartbeat rule would take 0.3 s and more to get there.
STOP_BOUND_S = 0.25
assert HEARTBEAT_TIMEOUT_MS / 1000.0 > STOP_BOUND_S


@pytest.fixture
def jog_server(server_factory: ServerFactory) -> Iterator[tuple[ServerRig, Tab]]:
    rig = server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())
    tab = Tab(rig, "tab-a")
    wait_until(tab.holds, 3.0, "the lock")
    enable_robot(rig, "tab-a")
    yield rig, tab
    tab.close()


def _ended_event(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    def find() -> dict[str, Any] | None:
        events, _ = rig.runtime.registry.events.since(0, limit=5000)
        for event in events:
            if (
                event.kind == "motion"
                and event.data.get("motion_id") == motion_id
                and event.data.get("what") == "ended"
            ):
                return dict(event.data)
        return None

    wait_until(lambda: find() is not None, 4.0, f"{motion_id} ended")
    data = find()
    assert data is not None
    return data


def _record(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    unit = rig.runtime.registry.unit("r0")

    def find() -> dict[str, Any] | None:
        for row in unit.diagnostics_view().motion_records:
            if row.get("motion_id") == motion_id:
                return dict(row)
        return None

    wait_until(lambda: find() is not None, 3.0, f"the record of {motion_id}")
    row = find()
    assert row is not None
    return row


def _running_jog(tab: Tab, *, robot_id: str = "r0") -> tuple[str, Any]:
    """A jog that is running with its heartbeats arriving; the event stops the heartbeats."""
    motion_id = tab.start_jog(1, 1, robot_id=robot_id)
    tab.wait_motion(motion_id, "started")
    beats = tab.heartbeats(motion_id, robot_id)
    time.sleep(0.15)
    return motion_id, beats


def _bad_messages(tab: Tab) -> list[dict[str, Any]]:
    return [e for e in tab.errors() if e["code"] == "bad_message"]


def _stop(motion_id: object, robot_id: object = "r0", **fields: object) -> dict[str, Any]:
    return {"type": "motion_stop", "robot_id": robot_id, "motion_id": motion_id, **fields}


def _still_running_and_streaming(rig: ServerRig, motion_id: str, quiet_s: float = 0.4) -> None:
    fake = rig.fakes[0]
    count = fake.snapshot().servoj_total
    time.sleep(quiet_s)  # more than the heartbeat timeout would take, if the stop had done it
    motion = rig.runtime.registry.snapshot("r0").control.motion
    assert motion is not None
    assert (motion.motion_id, motion.status) == (motion_id, "running"), motion
    assert fake.snapshot().servoj_total > count + 5, "the stream did not run on"


MALFORMED_OWNER_STOPS = {
    "a reason outside the list": {"reason": "released"},
    "another unknown reason": {"reason": "because I said so"},
    "a reason that is a number": {"reason": 5},
    "a reason that is null": {"reason": None},
    "an unknown extra field": {"reason": "pointerup", "extra": 1},
    "an unknown extra field and no reason": {"extra": {"deep": [1]}},
}


@pytest.mark.serial  # measures the time from the stop to the notice
def test_a_well_formed_stop_ends_the_motion_within_the_bound(
    jog_server: tuple[ServerRig, Tab],
) -> None:
    """The control: the bound is met by an ordinary stop, with the heartbeats still arriving."""
    rig, tab = jog_server
    motion_id, beats = _running_jog(tab)
    try:
        t0 = time.perf_counter()
        tab.send(_stop(motion_id, reason="pointerup"))
        tab.wait_motion(motion_id, "stopping")
        took_s = time.perf_counter() - t0
        tab.wait_motion(motion_id, "ended")
    finally:
        beats.set()
    assert took_s < STOP_BOUND_S, took_s
    event = _ended_event(rig, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("released", "pointerup"), event
    assert _bad_messages(tab) == []


@pytest.mark.serial  # measures the time from the stop to the notice
@pytest.mark.parametrize(
    "fields", list(MALFORMED_OWNER_STOPS.values()), ids=list(MALFORMED_OWNER_STOPS)
)
def test_a_malformed_stop_from_the_owner_ends_the_motion_at_once_with_no_reason(
    jog_server: tuple[ServerRig, Tab], fields: dict[str, Any]
) -> None:
    rig, tab = jog_server
    motion_id, beats = _running_jog(tab)
    try:
        t0 = time.perf_counter()
        tab.send(_stop(motion_id, **fields))
        tab.wait_motion(motion_id, "stopping")
        took_s = time.perf_counter() - t0
        tab.wait_motion(motion_id, "ended")
    finally:
        beats.set()
    assert took_s < STOP_BOUND_S, f"the motion was not stopping {took_s:.3f} s after the stop"
    event = _ended_event(rig, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("released", None), event
    record = _record(rig, motion_id)
    assert (record["end_reason"], record["release_reason"]) == ("released", None), record
    wait_until(lambda: bool(_bad_messages(tab)), 2.0, "bad_message")
    assert len(_bad_messages(tab)) == 1, tab.errors()
    assert tab.errors()[-1]["code"] == "bad_message", tab.errors()


@pytest.mark.parametrize("bad_id", [123, None, True, ["x"], {"a": 1}], ids=str)
def test_a_stop_whose_motion_id_is_not_a_string_stops_nothing_and_is_answered_bad_message(
    jog_server: tuple[ServerRig, Tab], bad_id: object
) -> None:
    rig, tab = jog_server
    motion_id, beats = _running_jog(tab)
    try:
        tab.send(_stop(bad_id, reason="pointerup"))
        wait_until(lambda: bool(_bad_messages(tab)), 2.0, "bad_message")
        _still_running_and_streaming(rig, motion_id)
    finally:
        beats.set()
    tab.wait_motion(motion_id, "ended")
    event = _ended_event(rig, motion_id)
    assert event["end_reason"] == "heartbeat_lost", event  # nothing but the heartbeat rule did


def test_a_malformed_stop_from_a_client_that_does_not_own_the_motion_stops_nothing(
    jog_server: tuple[ServerRig, Tab],
) -> None:
    rig, owner = jog_server
    other = Tab(rig, "tab-b")
    try:
        motion_id, beats = _running_jog(owner)
        try:
            for fields in MALFORMED_OWNER_STOPS.values():
                other.send(_stop(motion_id, **fields))
            wait_until(lambda: len(other.errors()) >= len(MALFORMED_OWNER_STOPS), 3.0, "answers")
            _still_running_and_streaming(rig, motion_id)
            assert _bad_messages(owner) == [], owner.errors()
        finally:
            beats.set()
        owner.wait_motion(motion_id, "ended")
        assert _ended_event(rig, motion_id)["end_reason"] == "heartbeat_lost"
    finally:
        other.close()


def test_a_malformed_stop_naming_another_robot_stops_nothing_on_this_one(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    tab = Tab(rig, "tab-a")
    try:
        wait_until(tab.holds, 3.0, "the lock")
        enable_robot(rig, "tab-a")
        motion_id, beats = _running_jog(tab)
        try:
            for fields in MALFORMED_OWNER_STOPS.values():
                tab.send(_stop(motion_id, robot_id="r1", **fields))
            wait_until(
                lambda: len(_bad_messages(tab)) >= len(MALFORMED_OWNER_STOPS), 3.0, "answers"
            )
            _still_running_and_streaming(rig, motion_id)
        finally:
            beats.set()
        tab.wait_motion(motion_id, "ended")
        assert _ended_event(rig, motion_id)["end_reason"] == "heartbeat_lost"
    finally:
        tab.close()
