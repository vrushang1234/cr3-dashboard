"""T6.6b: `check_path drift` on real recordings the product makes from a fake robot.

A recording is started and stopped through the core's own recorder (core.md 10); the CSV it
writes is what the tool reads. The fake robot is put into drag mode directly (`set_dragging`, as
if the hand of an operator had done it), so the core only watches. Real time is measured (10 s and
a little over for each recording), so the tests are marked `serial`.

`line` (T6.18 D3) is run as a subprocess with the shared interpreter, on a recording of a real
go-to on the fake robot (`tests/gotoutil.py`): a linear go-to passes, a joint-path go-to between
two points whose straight line it leaves by more than the limit fails, and a recording stopped
while the arm moves is refused. The drift tests also run the tool as a subprocess on their files.

Cost (measured on the development machine): the five drift tests (marked `slow`) about 11 s each
of real time, the three `line` tests 5 to 7 s each.
"""

from __future__ import annotations

import csv
import math
import re
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.batchutil import Attach, Batches
from tests.conftest import CoreFactory, CoreRig
from tests.gotoutil import fk_pose, ready_goto, run_goto, run_plan, shifted, taught
from tests.motionutil import START, Heartbeats, wait_motion_over
from tests.pathutil import REQUIRED, Report, check, reference_drift, run_tool
from tests.phase2 import snap
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: a rate: more than 1200 rows in 10.6 s, none dropped

RECORD_S = 10.6  # a little over the 10 s the tool needs
ROOT = Path(__file__).resolve().parents[2]
REST_S = 1.0  # the arm at rest inside the recording before and after a go-to (the tool needs 0.5 s)
LINE_LIMIT_MM = 1.0
# the first point is the fake's start, the second a large joint move (tests/integration/test_goto)
A_JOINTS = START
B_JOINTS = tuple(q + d for q, d in zip(START, (-40.0, 20.0, -30.0, 25.0, 15.0, -50.0), strict=True))
L_JOINTS = shifted(START, (110.0, 0.0, 0.0))  # the flange 110 mm along x, the same orientation


def tool(args: list[str]) -> tuple[int, str]:
    """`python -m backend.tools.check_path ...` as a subprocess with this interpreter."""
    done = subprocess.run(
        [sys.executable, "-m", "backend.tools.check_path", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert done.stderr == "", done.stderr
    return done.returncode, done.stdout


def header_of(path: Path) -> list[str]:
    with path.open(encoding="utf-8", newline="") as handle:
        return next(csv.reader(handle))


def dwell(seconds: float) -> None:
    """Let the arm rest inside the recording for `seconds` of real time."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        time.sleep(0.02)


def recorded_goto(
    core_factory: CoreFactory, goal: tuple[float, ...], path: str
) -> tuple[Path, tuple[float, ...], tuple[float, ...]]:
    """A go-to from the fake's start to `goal`, recorded with REST_S of rest before and after."""
    rig, (point, _) = taught(core_factory, goal, A_JOINTS)
    plan = ready_goto(rig, point, path)
    recorder = rig.core.recorder()
    recorder.start(label="goto")
    try:
        dwell(REST_S)
        run = run_goto(rig, plan)
        assert run.end_reason == "arrived", run.end
        dwell(REST_S)
    finally:
        final = recorder.stop()
    assert final.dropped_rows == 0
    return Path(final.path), fk_pose(A_JOINTS), point.pose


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


def _still_arm_scene(core_factory: CoreFactory) -> None:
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
    code, out = tool(["drift", str(path)])  # the same, as a subprocess
    assert code == 0, out
    assert out.splitlines()[-1] == "Result: PASS", out


def _slow_drift_scene(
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
    code, out = tool(["drift", str(path)])  # the same, as a subprocess
    assert code == 1, out
    assert out.splitlines()[-1] == "Result: FAIL", out


def _drift_below_scene(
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


def _drag_mode_off_scene(core_factory: CoreFactory) -> None:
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


def _switched_off_scene(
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


# -- `line`: a go-to recorded by the product ---------------------------------------------------


def line_figures(out: str) -> tuple[float, float]:
    length = re.search(r"the move is (\d+\.\d{3}) mm long", out)
    deviation = re.search(r"Largest deviation from the straight line: (\d+\.\d{3}) mm", out)
    assert length, out
    assert deviation, out
    return float(length[1]), float(deviation[1])


def test_a_linear_go_to_recorded_by_the_product_passes_line(core_factory: CoreFactory) -> None:
    path, a, b = recorded_goto(core_factory, L_JOINTS, "linear")
    assert set(REQUIRED) <= set(header_of(path))  # the columns tools.md 12 says the tool reads
    code, out = tool(["line", str(path)])
    print(out)
    assert code == 0, out
    assert out.splitlines()[-1] == "Result: PASS", out
    length_mm, deviation_mm = line_figures(out)
    assert deviation_mm < LINE_LIMIT_MM / 2
    assert length_mm == pytest.approx(math.dist(a[:3], b[:3]), abs=0.5)


def test_a_joint_go_to_that_leaves_the_straight_line_fails_line(core_factory: CoreFactory) -> None:
    path, _, _ = recorded_goto(core_factory, B_JOINTS, "joint")
    code, out = tool(["line", str(path)])
    print(out)
    assert code == 1, out
    assert out.splitlines()[-1] == "Result: FAIL", out
    length_mm, deviation_mm = line_figures(out)
    assert deviation_mm > LINE_LIMIT_MM
    assert length_mm > 20.0


def test_a_recording_stopped_while_the_arm_moves_is_refused(core_factory: CoreFactory) -> None:
    rig, (point, _) = taught(core_factory, B_JOINTS, A_JOINTS)
    plan = ready_goto(rig, point, "joint")
    recorder = rig.core.recorder()
    recorder.start(label="early")
    beats = None
    try:
        dwell(REST_S)
        rig.fake.clear_received()
        result, motion_id = run_plan(rig, plan["plan_id"])
        assert result.accepted, result.code
        beats = Heartbeats(rig, motion_id).start()
        start = tuple(rig.fake.snapshot().joints_deg)
        wait_until(
            lambda: (
                max(abs(x - y) for x, y in zip(rig.fake.snapshot().joints_deg, start, strict=True))
                > 2.0
            ),
            5.0,
            "the arm to be moving",
        )
        final = recorder.stop()
        assert snap(rig).control.motion is not None, "the go-to ended before the recording did"
        wait_motion_over(rig, motion_id, 20.0)
    finally:
        if beats is not None:
            beats.stop()
        if recorder.active() is not None:
            recorder.stop()
    code, out = tool(["line", str(final.path)])
    print(out)
    assert code == 1, out
    assert out.splitlines() == [
        "The recording must start before the move and end after it (the arm was moving at its end)."
    ]


# M7 6.3 method 1: the five drift recordings above run in two batches, each on its own fake robot
# and core (`tests/batchutil.py`), started 1.1 s apart: a recording's file is named to the second.
# The `line` tests above are not batched: each teaches points into the one store of the test's
# data folder.
_DRIFT_SCENES: dict[str, Callable[[CoreFactory], None]] = {
    "still": _still_arm_scene,
    "slow_drift": _slow_drift_scene,
    "drift_below": _drift_below_scene,
    "drag_mode_off": _drag_mode_off_scene,
    "switched_off": _switched_off_scene,
}
DRIFTS = Batches(
    [["still", "slow_drift", "drift_below"], ["drag_mode_off", "switched_off"]],
    _DRIFT_SCENES.__getitem__,
    stagger_s=1.1,
)


@pytest.mark.slow
def test_a_still_arm_in_drag_mode_passes_drift(
    core_factory: CoreFactory, report_attachments: Attach
) -> None:
    DRIFTS.run("still", core_factory, attach=report_attachments)


@pytest.mark.slow
def test_a_slow_drift_that_moves_the_tool_more_than_the_limit_fails_drift(
    core_factory: CoreFactory, report_attachments: Attach
) -> None:
    DRIFTS.run("slow_drift", core_factory, attach=report_attachments)


@pytest.mark.slow
def test_a_drift_below_the_limits_passes_and_the_same_drift_fails_a_tighter_limit(
    core_factory: CoreFactory, report_attachments: Attach
) -> None:
    DRIFTS.run("drift_below", core_factory, attach=report_attachments)


@pytest.mark.slow
def test_a_recording_with_drag_mode_off_is_refused(
    core_factory: CoreFactory, report_attachments: Attach
) -> None:
    DRIFTS.run("drag_mode_off", core_factory, attach=report_attachments)


@pytest.mark.slow
def test_drag_mode_switched_off_during_the_recording_is_refused_at_the_files_line(
    core_factory: CoreFactory, report_attachments: Attach
) -> None:
    DRIFTS.run("switched_off", core_factory, attach=report_attachments)
