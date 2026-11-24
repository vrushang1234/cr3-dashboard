"""T5.17 (tools.md 9, BOARD.md rulings 96 and 103(a)): R05 on two clocks, and the guarded block.

The feedback port is read by a thread of the tool that stamps each packet when it is received;
R05 fails when the largest gap between those stamps, or between the controller's own timestamps,
exceeds 100 ms, and names the clock. A slow `GetErrorID()` reply is the tool's own waiting and is
never silence on the port. Once `ResetRobot()` has been written, exactly one result file is
written, whatever interrupts, and a reader that loses its socket fails R05 without a crash.
"""

# ruff: noqa: F811  (the fixtures of test_reset_check are imported and used by name)
from __future__ import annotations

import _thread
import json

import pytest

from tests.integration.test_reset_check import (  # noqa: F401  (fixtures are used by name)
    Rig,
    _robot_lock,
    line,
    make_rig,
    rig,
    statuses,
)
from tests.support import wait_until


def _geterrorid_count(rig: Rig) -> int:
    return rig.names().count("geterrorid")


def test_a_slow_geterrorid_reply_is_not_a_feedback_gap(rig: Rig) -> None:
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 0.15}
    code, text = rig.run()
    assert code == 0, text
    assert line(text, "R05").startswith("[PASS] R05 ")
    document = rig.result()
    assert statuses(document)["R05"] == "PASS"
    assert document["longest_feedback_gap_ms"] <= 100
    assert rig.resets() == 1


def test_a_gap_on_the_controllers_timestamps_alone_fails_r05_and_names_that_clock(
    rig: Rig,
) -> None:
    def jump() -> None:
        rig.fake.faults.feedback_timestamp_jump_ms = 400  # delivered on time, a hole in the clock

    code, text = rig.run(on_read=rig.when_reset_received(jump))
    assert code == 1, text
    said = line(text, "R05")
    assert said.startswith("[FAIL] R05 "), said
    assert "controller" in said
    document = rig.result()
    assert statuses(document)["R05"] == "FAIL"
    assert document["longest_controller_gap_ms"] > 100
    assert rig.fake.faults.feedback_timestamp_jump_ms == 0  # the control is one-shot
    assert rig.resets() == 1


def test_a_held_then_delivered_pause_fails_on_the_receive_clock(rig: Rig) -> None:
    def pause() -> None:
        rig.fake.faults.feedback_pause_s = 0.4

    code, text = rig.run(on_read=rig.when_reset_received(pause))
    assert code == 1, text
    said = line(text, "R05")
    assert said.startswith("[FAIL] R05 ")
    assert "received" in said
    assert rig.result()["longest_feedback_gap_ms"] > 100


def test_the_result_file_has_both_longest_gaps(rig: Rig) -> None:
    code, text = rig.run()
    assert code == 0, text
    document = rig.result()
    for key in ("longest_feedback_gap_ms", "longest_controller_gap_ms"):
        assert isinstance(document[key], int | float), key
        assert 0 <= document[key] <= 100, (key, document[key])
    json.dumps(document)


@pytest.mark.serial  # d: sends the tool Ctrl+C (SIGINT)
def test_ctrl_c_while_waiting_for_a_delayed_reply_still_writes_one_result_file(rig: Rig) -> None:
    rig.fake.faults.reply_delay_by_command = {"resetrobot": 2.0}

    def interrupt() -> None:
        _thread.interrupt_main()

    code, text = rig.run(on_read=rig.when_reset_received(interrupt))
    assert code == 130, text
    assert rig.resets() == 1
    document = rig.result()  # exactly one file
    assert document["interrupted"] is True
    assert "R01" in statuses(document)


@pytest.mark.serial  # d: sends the tool Ctrl+C (SIGINT)
def test_ctrl_c_during_the_final_geterrorid_still_writes_one_result_file(rig: Rig) -> None:
    baseline = {"count": 0}

    def after_reset_the_final_read_hangs_and_is_interrupted() -> None:
        baseline["count"] = _geterrorid_count(rig)
        rig.fake.faults.reply_delay_by_command = {"geterrorid": 3.0}
        wait_until(
            lambda: _geterrorid_count(rig) > baseline["count"], 15.0, "the final GetErrorID()"
        )
        _thread.interrupt_main()

    code, text = rig.run(
        on_read=rig.when_reset_received(after_reset_the_final_read_hangs_and_is_interrupted)
    )
    assert code == 130, text
    assert rig.resets() == 1
    document = rig.result()
    assert document["interrupted"] is True
    assert statuses(document)["R04"] == "FAIL"  # GetErrorID() was not read


def test_a_reader_that_loses_its_socket_fails_r05_with_a_reason_and_does_not_crash(
    rig: Rig,
) -> None:
    def drop() -> None:
        rig.fake.drop_connections("feedback")

    code, text = rig.run(on_read=rig.when_reset_received(drop))
    assert code == 1, text
    said = line(text, "R05")
    assert said.startswith("[FAIL] R05 "), said
    assert len(said) > len("[FAIL] R05 ") + 10  # it says why
    document = rig.result()
    assert statuses(document)["R05"] == "FAIL"
    assert rig.resets() == 1
