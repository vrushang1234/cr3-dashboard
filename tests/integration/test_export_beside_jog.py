"""A diagnostics export and the timing self-test must not disturb a jog (BOARD.md rulings 160(c),
174 and 175; `core.md` 1 "Interpreter", 12 and 13).

The rig is `tests/exportrig.py`: a real server as a child process with two fake robots, a seeded
"full day" of data (logs of 10 and 6 MB, motion records of 3.9 MiB, 100 recordings a robot), both
robots jogging and recording. Four kinds of trial, `ROUNDS` rounds of them in this order: a jog
alone (control), an export during the jog, a self-test and an export started together, and a
"handoff" (the other robot's jog ends and its record makes the store trim a motion-record file
just under 4 MiB, inside the first robot's jog).

Every assertion is against the same run's control, never against a count written down here: no
increase of `backlog_events` in any trial; the `ServoJ` arrival intervals above 35 ms of each kind
at most the control's count plus 0.1 % of that kind's intervals (arrival times are the fake robot's
own, the control line's `received` reply); the longest interval at most 45 ms; the self-test
beside an export fails no check but `tick_late_fraction`; its `publish_gap_max_ms` at most 30 ms;
and the diagnostics manifest of an export of the running server names the switch interval
of 0.5 ms.

Proven by breaking the product: the interpreter's switch interval back at CPython's 5 ms
(`SWITCH_INTERVAL_S` in `backend/core/platform_support.py`, catalogue B204). One round is enough:
the broken product was run ten times at one round (this machine, other work on it, load 1 to 11)
and failed in all ten, each time on the intervals above 35 ms (criterion 2: 1 to 7 of 392 in the
export trial against none in the control), on the backlog events (criterion 1) and on the
self-test's checks (criterion 4); on the longest interval (3) in 4 runs and on the publication gap
(5) in 9. A second round was not needed, so it is not run. The other break asked for, a whole-file
call back in the motion-record trim, is NOT caught here: with the trim's old split-and-join put
back, 20 handoff trials in ten runs had no interval above 31.6 ms. The trim's result is the unit
test's (`tests/unit/core/test_motion_records_trim.py`).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.exportrig import Rig, judge, report

# Chosen from the ten runs of the broken product (see the module docstring).
ROUNDS = 1
GATE_KINDS = ("control", "export", "both", "handoff")


@pytest.mark.serial  # a: bounds in milliseconds on the motion loop's timing beside an export
@pytest.mark.timeout(240)
def test_an_export_and_a_self_test_beside_a_jog_do_not_disturb_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "rig")
    rig.start()
    try:
        trials = rig.run(ROUNDS, GATE_KINDS)
        exported = next(t for t in trials if t.export_path)
        manifest = rig.manifest(exported)
    finally:
        rc = rig.close()
    switch_s = manifest["environment"]["interpreter"]["switch_interval_s"]
    criteria = judge(trials, manifest_switch_s=switch_s)
    loads = [t.load for t in trials]
    failed = [c for c in criteria if c.status != "PASS"]
    assert not failed, f"{report(criteria)}\nload averages at the start of each trial: {loads}"
    assert rc in (0, None), f"the server ended with {rc}"
