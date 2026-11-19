"""T6.6b: `check_path drift` on real recordings the product makes from a fake robot.

A recording is started and stopped through the core's own recorder (core.md 10); the CSV it
writes is what the tool reads. The fake robot is put into drag mode directly (`set_dragging`, as
if the hand of an operator had done it), so the core only watches. Real time is measured (10 s and
a little over for each recording), so the tests are marked `serial`.

`line` is not covered here: a straight-line move cannot be made through the core with what is
merged. A Cartesian step is at most `STEP_MAX_MM` = 10 mm (the tool needs 20 mm), and there is no
linear go-to (`tests/gotoutil.py` does not exist yet). When one exists, record it with rest before
and after and show `line` passes.
"""

from __future__ import annotations

import csv
import re
import time
from pathlib import Path

import pytest

from tests.conftest import CoreFactory, CoreRig
from tests.pathutil import Report, check, reference_drift, run_tool
from tests.support import wait_until

pytestmark = pytest.mark.serial

RECORD_S = 10.6  # a little over the 10 s the tool needs


def dragging_rig(core_factory: CoreFactory, *, drag: bool = True) -> CoreRig:
    rig = core_factory()
    rig.fake.set_power(powered=True, enabled=True)
    if drag:
        rig.fake.set_dragging(True)
    wait_until(
        lambda: rig.core.snapshot().health.packets_total >= 100, 3.0, "100 packets from the fake"
    )
    return rig


def record(rig: CoreRig, seconds: float = RECORD_S) -> Path:
    recorder = rig.core.recorder()
    recorder.start(label="path")
    deadline = time.perf_counter() + seconds
    try:
        while time.perf_counter() < deadline:
            time.sleep(0.05)
    finally:
        final = recorder.stop()
    assert final.dropped_rows == 0
    assert final.rows is not None
    assert final.rows > 1200
    return Path(final.path)


def figures(report: Report) -> tuple[float, float]:
    mm = re.search(r"(\d+\.\d{3}) mm", report.text)
    deg = re.search(r"(\d+\.\d{4}) deg", report.text)
    assert mm, report.text
    assert deg, report.text
    return float(mm[1]), float(deg[1])


def test_a_still_arm_in_drag_mode_passes_drift(core_factory: CoreFactory) -> None:
    rig = dragging_rig(core_factory)
    path = record(rig)
    report = check(["drift", str(path)])
    print(report.text)  # shown by pytest with a failure
    assert report.result == "PASS", report.text
    mm, deg = figures(report)
    assert mm <= 0.001
    assert deg <= 0.0001
    # the tool's figures are the ones an independent reading of the same file gives
    text = path.read_text(encoding="utf-8")
    ref = reference_drift(text)
    assert mm == pytest.approx(ref.move_mm, abs=0.0011)
    assert deg == pytest.approx(ref.joint_deg, abs=0.00011)
    assert ref.covered_s > 10.0


def test_a_slow_drift_that_moves_the_tool_more_than_the_limit_fails_drift(
    core_factory: CoreFactory,
) -> None:
    rig = dragging_rig(core_factory)
    rig.fake.set_joint_speeds((0.0, 0.3, 0.0, 0.0, 0.0, 0.0))  # 0.3 deg/s: 3 deg in 10 s
    try:
        path = record(rig)
    finally:
        rig.fake.set_joint_speeds([0.0] * 6)
    report = check(["drift", str(path)])
    print(report.text)
    assert report.result == "FAIL", report.text
    mm, deg = figures(report)
    assert mm > 2.0
    assert deg > 0.2
    ref = reference_drift(path.read_text(encoding="utf-8"))
    assert mm == pytest.approx(ref.move_mm, abs=0.0011)
    assert deg == pytest.approx(ref.joint_deg, abs=0.00011)
    assert ref.joint == 2


def test_a_drift_below_the_limits_passes_and_the_same_drift_fails_a_tighter_limit(
    core_factory: CoreFactory,
) -> None:
    rig = dragging_rig(core_factory)
    rig.fake.set_joint_speeds((0.0, 0.0, 0.0, 0.0, 0.0, 0.01))  # 0.1 deg in 10 s
    try:
        path = record(rig)
    finally:
        rig.fake.set_joint_speeds([0.0] * 6)
    good = check(["drift", str(path)])
    assert good.result == "PASS", good.text
    _, deg = figures(good)
    assert 0.05 < deg < 0.2
    tight = check(["drift", str(path), "--max-deg", "0.05"])
    assert tight.result == "FAIL", tight.text


def test_a_recording_with_drag_mode_off_is_refused(core_factory: CoreFactory) -> None:
    rig = dragging_rig(core_factory, drag=False)
    path = record(rig)
    code, out, err = run_tool(["drift", str(path)])
    print(out)
    assert err == ""
    assert code == 1, out
    lines = out.splitlines()
    assert len(lines) == 1, out
    assert lines[0].startswith("Drag mode was not on for the whole recording"), out
    found = re.search(r"(?:line|row) (\d+)", lines[0])
    assert found, out
    assert int(found[1]) == 2  # the first data row is the file's line 2
    assert not any(row.startswith("Result:") for row in lines)


def test_drag_mode_switched_off_during_the_recording_is_refused_at_the_files_line(
    core_factory: CoreFactory,
) -> None:
    rig = dragging_rig(core_factory)
    recorder = rig.core.recorder()
    recorder.start(label="path")
    try:
        time.sleep(1.0)
        rig.fake.set_dragging(False)
        time.sleep(RECORD_S - 1.0)
    finally:
        final = recorder.stop()
    path = Path(final.path)
    code, out, _ = run_tool(["drift", str(path)])
    assert code == 1, out
    found = re.search(r"Drag mode was not on for the whole recording \((?:line|row) (\d+)\)", out)
    assert found, out
    # the file's line of the first row with drag mode off (the header is line 1)
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    column = rows[0].index("drag_status")
    first_off = next(i for i, row in enumerate(rows[1:]) if row[column] != "1")
    assert first_off > 50  # drag mode was on for the first second
    assert int(found[1]) == first_off + 2
