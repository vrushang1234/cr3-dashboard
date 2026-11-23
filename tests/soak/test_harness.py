"""The harness's cheap self-tests (in the gate): the arithmetic, the judging of S1's 25 criteria on
synthetic data (each criterion goes from PASS to FAIL by one change to the data), the result
file's fields, and that a criterion that cannot be measured is INCOMPLETE, never PASS.

The end-to-end proofs (a real leak in a real server) are in `tests/soak/test_inject.py`.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from tests.soakutil import (
    Criterion,
    Result,
    SoakParams,
    judge_s1,
    median,
    percentile,
    recordings_shown_max,
    slope,
    verdict_of,
)

PARAMS = SoakParams(minutes=480.0, warmup_min=30.0, sample_s=60.0, hour_s=3600.0)
HEALTH = {
    "packet_rate_hz": 125.0,
    "backlog_events": 0,
    "resync_events": 0,
    "timestamp_regressions": 0,
    "recorder_dropped_rows": 0,
}


def good_data() -> dict[str, Any]:
    samples = []
    for k in range(481):
        t = k * 60.0
        samples.append(
            {
                "t_s": t,
                "idle": k % 5 == 0,
                "rss_mb": 200.0 + (k % 3) * 0.1,
                "thread_names": ["MainThread", "a", "b"],
                "threads": 3,
                "fds": 30,
                "sockets": 12,
                "heap_mb": 20.0,
                "dom_nodes": 5000,
                "fake": {"cr3": {"connections_open": {"dashboard": 2}}},
                "health": {"cr3": dict(HEALTH)},
                "dirs": {"logs": {"bytes": 1_000_000, "files": 2}},
            }
        )
    arrivals = {
        "cr3": [
            {"t_s": float(i * 24), "interval_ms": 30.0 + (i % 2) * 0.1, "disturbed": False}
            for i in range(1200)
        ]
    }
    jogs = [{"robot": "cr3", "n": 100, "duration_ms": 99 * 30.0, "disturbed": False}]
    disturbances = [
        {
            "robot": "cr3",
            "name": "dashboard_dropped",
            "t_s": 600.0,
            "end_t_s": 603.0,
            "drops_link": True,
            "recovered": True,
            "recover_s": 4.0,
        }
    ]
    selftests = [
        {"verdict": "pass", "tick_late_fraction": 0.0},
        {"verdict": "pass", "tick_late_fraction": 0.0},
    ]
    log = {"bad_error_lines": 0, "tracebacks": 0}
    run = {
        "reached_s": 28800.0,
        "harness_error": None,
        "console_errors": 0,
        "unasked_reloads": 0,
        "unasked_latches": 0,
        "other_robot_problems": [],
        "unmodelled_commands": [],
        "gripper_forbidden_writes": 0,
        "max_masters_at_idle": 1,
        "servoj_while_dragging": 0,
        "record_file_max_bytes": 1000,
        "backups_max_files": 3,
    }
    return {
        "samples": samples,
        "arrivals": arrivals,
        "jogs": jogs,
        "disturbances": disturbances,
        "selftests": selftests,
        "log": log,
        "run": run,
    }


def judge(data: dict[str, Any]) -> dict[int, Criterion]:
    out = judge_s1(
        data["samples"],
        data["arrivals"],
        data["jogs"],
        data["disturbances"],
        data["selftests"],
        data["log"],
        PARAMS,
        data["run"],
    )
    return {c.number: c for c in out}


def test_statistics() -> None:
    assert slope([0, 1, 2, 3], [1, 3, 5, 7]) == 2.0
    assert slope([0, 1], [1, 2]) is None
    assert median([3, 1, 2]) == 2
    assert percentile(list(range(1, 1001)), 0.999) == 999
    assert median([]) is None


def test_good_data_passes_all_25() -> None:
    result = judge(good_data())
    assert sorted(result) == list(range(1, 26))
    bad = {
        n: (c.status, c.measured) for n, c in result.items() if c.status not in ("PASS", "REPORTED")
    }
    assert bad == {}
    assert result[24].status == "REPORTED"
    assert verdict_of(list(result.values())) == "PASS"


def _fail(mutate: Any, number: int) -> None:
    data = copy.deepcopy(good_data())
    mutate(data)
    result = judge(data)
    assert result[number].status == "FAIL", (number, result[number])
    assert verdict_of(list(result.values())) == "FAIL"


def test_each_criterion_can_fail() -> None:
    """The break that proves each criterion, by one change to otherwise good data."""

    def memory(d: dict[str, Any]) -> None:
        for s in d["samples"]:
            s["rss_mb"] += s["t_s"] / 3600.0 * 5.0  # 5 MB per hour

    _fail(memory, 1)

    def step(d: dict[str, Any]) -> None:
        for s in d["samples"]:
            if s["t_s"] >= 20000.0:
                s["rss_mb"] += 25.0

    _fail(step, 2)

    def threads(d: dict[str, Any]) -> None:
        d["samples"][-1]["thread_names"] = [*d["samples"][-1]["thread_names"], "leak-1"]

    _fail(threads, 3)

    def fds(d: dict[str, Any]) -> None:
        for s in d["samples"]:
            if s["t_s"] > 20000.0:
                s["fds"] = 40

    _fail(fds, 4)

    def sockets(d: dict[str, Any]) -> None:
        d["samples"][-1]["sockets"] = 13

    _fail(sockets, 5)

    def heap(d: dict[str, Any]) -> None:
        for s in d["samples"]:
            s["heap_mb"] = 20.0 + s["t_s"] / 3600.0 * 3.0

    _fail(heap, 6)

    def dom(d: dict[str, Any]) -> None:
        d["samples"][-1]["dom_nodes"] = 9000

    _fail(dom, 7)
    _fail(lambda d: d["run"].update(console_errors=2), 8)

    def median_off(d: dict[str, Any]) -> None:
        for a in d["arrivals"]["cr3"]:
            a["interval_ms"] += 1.0

    _fail(median_off, 9)

    def late(d: dict[str, Any]) -> None:
        for a in d["arrivals"]["cr3"][:5]:
            a["interval_ms"] = 60.0

    _fail(late, 10)

    def drift(d: dict[str, Any]) -> None:
        for a in d["arrivals"]["cr3"]:
            if a["t_s"] >= 25000.0:
                a["interval_ms"] += 0.4  # the last hour's median is 0.4 ms above the first's

    _fail(drift, 11)
    _fail(lambda d: d["jogs"].append({"n": 100, "duration_ms": 99 * 30.0 + 9.0}), 12)
    _fail(lambda d: d["selftests"].append({"verdict": "fail", "tick_late_fraction": 0.0}), 13)
    _fail(lambda d: d["samples"][3]["health"]["cr3"].update(packet_rate_hz=100.0), 14)
    _fail(lambda d: d["samples"][30]["health"]["cr3"].update(backlog_events=1), 15)
    _fail(lambda d: d["disturbances"][0].update(recovered=False), 16)
    _fail(lambda d: d["run"].update(unasked_latches=1), 17)
    _fail(lambda d: d["run"].update(other_robot_problems=["cr3b gap 60 ms"]), 18)
    _fail(lambda d: d["run"].update(unmodelled_commands=[["foo"]]), 19)
    _fail(lambda d: d["log"].update(bad_error_lines=1), 20)
    _fail(lambda d: d["samples"][5]["dirs"]["logs"].update(bytes=70_000_000), 21)
    _fail(lambda d: d["run"].update(record_file_max_bytes=5_000_000), 22)
    _fail(lambda d: d["run"].update(backups_max_files=11), 23)
    _fail(lambda d: d["run"].update(reached_s=1000.0), 25)
    _fail(lambda d: d["run"].update(harness_error="boom"), 25)


def test_a_backlog_event_near_a_disturbance_is_allowed() -> None:
    data = good_data()
    data["samples"][10]["health"]["cr3"]["backlog_events"] = 1  # t = 600, the disturbance's
    data["samples"][10]["health"]["cr3"]["resync_events"] = 1
    for s in data["samples"][10:]:
        s["health"]["cr3"].update(backlog_events=1, resync_events=1)
    assert judge(data)[15].status == "PASS"


def test_what_cannot_be_measured_is_incomplete_never_pass() -> None:
    data = good_data()
    data["arrivals"] = {}
    data["jogs"] = []
    data["selftests"] = []
    data["disturbances"] = []
    data["run"]["max_masters_at_idle"] = None
    result = judge(data)
    for n in (9, 10, 11, 12, 13, 16, 19):
        assert result[n].status == "INCOMPLETE", n
    assert verdict_of(list(result.values())) == "INCOMPLETE"
    short = judge_s1([], {}, [], [], [], {"bad_error_lines": None}, PARAMS, {})
    assert all(c.status != "PASS" for c in short if c.number in range(1, 20))


def test_result_file_has_every_field(tmp_path: Path) -> None:
    result = Result("S1", {"minutes": 1}, tmp_path)
    result.samples.append({"t_s": 0.0})
    result.criteria = [Criterion(1, "figure", "<= 2", "1.0", "PASS")]
    result.disturbances.append({"robot": "cr3", "name": "x", "state_reached": "error"})
    result.unexpected_event("something", ["line 1"])
    path = result.write()
    doc = json.loads(path.read_text(encoding="utf-8"))
    for key in (
        "format_version",
        "machine",
        "commit",
        "checkout_clean",
        "config",
        "start_utc",
        "end_utc",
        "samples",
        "criteria",
        "disturbances",
        "unexpected",
        "verdict",
    ):
        assert key in doc, key
    assert doc["format_version"] == 1
    assert doc["unexpected"][0]["log_before"] == ["line 1"]
    text = path.with_suffix(".txt").read_text(encoding="utf-8")
    assert "criterion 1 figure = 1.0 limit <= 2 PASS" in text
    assert "verdict" not in text or "PASS" in text
    assert text.startswith("Soak S1: PASS")


def test_a_run_too_short_for_a_criterion_is_never_fail_for_that_reason() -> None:
    """A slope, a growth or an hour window below its minimum length is `TOO SHORT` (the number
    stays in the line), and the run's verdict is INCOMPLETE; a full-length run has none."""
    full = judge(good_data())
    assert [n for n, c in full.items() if c.status == "TOO SHORT"] == []
    short_params = SoakParams(minutes=10.0, warmup_min=2.0, sample_s=15.0, hour_s=120.0)
    data = good_data()
    data["samples"] = [s for s in data["samples"] if s["t_s"] <= 600.0]
    for s in data["samples"]:
        s["rss_mb"] += s["t_s"] * 0.05  # a slope of 180 MB/h: a warm-up transient, not a leak
        s["heap_mb"] += s["t_s"] * 0.01
    data["arrivals"]["cr3"] = data["arrivals"]["cr3"][:100]
    data["run"]["reached_s"] = 600.0
    out = judge_s1(
        data["samples"],
        data["arrivals"],
        data["jogs"],
        data["disturbances"],
        data["selftests"],
        data["log"],
        short_params,
        data["run"],
    )
    by = {c.number: c for c in out}
    for n in (1, 2, 4, 6, 10, 11):
        assert by[n].status == "TOO SHORT", (n, by[n])
        assert "too short" in by[n].measured
    assert not any(c.status == "FAIL" for c in out)
    assert verdict_of(out) == "INCOMPLETE"
    # the same transient over a full-length run IS a failure
    long_data = good_data()
    for s in long_data["samples"]:
        s["rss_mb"] += s["t_s"] / 3600.0 * 5.0
    assert judge(long_data)[1].status == "FAIL"


def test_criterion_3_pool_threads_are_bounded_and_same_named_leaks_are_caught() -> None:
    base = ["MainThread", "a", "b", "asyncio_0"]
    data = good_data()
    for s in data["samples"]:
        s["thread_names"] = list(base)
    data["run"]["pool_bound"] = 4
    # the pool grows to its bound after the first cycle: not a leak
    for s in data["samples"][50:]:
        s["thread_names"] = [*base, "asyncio_1", "asyncio_2", "asyncio_3"]
    assert judge(data)[3].status == "PASS"
    # one thread beyond the bound is
    data["samples"][-1]["thread_names"] = [*base, *(f"asyncio_{i}" for i in range(1, 50))]
    assert judge(data)[3].status == "FAIL"
    # anyio workers that the first cycle had and a later idle point has not: pool threads ended
    data = good_data()
    for k, s in enumerate(data["samples"]):
        s["thread_names"] = ["MainThread", "a", "b", *(["AnyIO worker th"] * (4 if k < 10 else 0))]
    assert judge(data)[3].status == "PASS"
    # a thread left behind per cycle that always has the same name is a count that grows
    data = good_data()
    for k, s in enumerate(data["samples"]):
        s["thread_names"] = ["MainThread", "a", "b", *(["leak"] * (k // 5))]
    assert judge(data)[3].status == "FAIL"


# -- criterion 7: the document in three parts (ruling 176(a)) ----------------------------------

ROW_NODES = 12


def _dom_data(parts: Any) -> dict[str, Any]:
    """Good data whose samples carry the probe's parts. `parts(k)` gives, for the k-th sample,
    (nodes outside the two panels, rows of the list, nodes of the self-test panel or None for no
    result); the Recording panel is 30 nodes and ROW_NODES for each row."""
    data = copy.deepcopy(good_data())
    for k, s in enumerate(data["samples"]):
        outside, rows, selftest = parts(k)
        record = 30 + ROW_NODES * rows
        s["dom_all"] = outside + record + (selftest or 40)
        s["dom_record"] = record
        s["dom_selftest"] = selftest or 40
        s["selftest_result"] = selftest is not None
        s["record_rows"] = rows
    return data


def test_the_bound_of_the_list_is_read_from_the_pages_source() -> None:
    assert recordings_shown_max() == 50


def test_criterion_7_a_steady_page_passes_and_the_line_carries_the_three_figures() -> None:
    c = judge(_dom_data(lambda _k: (3000, 3, None)))[7]
    assert c.status == "PASS", c
    for part in ("(a) 3000 -> 3000", "(b) ", "rows at most 3 of 50", "(c) no result -> 0"):
        assert part in c.measured, c.measured
    assert "left out" not in f"{c.figure} {c.measured}"


def test_criterion_7_a_leak_outside_the_two_panels_fails_part_a() -> None:
    c = judge(_dom_data(lambda k: (3000 + k * 2, 3, None)))[7]
    assert c.status == "FAIL", c
    assert "(a) 3000 -> 3960" in c.measured


def test_criterion_7_the_list_filling_from_0_to_50_passes() -> None:
    c = judge(_dom_data(lambda k: (3000, min(k // 4, 50), None)))[7]
    assert c.status == "PASS", c
    assert "rows at most 50 of 50" in c.measured


def test_criterion_7_51_rows_at_any_idle_point_fails_part_b() -> None:
    def parts(k: int) -> tuple[int, int, int | None]:
        return 3000, 51 if k == 200 else min(k // 4, 50), None

    c = judge(_dom_data(parts))[7]
    assert c.status == "FAIL", c
    assert "rows at most 51 of 50" in c.measured


def test_criterion_7_the_list_panel_growing_after_it_is_full_fails_part_b() -> None:
    data = _dom_data(lambda k: (3000, min(k // 4, 50), None))
    for k, s in enumerate(data["samples"]):
        if k > 300:  # rows stay 50, the panel's nodes grow (a leak inside the panel)
            s["dom_record"] += 200
            s["dom_all"] += 200
    c = judge(data)[7]
    assert c.status == "FAIL", c


def test_criterion_7_the_self_test_panel_appearing_once_passes_and_growing_fails() -> None:
    def appears(k: int) -> tuple[int, int, int | None]:
        return 3000, 3, (150 if k >= 100 else None)

    assert judge(_dom_data(appears))[7].status == "PASS"

    def grows(k: int) -> tuple[int, int, int | None]:
        return 3000, 3, (None if k < 100 else 150 + k)

    c = judge(_dom_data(grows))[7]
    assert c.status == "FAIL", c
    assert "(c) 250 -> 630" in c.measured


def test_criterion_7_references_the_run_never_reached_are_judged_on_what_can_be() -> None:
    """Never 50 rows and never a result: no part is TOO SHORT; the bound of rows still holds."""
    c = judge(_dom_data(lambda _k: (3000, 5, None)))[7]
    assert c.status == "PASS", c
    assert "never full" in c.measured
    assert "TOO SHORT" not in c.status
    assert judge(_dom_data(lambda k: (3000, 51 if k == 100 else 5, None)))[7].status == "FAIL"


def test_the_harness_no_longer_names_a_panel_to_leave_out_of_the_count() -> None:
    source = (Path(__file__).resolve().parents[1] / "soakutil.py").read_text(encoding="utf-8")
    assert "FILE_PANELS" not in source
    assert "operator's files" not in source
