"""S5, an export and a self-test beside a jog, at full length (BOARD.md rulings 174 and 175), and
the per-thread stall watcher (ruling 175(c)).

    python -m pytest tests/soak/test_export_beside_jog.py -m soak -n 0 -p no:cacheprovider

``EXPORT_ROUNDS`` (30) rounds of each of the five kinds (control, export, self-test, self-test and
export together, handoff), interleaved; ``SOAK_OUT`` names the folder of the result
(``data/soak/``); ``SOAK_STALLS=1`` adds the per-thread stall watcher to the server, which reports
the longest stall charged to each thread and judges nothing (off by default: it changes what is
measured). The result is ``soak-S5-<UTC time>.json`` and ``.txt`` with a line per criterion, PASS
or FAIL (`testing.md` 8.6).

The gate runs the cheap checks below (the judging goes from PASS to FAIL by one change to the
data; the watcher names the thread that stalled the process) and `test_s5_gate`, a short run of the
whole harness with the watcher on, so that none of it can rot.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.exportrig import KINDS, Trial, judge
from tests.soak import threadstalls
from tests.soak.exportprofile import run_s5
from tests.soakutil import REPO_ROOT

# -- the soak ----------------------------------------------------------------------------------


@pytest.mark.soak
@pytest.mark.timeout(60 * 60 * 6)
def test_s5_soak(tmp_path: Path) -> None:
    rounds = int(os.environ.get("EXPORT_ROUNDS", "30"))
    out = Path(os.environ.get("SOAK_OUT", str(REPO_ROOT / "data" / "soak")))
    result = run_s5(rounds, tmp_path / "server", out)
    path = result.write()
    print(f"\nS5 {result.verdict}: {path}")
    for c in result.criteria:
        print(f"{c.number:>3} {c.status:<10} {c.figure}: {c.measured}")
    for row in result.extra["kinds"]:
        print(row)
    assert result.harness_error is None


# -- the gate: the harness cannot rot ----------------------------------------------------------


@pytest.mark.slow
@pytest.mark.timeout(300)
def test_s5_gate(tmp_path: Path) -> None:
    """One round of two kinds with the watcher on: the run completes, every criterion is
    computed, the result file is complete and the watcher's report is in it."""
    result = run_s5(
        1, tmp_path / "server", tmp_path / "out", kinds=("control", "export"), stalls=True
    )
    assert result.harness_error is None, result.notes
    path = result.write()
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["profile"] == "S5"
    assert [c["number"] for c in doc["criteria"]] == [1, 2, 3, 4, 5, 6, 7]
    # a short run has no self-test: criteria 4 and 5 cannot be measured, they are not PASS
    by_number = {c["number"]: c["status"] for c in doc["criteria"]}
    assert by_number[4] == by_number[5] == "INCOMPLETE"
    assert doc["verdict"] == "INCOMPLETE"
    assert path.with_suffix(".txt").is_file()
    assert [row["kind"] for row in doc["extra"]["kinds"]] == ["control", "export"]
    report = doc["extra"]["thread_stalls"]
    assert report is not None
    assert report["supported"] is True
    assert report["wakes"] > 100
    assert any("thread stalls" in note for note in doc["notes"])


# -- the judging, on synthetic trials ----------------------------------------------------------


def _trial(kind: str, index: int = 0) -> Trial:
    trial = Trial(kind, index)
    trial.intervals_ms = {"cr3": [30.0 + (i % 3) * 0.2 for i in range(400)], "cr3b": [30.1] * 400}
    trial.backlog_delta = {"cr3": 0, "cr3b": 0}
    if kind in ("selftest", "both"):
        trial.selftest_checks = [
            {"name": "tick_late_fraction", "value": 0.0, "passed": True},
            {"name": "publish_gap_max_ms", "value": 11.0, "passed": True},
            {"name": "backlog_events", "value": 0.0, "passed": True},
        ]
    if kind in ("export", "both"):
        trial.export_status = 201
    if kind == "handoff":
        trial.trim_seen = True
    return trial


def good() -> list[Trial]:
    return [_trial(kind) for kind in KINDS]


def _status(trials: list[Trial], number: int, manifest: float | None = 0.0005) -> str:
    return {c.number: c.status for c in judge(trials, manifest_switch_s=manifest)}[number]


def _of(trials: list[Trial], kind: str) -> Trial:
    return next(t for t in trials if t.kind == kind)


def test_good_data_passes_every_criterion() -> None:
    assert {c.status for c in judge(good(), manifest_switch_s=0.0005)} == {"PASS"}


def test_a_backlog_event_in_any_trial_fails_criterion_1() -> None:
    trials = good()
    _of(trials, "handoff").backlog_delta["cr3b"] = 1
    assert _status(trials, 1) == "FAIL"


def test_intervals_above_35_ms_beyond_the_controls_fail_criterion_2() -> None:
    trials = good()
    _of(trials, "export").intervals_ms["cr3"][5] = 36.0
    assert _status(trials, 2) == "FAIL"
    # the same count in the control lets every kind have that many
    _of(trials, "control").intervals_ms["cr3"][5] = 36.0
    assert _status(trials, 2) == "PASS"


def test_the_allowance_is_a_tenth_of_one_percent_of_the_kinds_intervals() -> None:
    trials = good()
    export = _of(trials, "export")
    export.intervals_ms["cr3"] = [30.0] * 2000
    export.intervals_ms["cr3b"] = [30.0] * 2000
    export.intervals_ms["cr3"][5] = 36.0  # 1 of 4,000: allowed, 4 would be
    assert _status(trials, 2) == "PASS"
    for k in range(5):
        export.intervals_ms["cr3"][10 + k] = 36.0
    assert _status(trials, 2) == "FAIL"


def test_an_interval_above_45_ms_fails_criterion_3() -> None:
    trials = good()
    _of(trials, "control").intervals_ms["cr3b"][0] = 45.5
    assert _status(trials, 3) == "FAIL"


def test_a_failed_check_other_than_the_late_fraction_fails_criterion_4() -> None:
    trials = good()
    both = _of(trials, "both")
    assert both.selftest_checks is not None
    both.selftest_checks[0]["passed"] = False  # tick_late_fraction: allowed
    assert _status(trials, 4) == "PASS"
    both.selftest_checks[2]["passed"] = False  # backlog_events
    assert _status(trials, 4) == "FAIL"


def test_a_publish_gap_above_30_ms_fails_criterion_5() -> None:
    trials = good()
    both = _of(trials, "both")
    assert both.selftest_checks is not None
    both.selftest_checks[1]["value"] = 30.5
    assert _status(trials, 5) == "FAIL"


def test_a_trial_that_did_not_do_its_action_fails_criterion_6() -> None:
    trials = good()
    _of(trials, "handoff").trim_seen = False
    assert _status(trials, 6) == "FAIL"
    trials = good()
    _of(trials, "export").export_status = 500
    assert _status(trials, 6) == "FAIL"
    trials = good()
    _of(trials, "control").errors.append("end cr3: boom")
    assert _status(trials, 6) == "FAIL"


def test_a_switch_interval_other_than_half_a_millisecond_fails_criterion_7() -> None:
    assert _status(good(), 7, manifest=0.005) == "FAIL"


def test_what_cannot_be_measured_is_incomplete_never_pass() -> None:
    trials = [t for t in good() if t.kind not in ("selftest", "both")]
    assert _status(trials, 4) == "INCOMPLETE"
    assert _status(trials, 5) == "INCOMPLETE"
    assert (
        _status([t for t in good() if t.kind != "control"], 2) == "FAIL"
    )  # no control to judge by


# -- the per-thread stall watcher (a diagnostic: it reports, it judges nothing) ----------------

_CHILD = textwrap.dedent(
    """
    import importlib.util, random, sys, threading, time
    spec = importlib.util.spec_from_file_location("ts", sys.argv[1])
    ts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ts)
    ts.start(sys.argv[2])

    def hog():
        data = list(range(600_000))
        random.Random(1).shuffle(data)
        time.sleep(1.5)
        data.sort()  # one call that keeps the interpreter for a few tens of ms

    t = threading.Thread(target=hog, name="the-hog")
    t.start()
    t.join()
    time.sleep(1.6)  # the report is written every second
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a per-thread CPU clock")
@pytest.mark.timeout(60)
def test_the_watcher_charges_a_long_call_to_the_thread_that_made_it(tmp_path: Path) -> None:
    report_path = tmp_path / "stalls.json"
    subprocess.run(
        [sys.executable, "-c", _CHILD, str(Path(threadstalls.__file__)), str(report_path)],
        check=True,
        timeout=40,
    )
    doc = threadstalls.read_report(report_path)
    assert doc is not None
    assert doc["supported"] is True
    assert "the-hog" in doc["threads"], doc
    assert doc["threads"]["the-hog"]["longest_ms"] >= 10.0
    assert threadstalls.WATCHER_NAME not in doc["threads"]
    lines = threadstalls.format_report(doc)
    assert any("the-hog" in line for line in lines)


def test_the_watcher_has_no_limit_and_no_verdict() -> None:
    """It reports: nothing in the module returns a pass or a fail, and a report with a stall of
    any length formats without complaint."""
    doc = {
        "supported": True,
        "min_late_ms": 2.0,
        "wakes": 10,
        "span_s": 1.0,
        "threads": {"slow": {"longest_ms": 9999.0, "stalls": 1, "total_ms": 9999.0}},
    }
    assert "slow" in "\n".join(threadstalls.format_report(doc))
    assert threadstalls.format_report(None) == ["thread stalls: no report was written"]
    public = [n for n in dir(threadstalls) if not n.startswith("_")]
    assert not [n for n in public if n.startswith(("check", "judge", "assert", "limit"))]
