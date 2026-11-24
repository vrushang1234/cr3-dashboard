"""T5.22 / T5.24 tests: `check_speeds` on real recordings the product makes from a fake robot.

A recording is started and stopped through the core's own recorder (core.md 10); the CSV it
writes is what the tool reads. Real time is measured, so the tests are marked `serial`.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.conftest import CoreFactory, CoreRig
from tests.motionutil import motion_rig, run_jog, set_speed
from tests.speedutil import Report, check
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: the delay within 100 ms; a rate: over 300 rows, none dropped


def record(rig: CoreRig, action) -> Path:  # type: ignore[no-untyped-def]
    recorder = rig.core.recorder()
    wait_until(lambda: rig.core.snapshot().health.packets_total >= 100, 3.0, "100 packets")
    recorder.start(label="speeds")
    try:
        action()
    finally:
        final = recorder.stop()
    assert final.dropped_rows == 0
    assert final.rows is not None
    assert final.rows > 300
    return Path(final.path)


def run_check(mode: list[str], path: Path) -> Report:
    report = check([mode[0], str(path), *mode[1:]])
    print(report.text)  # shown by pytest with a failure
    return report


def assert_delay_within_100_ms(report: Report, joint: int) -> None:
    """The fake robot reports its speed without any filter: the tool's delay for the joint that
    moved (it is in the message, so that a reviewer sees it) is within 100 ms either way."""
    delay = report.delay_ms(joint)
    assert delay is not None, report.text
    assert abs(delay) <= 100, f"J{joint} delay {delay} ms (limit 100 ms either way)\n{report.text}"
    print(f"J{joint}: the tool reports a delay of {delay} ms ({report.lines[joint - 1][7]})")


def test_a_still_arm_passes_still(core_factory: CoreFactory) -> None:
    rig = core_factory()
    path = record(rig, lambda: time.sleep(3.0))
    report = run_check(["still"], path)
    assert report.result == "Result: PASS", report.text
    assert report.verdicts == ["ok"] * 6


def test_a_jogged_joint_6_at_the_lowest_speed_passes_moving_6_and_fails_moving_5(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.05)

    def action() -> None:
        run = run_jog(rig, 6, 1, hold_s=3.0)
        assert run.result.accepted
        time.sleep(3.0)

    path = record(rig, action)
    good = run_check(["moving", "--joint", "6"], path)
    assert good.result == "Result: PASS", good.text
    assert good.verdicts == ["did not move"] * 5 + ["ok"]
    assert_delay_within_100_ms(good, 6)
    bad = run_check(["moving", "--joint", "5"], path)
    assert bad.result == "Result: FAIL", bad.text
    assert bad.verdicts[4] == "DID NOT MOVE"
    assert bad.verdicts[5] == "MOVED"
    assert run_check(["still"], path).result == "Result: FAIL"


def test_a_jogged_joint_2_at_full_speed_passes_moving_2_and_fails_moving_6(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 1.0)

    def action() -> None:
        run = run_jog(rig, 2, 1, hold_s=3.0)
        assert run.result.accepted
        time.sleep(3.0)

    path = record(rig, action)
    good = run_check(["moving", "--joint", "2"], path)
    assert good.result == "Result: PASS", good.text
    assert good.verdicts == ["did not move", "ok"] + ["did not move"] * 4
    # ruling 109: the largest difference was about 0.35 deg/s against the old fixed 0.25; the
    # limit now is 0.25 + 10 % of the measured speed (about 2.08 deg/s at full speed)
    assert good.figures(2)[2] < 0.25 + 0.1 * good.figures(2)[1]
    assert_delay_within_100_ms(good, 2)
    bad = run_check(["moving", "--joint", "6"], path)
    assert bad.result == "Result: FAIL", bad.text
    assert bad.verdicts[1] == "MOVED"
    assert bad.verdicts[5] == "DID NOT MOVE"


def test_a_jog_in_the_negative_direction_also_passes(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.05)

    def action() -> None:
        assert run_jog(rig, 3, -1, hold_s=3.0).result.accepted
        time.sleep(3.0)

    path = record(rig, action)
    report = run_check(["moving", "--joint", "3"], path)
    assert report.result == "Result: PASS", report.text
    assert_delay_within_100_ms(report, 3)
