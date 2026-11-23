"""S5, an export and a self-test beside a jog (BOARD.md rulings 174 and 175), at full length.

The same rig and the same judging as the gate test (`tests/exportrig.py`), with every round
running six kinds (the gate's five and the self-test alone), interleaved, 30 rounds by default. It
is started and recorded the way the other profiles are (`testing.md` 8.6): one result file,
``soak-S5-<UTC time>.json`` and ``.txt``, a line per criterion with PASS or FAIL.

With ``SOAK_STALLS=1`` the server also runs the per-thread stall watcher
(`tests/soak/threadstalls.py`), and the longest stall charged to each thread is put in the result.
That is a diagnostic: it sets no limit, fails nothing, and changes what is measured, so a run that
judges the criteria leaves it off.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from tests.exportrig import KINDS, Rig, Trial, judge
from tests.soak import threadstalls
from tests.soakutil import Result

PROFILE = "S5"
SOAK_KINDS = ("control", "export", "selftest", "both", "handoff")


def kind_table(trials: list[Trial]) -> list[dict[str, Any]]:
    """The figures of each kind: trials, intervals, above 35 ms, the longest, backlog rises."""
    rows = []
    for kind in KINDS:
        mine = [t for t in trials if t.kind == kind]
        values = [iv for t in mine for iv in t.all_intervals()]
        if not mine:
            continue
        rows.append(
            {
                "kind": kind,
                "trials": len(mine),
                "intervals": len(values),
                "above_35_ms": sum(1 for v in values if v > 35.0),
                "above_45_ms": sum(1 for v in values if v > 45.0),
                "longest_ms": round(max(values, default=0.0), 1),
                "backlog_rises": sum(
                    1 for t in mine if any(v > 0 for v in t.backlog_delta.values())
                ),
                "export_s_median": _median([t.export_s for t in mine if t.export_s is not None]),
            }
        )
    return rows


def _median(values: list[float]) -> float | None:
    ordered = sorted(values)
    return round(ordered[len(ordered) // 2], 3) if ordered else None


def run_s5(
    rounds: int,
    work_dir: Path,
    out_dir: Path,
    *,
    kinds: tuple[str, ...] = SOAK_KINDS,
    selftest_s: float = 10.0,
    stalls: bool | None = None,
) -> Result:
    """Run ``rounds`` rounds of ``kinds`` and return the judged result (written by the caller)."""
    if stalls is None:
        stalls = bool(os.environ.get("SOAK_STALLS"))
    previous = os.environ.get("SOAK_STALLS")
    if stalls:
        os.environ["SOAK_STALLS"] = "1"
    else:
        os.environ.pop("SOAK_STALLS", None)
    config = {
        "rounds": rounds,
        "kinds": list(kinds),
        "selftest_s": selftest_s,
        "thread_stalls": stalls,
        "robots": ["cr3 (reserve_stop_connection: true)", "cr3b (false)"],
    }
    result = Result(PROFILE, config, out_dir)
    rig = Rig(work_dir, selftest_s=selftest_s)
    trials: list[Trial] = []
    began = time.perf_counter()
    try:
        rig.start()
        trials = rig.run(rounds, kinds)
        manifest_switch_s = None
        exported = next((t for t in trials if t.export_path), None)
        if exported is not None:
            manifest = rig.manifest(exported)
            manifest_switch_s = manifest["environment"]["interpreter"]["switch_interval_s"]
        result.criteria = judge(trials, manifest_switch_s=manifest_switch_s)
    except Exception as exc:  # noqa: BLE001 - a harness error is the run's, not a criterion's
        result.harness_error = repr(exc)
        result.notes.append(f"harness error: {exc!r}")
    finally:
        result.extra["seconds"] = round(time.perf_counter() - began, 1)
        rig.close()
        if previous is None:
            os.environ.pop("SOAK_STALLS", None)
        else:
            os.environ["SOAK_STALLS"] = previous
    result.extra["kinds"] = kind_table(trials)
    result.extra["load_average_at_end"] = (
        list(os.getloadavg()) if hasattr(os, "getloadavg") else None
    )
    result.extra["trial_loads"] = [t.load for t in trials]
    result.extra["servoj_over_35_ms"] = [
        [t.kind, t.index, robot, round(v, 2)]
        for t in trials
        for robot, values in t.intervals_ms.items()
        for v in values
        if v > 35.0
    ]
    result.extra["selftest_checks"] = [
        {"kind": t.kind, "index": t.index, "checks": t.selftest_checks}
        for t in trials
        if t.selftest_checks is not None
    ]
    result.notes.append(
        f"the self-test runs {selftest_s:.0f} s, so its `duration` condition is unmet by design; "
        "only its checks are judged"
    )
    if stalls:
        report = threadstalls.read_report(work_dir / "stalls.json")
        result.extra["thread_stalls"] = report
        result.notes.extend(threadstalls.format_report(report))
    return result
