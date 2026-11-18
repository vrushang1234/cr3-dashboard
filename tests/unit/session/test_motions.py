"""T5.4 for ``backend/session/motions.py`` (session.md 6; M5 5.1; rulings 35 to 37).

Acceptance (2) one motion per robot and no id accepted twice while it is remembered (ruling 36
bounds the memory at the most recent 4096 well-formed starts); (3) ``effective_ns`` with
constructed clocks, and the burst property; (4) the registry never holds a finished motion,
checked against a model written here. ``begin``'s own order (a reused id before
``motion_active``, ruling 35) is here; the full refusal order of a ``motion_start``
(lock, sync, lateness, then ``begin``, then the plan token) runs through the web layer and is
tested with T5.11.
"""

from __future__ import annotations

import math
import subprocess
import sys
from collections import deque
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.session.motions import (
    MOTION_START_MAX_AGE_MS,
    RECENT_MOTION_IDS,
    MotionRegistry,
    effective_ns,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
MS = 1_000_000


def test_constants() -> None:
    assert MOTION_START_MAX_AGE_MS == 150.0
    assert RECENT_MOTION_IDS == 4096


# -- effective_ns ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("t_rx", "age_ms", "expected"),
    [
        (1_000_000_000, 0.0, 1_000_000_000),
        (1_000_000_000, 150.0, 850_000_000),
        (1_000_000_000, 2.5, 997_500_000),  # whole nanoseconds: no extra rounding
        (1_000_000_000, 0.5, 999_500_000),
        (1_000_000_000, 2.0**-21, 999_999_999),  # 0.477 ns rounds up to 1 ns
        (1_000_000_000, 0.25 + 2.0**-30, 999_750_000 - 1),  # 250000.00093 ns -> 250001
        (1_000_000_000, -0.0, 1_000_000_000),
        (2**60 + 7, 0.5, 2**60 + 7 - 500_000),  # beyond float precision: integer arithmetic
        (5, 0.0, 5),
    ],
)
def test_effective_ns_literal(t_rx: int, age_ms: float, expected: int) -> None:
    got = effective_ns(t_rx, age_ms)
    assert type(got) is int
    assert got == expected


def test_effective_ns_accepts_an_integer_age() -> None:
    assert effective_ns(10 * MS, 3) == 7 * MS


@pytest.mark.parametrize("age_ms", [math.nan, math.inf, -math.inf, -0.001, -150.0])
def test_effective_ns_refuses_an_age_that_is_not_a_finite_non_negative_number(
    age_ms: float,
) -> None:
    with pytest.raises(ValueError, match=r"."):
        effective_ns(1_000_000_000, age_ms)


@pytest.mark.parametrize("t_rx", [1e9, "1000000000", None])
def test_effective_ns_refuses_a_receive_time_that_is_not_an_int(t_rx: Any) -> None:
    with pytest.raises(TypeError, match=r"."):
        effective_ns(t_rx, 1.0)


@given(
    t_rx=st.integers(min_value=0, max_value=2**62),
    age_ms=st.floats(min_value=0.0, max_value=1e7, allow_nan=False, allow_infinity=False),
)
def test_effective_ns_is_the_exact_difference_rounded_towards_the_past(
    t_rx: int, age_ms: float
) -> None:
    got = effective_ns(t_rx, age_ms)
    exact = Fraction(t_rx) - Fraction(age_ms) * MS
    assert got <= exact  # never later than the exact difference: never extends a motion
    assert got > exact - 1  # and by less than one nanosecond


@settings(max_examples=200)
@given(
    offset_ms=st.floats(-1e6, 1e6),
    gaps_ns=st.lists(st.integers(1 * MS, 200 * MS), min_size=1, max_size=30),
    stall_ns=st.integers(0, 3_000 * MS),
    jitter_ns=st.lists(st.integers(0, 5 * MS), min_size=30, max_size=30),
)
def test_heartbeats_delivered_in_a_burst_after_a_stall_extend_nothing(
    offset_ms: float, gaps_ns: list[int], stall_ns: int, jitter_ns: list[int]
) -> None:
    # A tab sends heartbeats at true server-clock times; the first arrives at once (it sets the
    # clock base), the others are held by a stall and delivered together. The web layer's age
    # (session.md 4: off = receive - t_ms, base = min(off), age = off - base) is computed here as
    # it would be; every effective time must be no later than the true send time.
    t0 = 5_000_000 * MS
    send = [t0]
    for gap in gaps_ns:
        send.append(send[-1] + gap)
    t_ms = [s / MS + offset_ms for s in send]  # the tab's performance.now()
    burst_at = send[-1] + stall_ns
    receive = [send[0]] + [burst_at + jitter_ns[i] for i in range(len(send) - 1)]
    offs = [r / MS - t for r, t in zip(receive, t_ms, strict=True)]
    base = min(offs)
    alive = None
    for i, (r, off) in enumerate(zip(receive, offs, strict=True)):
        age_ms = max(0.0, off - base)
        eff = effective_ns(r, age_ms)
        # Float ms arithmetic in the model can be off by a fraction of a microsecond at these
        # magnitudes; allow that much and no more.
        assert eff <= send[i] + 1_000, (i, eff - send[i])
        alive = eff if alive is None else max(alive, eff)
    assert alive is not None
    assert alive <= send[-1] + 1_000  # the burst never makes the motion look younger


# -- the registry ----------------------------------------------------------------------------------


def test_begin_registers_one_motion_per_robot() -> None:
    reg = MotionRegistry()
    assert reg.active("r1") is None
    assert reg.begin("r1", "m1", "c1", hold=True) is None
    assert reg.active("r1") == ("m1", "c1", True)
    assert reg.begin("r1", "m2", "c1", hold=True) == "motion_active"
    assert reg.begin("r1", "m3", "c2", hold=False) == "motion_active"
    assert reg.active("r1") == ("m1", "c1", True)  # unchanged by the refusals
    assert reg.begin("r2", "m4", "c2", hold=False) is None  # another robot is independent
    assert reg.active("r2") == ("m4", "c2", False)


def test_an_id_is_never_accepted_twice_while_remembered() -> None:
    reg = MotionRegistry()
    assert reg.begin("r1", "m1", "c1", hold=True) is None
    reg.finish("r1", "m1")
    assert reg.active("r1") is None
    assert reg.begin("r1", "m1", "c1", hold=True) == "bad_message"
    assert reg.begin("r2", "m1", "c1", hold=True) == "bad_message"  # on any robot
    assert reg.begin("r1", "m1", "c9", hold=False) == "bad_message"  # from any client
    assert reg.active("r1") is None
    assert reg.active("r2") is None


def test_a_refused_starts_id_is_remembered_too() -> None:
    reg = MotionRegistry()
    assert reg.begin("r1", "m1", "c1", hold=True) is None
    assert reg.begin("r1", "m2", "c1", hold=True) == "motion_active"
    reg.finish("r1", "m1")
    assert reg.begin("r1", "m2", "c1", hold=True) == "bad_message"


def test_a_reused_id_is_checked_before_motion_active() -> None:
    # Ruling 35: begin keeps its own order, the reused id first.
    reg = MotionRegistry()
    assert reg.begin("r1", "old", "c1", hold=True) is None
    reg.finish("r1", "old")
    assert reg.begin("r1", "m1", "c1", hold=True) is None
    assert reg.begin("r1", "old", "c2", hold=True) == "bad_message"
    assert reg.begin("r1", "m1", "c2", hold=True) == "bad_message"  # the active one's own id


@pytest.mark.parametrize(
    ("robot", "motion", "client", "hold"),
    [
        ("", "m", "c", True),
        ("r", "", "c", True),
        ("r", "m", "", True),
        (None, "m", "c", True),
        ("r", 5, "c", True),
        ("r", "m", None, True),
        ("r", "m", "c", 1),
        ("r", "m", "c", None),
        ("r", "m", "c", "yes"),
    ],
)
def test_malformed_arguments_answer_bad_message_and_register_nothing(
    robot: Any, motion: Any, client: Any, hold: Any
) -> None:
    # Ruling 37.
    reg = MotionRegistry()
    assert reg.begin(robot, motion, client, hold=hold) == "bad_message"
    assert reg.active("r") is None
    assert reg.owned_by("c") == ()


def test_a_malformed_starts_id_is_not_remembered() -> None:
    # Ruling 36 remembers well-formed starts only.
    reg = MotionRegistry()
    assert reg.begin("r1", "m1", "", hold=True) == "bad_message"
    assert reg.begin("r1", "m1", "c1", hold=True) is None


def test_owned_by_lists_every_motion_of_a_client_ordered_by_robot() -> None:
    reg = MotionRegistry()
    assert reg.owned_by("c1") == ()
    assert reg.begin("r3", "a", "c1", hold=True) is None
    assert reg.begin("r1", "b", "c1", hold=False) is None
    assert reg.begin("r2", "c", "c2", hold=True) is None
    assert reg.owned_by("c1") == (("r1", "b"), ("r3", "a"))
    assert reg.owned_by("c2") == (("r2", "c"),)
    assert reg.owned_by("c3") == ()
    reg.finish("r1", "b")
    assert reg.owned_by("c1") == (("r3", "a"),)


def test_finish_removes_only_the_motion_it_names() -> None:
    reg = MotionRegistry()
    assert reg.begin("r1", "m1", "c1", hold=True) is None
    reg.finish("r1", "m2")  # another id
    reg.finish("r2", "m1")  # another robot
    reg.finish("nobody", "x")  # unknown robot
    assert reg.active("r1") == ("m1", "c1", True)
    reg.finish("r1", "m1")
    assert reg.active("r1") is None
    reg.finish("r1", "m1")  # idempotent
    assert reg.active("r1") is None
    assert reg.begin("r1", "m3", "c1", hold=True) is None  # the robot is free again


def test_the_oldest_id_is_forgotten_after_4096_newer_well_formed_starts() -> None:
    # Ruling 36: ids of the most recent 4096 well-formed starts, oldest forgotten first.
    reg = MotionRegistry()
    assert reg.begin("r1", "id-0", "c", hold=True) is None
    reg.finish("r1", "id-0")
    for k in range(1, RECENT_MOTION_IDS):  # 4095 more: id-0 is still among the last 4096
        assert reg.begin("r1", f"id-{k}", "c", hold=True) is None
        reg.finish("r1", f"id-{k}")
    assert reg.begin("r2", "id-0", "c", hold=True) == "bad_message"

    reg = MotionRegistry()
    for k in range(RECENT_MOTION_IDS + 1):  # id-0 and 4096 newer
        assert reg.begin("r1", f"id-{k}", "c", hold=True) is None
        reg.finish("r1", f"id-{k}")
    assert reg.begin("r2", "id-0", "c", hold=True) is None
    reg.finish("r2", "id-0")
    assert reg.begin("r2", f"id-{RECENT_MOTION_IDS}", "c", hold=True) == "bad_message"


def test_refused_starts_count_towards_the_most_recent() -> None:
    reg = MotionRegistry()
    assert reg.begin("r1", "first", "c", hold=True) is None
    reg.finish("r1", "first")
    assert reg.begin("r1", "holder", "c", hold=True) is None  # 2 starts so far
    for k in range(RECENT_MOTION_IDS - 1):  # refused, well formed: 4095 more
        assert reg.begin("r1", f"x-{k}", "c", hold=True) == "motion_active"
    assert reg.begin("r2", "first", "c", hold=True) is None  # pushed out by refused starts


def test_an_active_motions_id_is_never_forgotten() -> None:
    reg = MotionRegistry()
    assert reg.begin("rA", "keep", "c", hold=True) is None
    for k in range(RECENT_MOTION_IDS + 100):
        assert reg.begin("rB", f"id-{k}", "c", hold=True) is None
        reg.finish("rB", f"id-{k}")
    assert reg.begin("rC", "keep", "c", hold=True) == "bad_message"
    assert reg.active("rA") == ("keep", "c", True)


# A model of the registry: the specification, written plainly.
class Model:
    def __init__(self) -> None:
        self.active: dict[str, tuple[str, str, bool]] = {}
        self.recent: deque[str] = deque()

    def begin(self, robot: str, motion: str, client: str, hold: bool) -> str | None:
        reused = motion in self.recent or any(m == motion for m, _, _ in self.active.values())
        self.recent.append(motion)
        while len(self.recent) > RECENT_MOTION_IDS:
            self.recent.popleft()
        if reused:
            return "bad_message"
        if robot in self.active:
            return "motion_active"
        self.active[robot] = (motion, client, hold)
        return None

    def finish(self, robot: str, motion: str) -> None:
        if robot in self.active and self.active[robot][0] == motion:
            del self.active[robot]


ROBOTS = ["r1", "r2", "r3"]
CLIENTS = ["c1", "c2", "c3"]
op = st.one_of(
    st.tuples(
        st.just("begin"),
        st.sampled_from(ROBOTS),
        st.integers(0, 40).map(lambda i: f"m{i}"),
        st.sampled_from(CLIENTS),
        st.booleans(),
    ),
    st.tuples(
        st.just("finish"),
        st.sampled_from(ROBOTS),
        st.integers(0, 40).map(lambda i: f"m{i}"),
        st.just(""),
        st.just(False),
    ),
)


@settings(max_examples=300)
@given(st.lists(op, max_size=120))
def test_the_registry_matches_the_model(ops: list[tuple[str, str, str, str, bool]]) -> None:
    reg, model = MotionRegistry(), Model()
    accepted: set[str] = set()
    for kind, robot, motion, client, hold in ops:
        if kind == "begin":
            got = reg.begin(robot, motion, client, hold=hold)
            assert got == model.begin(robot, motion, client, hold)
            if got is None:
                assert motion not in accepted  # never accepted twice (no id is forgotten here)
                accepted.add(motion)
        else:
            reg.finish(robot, motion)
            model.finish(robot, motion)
        for r in ROBOTS:
            assert reg.active(r) == model.active.get(r)
        for c in CLIENTS:
            expected = tuple(
                sorted((r, m) for r, (m, owner, _) in model.active.items() if owner == c)
            )
            assert reg.owned_by(c) == expected
        # One motion per robot, and nothing finished is held.
        assert len({m for m, _, _ in model.active.values()}) == len(model.active)


def test_motions_imports_with_the_standard_library_alone() -> None:
    script = (
        "import importlib, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "importlib.import_module('backend.session.motions')\n"
        "files = {getattr(m, '__file__', None) or '' for m in sys.modules.values()}\n"
        "bad = sorted(f for f in files if 'site-packages' in f or 'dist-packages' in f)\n"
        "print('BAD=' + repr(bad))\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "BAD=[]" in result.stdout
