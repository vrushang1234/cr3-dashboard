"""`characterise report` and `apply` after rulings 94(c) and 95 (BOARD.md).

Which records a calibration is made from, the account the tool prints, the clamp lines, the refusal
of a document measured below the configured cap, and the two locks `apply` holds.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from backend.tools import characterise
from backend.tools._common import EXIT_FAILED, EXIT_OK
from tests.charutil import Tty, run_tool, write_tool_config
from tests.childproc import hold_instance
from tests.coreutil import config_document, robot_entry, write_config
from tests.unit.tools.test_characterise import (
    document_of,
    full_set,
    record,
    report,
    write_zip,
)

OLD = "2026-03-01T10:00:00Z"
NEW = "2026-03-01T12:00:00Z"


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return write_tool_config(tmp_path)


def _cell(row: dict[str, Any]) -> tuple[int, int, float]:
    source = row.get("request") or row
    return (source["joint"], source["direction"], row["speed_fraction"])


def _used(text: str) -> int:
    line = next(line for line in text.splitlines() if line.startswith("Used:"))
    return int(line.split()[1])


def _left_out(text: str) -> dict[str, int]:
    """Reason text -> count, from the 'Left out: N record(s) <reason>.' lines."""
    return {
        line.split(maxsplit=4)[4]: int(line.split()[2])
        for line in text.splitlines()
        if line.startswith("Left out:")
    }


def _ok_report(
    rows: list[dict[str, Any]], env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> str:
    zip_path = write_zip(tmp_path / "s.zip", rows)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_OK, text
    return text


@pytest.mark.parametrize(
    ("kw", "word"),
    [
        ({"fault": "tracking"}, "fault"),  # also when it ended released
        ({"simulated": True}, "simulator"),
        ({"host": "192.168.5.11"}, "host"),
        ({"host": None}, "fields"),
        ({"simulated": None}, "fields"),
        ({"run": None}, "fields"),
        ({"cap": None}, "fields"),
        ({"reach": None}, "fields"),
        ({"payload": None}, "fields"),
    ],
)
def test_a_record_that_is_not_the_real_robots_is_left_out_and_counted(
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kw: dict[str, Any],
    word: str,
) -> None:
    rows = [*full_set(), record(1, 1, 0.05, lag=0.9, settle=1.9, stop_dist=7.0, **kw)]
    text = _ok_report(rows, env, monkeypatch, tmp_path)
    assert _used(text) == 48
    left = _left_out(text)
    assert sum(left.values()) == 1
    assert word in next(iter(left))
    document = document_of(tmp_path / "s.zip")
    assert document["measured"]["tau_s"] == pytest.approx(0.1)  # the left-out 0.9 is not in it
    assert document["measured"]["settle_s"] == pytest.approx(0.4)


@pytest.mark.parametrize(
    "kw", [{"cap": 12.0}, {"reach": 300.0}, {"payload": 2.0}], ids=["cap", "reach", "payload"]
)
def test_records_with_another_cap_reach_or_payload_than_the_newest_are_left_out(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kw: dict[str, Any]
) -> None:
    older = [record(1, 1, 0.05, lag=0.9, recorded_utc="2026-03-01T09:00:00Z", **kw)]
    text = _ok_report(full_set() + older, env, monkeypatch, tmp_path)
    assert _used(text) == 48
    assert sum(_left_out(text).values()) == 1
    assert document_of(tmp_path / "s.zip")["measured"]["tau_s"] == pytest.approx(0.1)


def test_the_newest_record_decides_the_setup(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    old = full_set(payload=0.5, recorded_utc=OLD)
    new = full_set(payload=2.0, recorded_utc=NEW, run="run-2")
    text = _ok_report(old + new, env, monkeypatch, tmp_path)
    assert _used(text) == 48
    assert sum(_left_out(text).values()) == 48


def test_the_default_uses_the_newest_server_run_only_and_since_spans_runs(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = full_set(recorded_utc=OLD, run="run-1")
    # the newest run holds half the cells (those of joints 1 to 3)
    newest = [r for r in full_set(recorded_utc=NEW, run="run-2") if _cell(r)[0] <= 3]
    zip_path = write_zip(tmp_path / "s.zip", rows + newest)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_FAILED  # the newest run alone does not cover the 48 cells
    assert _used(text) == len(newest)
    assert "run-2" in text
    assert sum(_left_out(text).values()) == 48
    code, text = run_tool(
        [
            "report", str(zip_path), "--robot", "r0", "--config", str(env),
            "--since", "2026-03-01T09:00:00Z",
        ],
        monkeypatch,
    )  # fmt: skip
    assert code == EXIT_OK, text
    assert _used(text) == 48 + len(newest)
    assert "run-1" in text
    assert "run-2" in text
    assert sum(_left_out(text).values()) == 0


def test_since_leaves_out_what_is_older(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = full_set(recorded_utc=OLD, run="run-1") + full_set(recorded_utc=NEW, run="run-2")
    zip_path = write_zip(tmp_path / "s.zip", rows)
    code, text = run_tool(
        [
            "report", str(zip_path), "--robot", "r0", "--config", str(env),
            "--since", "2026-03-01T11:00:00Z",
        ],
        monkeypatch,
    )  # fmt: skip
    assert code == EXIT_OK, text
    assert _used(text) == 48
    assert sum(_left_out(text).values()) == 48


def test_coverage_is_judged_on_what_was_used(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cell that only left-out records fill is missing (here: J2 + at 0.05)."""
    rows = [r for r in full_set() if _cell(r) != (2, 1, 0.05)]
    rows.append(record(2, 1, 0.05, fault="tracking"))
    rows.append(record(2, 1, 0.05, simulated=True))
    zip_path = write_zip(tmp_path / "s.zip", rows)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_FAILED
    assert "J2 + at 0.05: needs a released joint jog" in text
    assert "1 cell(s)" in text
    assert document_of(zip_path)["coverage"]["complete"] is False


def test_the_account_names_each_reason_with_its_count(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = (
        full_set()
        + [record(1, 1, 0.05, simulated=True) for _ in range(3)]
        + [record(1, 1, 0.05, host="10.0.0.9") for _ in range(2)]
        + [record(1, 1, 0.05, fault="x")]
        + [record(1, 1, 0.05, run=None) for _ in range(4)]
    )
    text = _ok_report(rows, env, monkeypatch, tmp_path)
    assert sorted(_left_out(text).values()) == [1, 2, 3, 4]
    assert _used(text) == 48
    assert f"Used: 48 of {len(rows)} records" in text
    assert "run-1" in text
    assert OLD in text


def test_a_clamped_value_prints_its_own_line_and_the_heartbeat_says_8_degrees_cannot_be_met(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # stop distance 6 deg at 18 deg/s: 111 ms, clamped up to 200 ms; 6 + 18 * 0.2 = 9.6 deg > 8
    text = _ok_report(full_set(stop_dist=6.0), env, monkeypatch, tmp_path)
    clamped = [line for line in text.splitlines() if line.startswith("Clamped:")]
    assert len(clamped) == 1
    assert "HEARTBEAT_TIMEOUT_MS" in clamped[0]
    assert "8-degree rule cannot be met" in text


def test_a_clamp_that_does_not_break_the_8_degree_rule_does_not_say_so(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    text = _ok_report(full_set(stop_dist=0.0), env, monkeypatch, tmp_path)  # 444 ms down to 300
    assert any(line.startswith("Clamped:") for line in text.splitlines())
    assert "cannot be met" not in text
    text = _ok_report(full_set(stop_dist=3.0), env, monkeypatch, tmp_path)  # 277 ms, no clamp
    assert "cannot be met" not in text


# -- apply ---------------------------------------------------------------------------------------


def _config_at_cap(tmp_path: Path, cap: float) -> Path:
    return write_config(
        tmp_path / f"config-{cap:g}.yaml",
        config_document(
            robots=[robot_entry("r0", "127.0.0.1")],
            server={"data_dir": str(tmp_path / "data")},
            limits={"joint_speed_cap_deg_s": cap},
        ),
    )


def _made_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cap: float) -> Path:
    config = _config_at_cap(tmp_path, cap)
    zip_path = write_zip(tmp_path / "m.zip", full_set(cap=cap, stop_dist=2.0))
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(config)], monkeypatch
    )
    assert code == EXIT_OK, text
    return tmp_path / "m.motion-calibration.json"


def _stored(tmp_path: Path) -> list[Path]:
    return [p for p in (tmp_path / "data").rglob("*.json") if "calibration" in str(p)]


def test_apply_refuses_a_document_measured_below_the_configured_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    document = _made_document(tmp_path, monkeypatch, 18.0)
    assert json.loads(document.read_text(encoding="utf-8"))["measured"]["v_cap_deg_s"] == 18.0
    config = _config_at_cap(tmp_path, 36.0)
    code, text = run_tool(
        ["apply", str(document), "--robot", "r0", "--config", str(config)],
        monkeypatch,
        "r0 calibration",
    )
    assert code == EXIT_FAILED
    assert "18" in text
    assert "36" in text
    assert "Nothing was changed" in text
    assert _stored(tmp_path) == []


def test_apply_accepts_a_document_measured_at_the_configured_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    document = _made_document(tmp_path, monkeypatch, 36.0)
    config = _config_at_cap(tmp_path, 36.0)
    code, text = run_tool(
        ["apply", str(document), "--robot", "r0", "--config", str(config)],
        monkeypatch,
        "r0 calibration",
    )
    assert code == EXIT_OK, text
    assert len(_stored(tmp_path)) == 1


def test_apply_holds_the_checkout_lock_and_the_robot_lock_while_it_works(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    document = _made_document(tmp_path, monkeypatch, 18.0)
    config = _config_at_cap(tmp_path, 18.0)
    seen: dict[str, str] = {}
    data = tmp_path / "data"

    class Probe(Tty):
        def readline(self, *_args: Any) -> str:
            checkout = hold_instance(data, need_robot_lock=False)
            seen["a server of this checkout"] = checkout.status
            checkout.finish()
            other = hold_instance(tmp_path / "other-data", need_robot_lock=True)
            seen["a server of another checkout"] = other.status
            other.finish()
            return "r0 calibration\n"

    monkeypatch.setattr(sys, "stdin", Probe("x\n"))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = characterise.main(["apply", str(document), "--robot", "r0", "--config", str(config)])
    assert code == EXIT_OK, buffer.getvalue()
    assert seen == {"a server of this checkout": "busy", "a server of another checkout": "busy"}
    after = hold_instance(data, need_robot_lock=True)
    try:
        assert after.status == "held"  # released when the tool ended
    finally:
        after.finish()
