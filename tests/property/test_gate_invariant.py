"""I4 of motion.md 19 (M5 section 10.2): no ``ServoJ`` is sent while a hard gate condition fails,
in ``IDLE``, or after an abort, for any script.

``MotionLoop.tick`` is driven by random scripts (``tests/looputil.py``): starts, heartbeats, ends,
every hard row of the readiness gate held for random spans, missing and stale samples, aborts at
any tick, a motion link lost and restored, stalls and clock jitter. The checker treats a tick whose
gate fails hard (or before which an abort was posted) as the start of silence that only a new
stream ends; a send outside every stream is a send in ``IDLE``. It is shown to report each kind.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from tests.looputil import (
    GATE_CHOICES,
    HOME,
    Event,
    StartSpec,
    check_outcome,
    parse_servoj,
    run_script,
    scripts,
)


@settings(max_examples=150)
@given(
    script=scripts(
        disruptions=("gate", "gate", "abort", "link", "end_mine", "stall", "jitter"),
        max_blocks=6,
    )
)
def test_nothing_is_sent_on_a_hard_failure_in_idle_or_after_an_abort(script) -> None:
    outcome = run_script(script)
    problems = check_outcome(outcome)
    assert problems == [], problems[:5]


@settings(max_examples=60)
@given(
    gate=st.sampled_from(GATE_CHOICES),
    at=st.integers(0, 60),
    span=st.integers(1, 80),
    fraction=st.sampled_from([0.05, 0.25, 1.0]),
    joint=st.integers(0, 5),
)
def test_a_gate_failure_at_any_tick_of_a_jog(gate, at, span, fraction, joint) -> None:
    script = [
        Event(start=StartSpec(kind="jog", joint=joint, fraction=fraction, direction=1))
        if k == 0
        else Event(heartbeat_age_ms=0.0)
        for k in range(90)
    ]
    for k in range(at, min(90, at + span)):
        script[k].gate = gate
    outcome = run_script(script)
    assert check_outcome(outcome) == []
    if gate not in ("stale", "latched") and at < 60:
        # The stream ended by the failure tick at the latest.
        assert all(no < at for no, _ in outcome.rig.sends)


@settings(max_examples=40)
@given(script=scripts(disruptions=("abort",), max_blocks=4))
def test_with_only_idle_and_aborts_every_send_belongs_to_a_stream(script) -> None:
    outcome = run_script(script)
    assert check_outcome(outcome) == []


def test_idle_ticks_send_nothing() -> None:
    outcome = run_script([Event(dt_ms=dt) for dt in (30, 12, 200, 30, 90)] * 20, tail=0)
    assert outcome.rig.sink.sent == []


# -- the checker can fail --------------------------------------------------------------------------


def _jog_outcome(**changes) -> object:
    script = [Event(start=StartSpec(kind="jog", joint=1, fraction=0.5))] + [
        Event(heartbeat_age_ms=0.0) for _ in range(20)
    ]
    for k, v in changes.items():
        setattr(
            script[int(k[1:])], "gate" if v != "abort" else "abort", v if v != "abort" else True
        )
    return run_script(script, tail=40)


def test_the_checker_reports_a_send_after_a_hard_failure() -> None:
    outcome = _jog_outcome(t8="not_enabled")
    assert check_outcome(outcome) == []
    outcome.rig.log[9].sent.append(outcome.rig.targets[0])  # type: ignore[attr-defined]
    assert any(p.startswith("I4") for p in check_outcome(outcome))  # type: ignore[arg-type]


def test_the_checker_reports_a_send_after_an_abort() -> None:
    outcome = _jog_outcome(t6="abort")
    assert check_outcome(outcome) == []
    outcome.rig.log[12].sent.append(outcome.rig.targets[0])  # type: ignore[attr-defined]
    assert any(p.startswith("I4") for p in check_outcome(outcome))  # type: ignore[arg-type]


def test_the_checker_reports_a_send_in_idle() -> None:
    outcome = run_script([Event() for _ in range(10)], tail=0)
    outcome.rig.log[4].sent.append(parse_servoj(_command(HOME)))
    assert any(p.startswith("I4") for p in check_outcome(outcome))


def _command(q: tuple[float, ...]) -> str:
    joints = ",".join(f"{x:.6f}" for x in q)
    return f"ServoJ({joints},t=0.100,lookahead_time=50.0,gain=500.0)"
