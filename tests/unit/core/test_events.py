"""core.md 8: the event bus: sequence without gaps under four publishing threads; `since`."""

from __future__ import annotations

import threading
from dataclasses import FrozenInstanceError
from datetime import timedelta

import pytest

from backend.core.events import DEFAULT_CAPACITY, Event, EventBus


def test_default_capacity_is_5000() -> None:
    assert DEFAULT_CAPACITY == 5000
    assert EventBus().capacity == 5000
    assert EventBus(capacity=12).capacity == 12


def test_sequence_starts_at_one_and_has_no_gaps() -> None:
    bus = EventBus()
    assert bus.last_seq == 0
    seqs = [bus.publish(kind="notice", message=f"m{i}") for i in range(10)]
    assert seqs == list(range(1, 11))
    assert bus.last_seq == 10
    assert bus.first_seq == 1


def test_event_fields() -> None:
    bus = EventBus()
    seq = bus.publish(
        kind="link",
        message="up",
        robot_id="cr3",
        level="warning",
        data={"port": "dashboard", "n": [1, 2]},
    )
    events, overflow = bus.since(0)
    assert overflow is False
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, Event)
    assert (event.seq, event.robot_id, event.level, event.kind, event.message) == (
        seq,
        "cr3",
        "warning",
        "link",
        "up",
    )
    assert event.data["port"] == "dashboard"
    assert event.utc.tzinfo is not None
    assert event.utc.utcoffset() == timedelta(0)
    assert isinstance(event.t_ns, int)


def test_defaults() -> None:
    bus = EventBus()
    bus.publish(kind="notice", message="x")
    event = bus.since(0)[0][0]
    assert event.robot_id is None
    assert event.level == "info"
    assert dict(event.data) == {}


def test_events_are_immutable() -> None:
    bus = EventBus()
    payload = {"a": 1}
    bus.publish(kind="notice", message="x", data=payload)
    event = bus.since(0)[0][0]
    with pytest.raises(FrozenInstanceError):
        event.message = "y"  # type: ignore[misc]
    with pytest.raises(TypeError):
        event.data["b"] = 2  # type: ignore[index]
    payload["a"] = 99  # the caller's dictionary is not the event's
    assert event.data["a"] == 1


def test_times_do_not_go_backwards() -> None:
    bus = EventBus()
    for i in range(200):
        bus.publish(kind="notice", message=str(i))
    events, _ = bus.since(0, limit=500)
    stamps = [e.t_ns for e in events]
    assert stamps == sorted(stamps)
    utcs = [e.utc for e in events]
    assert utcs == sorted(utcs)


def test_since_returns_later_events_in_order() -> None:
    bus = EventBus()
    for i in range(10):
        bus.publish(kind="notice", message=str(i))
    events, overflow = bus.since(4)
    assert [e.seq for e in events] == [5, 6, 7, 8, 9, 10]
    assert overflow is False
    assert bus.since(10) == ((), False)
    assert bus.since(0)[0][0].seq == 1


def test_since_limit() -> None:
    bus = EventBus()
    for i in range(50):
        bus.publish(kind="notice", message=str(i))
    events, overflow = bus.since(10, limit=5)
    assert [e.seq for e in events] == [11, 12, 13, 14, 15]
    assert overflow is False
    events, _ = bus.since(events[-1].seq, limit=1000)
    assert [e.seq for e in events] == list(range(16, 51))


def test_since_overflow_when_the_start_has_left_the_ring() -> None:
    bus = EventBus(capacity=10)
    for i in range(25):
        bus.publish(kind="notice", message=str(i))
    assert (bus.first_seq, bus.last_seq) == (16, 25)
    events, overflow = bus.since(0)
    assert overflow is True
    assert [e.seq for e in events] == list(range(16, 26))
    events, overflow = bus.since(14)  # event 15 is gone
    assert overflow is True
    assert events[0].seq == 16
    events, overflow = bus.since(15)  # the next one wanted, 16, is the oldest still there
    assert overflow is False
    assert [e.seq for e in events] == list(range(16, 26))
    assert bus.since(25) == ((), False)


def test_the_ring_holds_exactly_its_capacity() -> None:
    bus = EventBus(capacity=7)
    for i in range(100):
        bus.publish(kind="notice", message=str(i))
    events, overflow = bus.since(0, limit=1000)
    assert overflow is True
    assert len(events) == 7
    assert [e.seq for e in events] == list(range(94, 101))


def test_sequence_has_no_gaps_under_four_publishing_threads() -> None:
    bus = EventBus()
    per_thread = 1200
    barrier = threading.Barrier(4)
    returned: list[list[int]] = [[] for _ in range(4)]

    def work(index: int) -> None:
        barrier.wait()
        for i in range(per_thread):
            returned[index].append(bus.publish(kind="notice", message=f"{index}:{i}"))

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive()
    everything = sorted(seq for seqs in returned for seq in seqs)
    assert everything == list(range(1, 4 * per_thread + 1))  # unique, no gaps
    for seqs in returned:
        assert seqs == sorted(seqs)  # each thread's own calls are ordered
    events, overflow = bus.since(0, limit=10_000)
    assert overflow is False
    assert len(events) == 4 * per_thread
    assert [e.seq for e in events] == list(range(1, 4 * per_thread + 1))
    # the ring order is the sequence order, and each thread's messages are in publication order
    for index in range(4):
        mine = [int(e.message.split(":")[1]) for e in events if e.message.startswith(f"{index}:")]
        assert mine == list(range(per_thread))


def test_overflowing_ring_under_threads_stays_contiguous() -> None:
    bus = EventBus(capacity=500)

    def work(index: int) -> None:
        for i in range(1500):
            bus.publish(kind="notice", message=f"{index}:{i}")

    threads = [threading.Thread(target=work, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert bus.last_seq == 6000
    events, overflow = bus.since(0, limit=10_000)
    assert overflow is True
    assert [e.seq for e in events] == list(range(5501, 6001))
