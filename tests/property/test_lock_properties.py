"""Property tests of the control lock (T4.11; PLAN.md item 19): any interleaving of events."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from backend.session.control_lock import ControlLocks

NS = 1_000_000_000
ROBOTS = ("r0", "r1")
CLIENTS = ("a", "b", "c")

event = st.one_of(
    st.tuples(st.just("connect"), st.sampled_from(CLIENTS)),
    st.tuples(st.just("disconnect"), st.sampled_from(CLIENTS)),
    st.tuples(st.just("request"), st.sampled_from(CLIENTS), st.sampled_from(ROBOTS)),
    st.tuples(st.just("release"), st.sampled_from(CLIENTS), st.sampled_from(ROBOTS)),
    st.tuples(st.just("take_over"), st.sampled_from(CLIENTS), st.sampled_from(ROBOTS)),
    st.tuples(st.just("poll"), st.sampled_from(ROBOTS), st.booleans(), st.booleans()),
    st.tuples(st.just("tick")),
)


@given(st.lists(st.tuples(st.integers(0, 4 * NS), event), max_size=120))
def test_one_holder_and_the_lock_changes_hands_only_by_a_take_over_at_rest(
    events: list[tuple[int, tuple[object, ...]]],
) -> None:
    locks = ControlLocks({"r0": None, "r1": None})
    now = 0
    holders: dict[str, str | None] = dict.fromkeys(ROBOTS)
    pending: dict[str, str | None] = dict.fromkeys(ROBOTS)
    for advance_ns, (kind, *args) in events:
        now += advance_ns
        poll_ok = False
        if kind == "connect":
            locks.on_connect(str(args[0]), f"tab-{args[0]}", now)
        elif kind == "disconnect":
            locks.on_disconnect(str(args[0]), now)
        elif kind == "request":
            locks.request(str(args[1]), str(args[0]), now)
        elif kind == "release":
            locks.release(str(args[1]), str(args[0]), now)
        elif kind == "take_over":
            locks.begin_take_over(str(args[1]), str(args[0]), now)
        elif kind == "poll":
            robot, at_rest, stream = str(args[0]), bool(args[1]), bool(args[2])
            if locks.view(robot).take_over_by is not None:
                result = locks.poll_take_over(
                    robot, at_rest=at_rest, stream_active=stream, now_ns=now
                )
                poll_ok = bool(
                    result is not None
                    and result.ok
                    and result.change is not None
                    and result.change.how == "take_over"
                )
                if poll_ok:
                    assert at_rest is True
                    assert stream is False
        else:
            locks.tick(now)
        for robot in ROBOTS:
            view = locks.view(robot)
            before = holders[robot]
            after = view.holder_client_id
            if before is not None and after is not None and after != before:
                # hands changed from one client to another: only by take-over, at rest
                assert poll_ok, (kind, args, before, after)
            holders[robot] = after
            if view.take_over_by is not None:
                assert view.take_over_by != after
            pending[robot] = view.take_over_by
            assert (after is None) or view.available
            if after is None:
                assert view.in_grace is False
