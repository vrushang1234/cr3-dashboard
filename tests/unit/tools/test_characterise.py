"""T5.8 (motion.md 16, M5 7.3): the derivation, the clamps and `report` on hand-made records.

The real-jog bundles are in `tests/integration/test_characterise_run.py`; here the records are
written by hand so that each rule can be reached on its own.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from backend.tools import characterise
from backend.tools._common import EXIT_CONFIG, EXIT_FAILED, EXIT_OK
from tests.charutil import run_tool, write_tool_config
from tests.coreutil import config_document, robot_entry, write_config

FRACTIONS = (0.05, 0.25, 0.5, 1.0)
# the setup of the configuration of `write_tool_config`: the default payload, no end effector
CONFIGURED_MASS_KG = 1.3
CONFIGURED_CENTER_MM = (0.0, 0.0, 60.0)
CONFIGURED_REACH_MM = 0.0


def derive(**kw: float) -> dict[str, float]:
    values = {"tau_s": 0.12, "settle_s": 0.6, "d_cap_deg": 4.0, "v_cap_deg_s": 18.0}
    values.update(kw)
    return characterise.derive_values(**values)


def test_the_formulas_of_motion_md_16_inside_their_bounds() -> None:
    v = derive(tau_s=0.10, settle_s=0.6, d_cap_deg=4.0, v_cap_deg_s=18.0)
    assert v["TRACK_LAG_S"] == pytest.approx(0.20)  # 2 tau
    assert v["GUARD_LAG_S"] == pytest.approx(0.30)  # 3 tau
    assert v["SETTLE_TIMEOUT_S"] == pytest.approx(1.2)  # 2 settle
    assert v["STOP_PLANNED_TIMEOUT_S"] == pytest.approx(1.7)  # 0.5 + settle timeout
    assert v["HEARTBEAT_TIMEOUT_MS"] == pytest.approx(1000 * (8.0 - 4.0) / 18.0)
    assert set(v) == {
        "TRACK_LAG_S", "GUARD_LAG_S", "SETTLE_TIMEOUT_S", "STOP_PLANNED_TIMEOUT_S",
        "HEARTBEAT_TIMEOUT_MS",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("tau", "track", "guard"),
    [
        (0.01, 0.05, 0.10),  # track clamped up to 0.05, guard to track + 0.05
        (0.02, 0.05, 0.10),
        (0.05, 0.10, 0.15),
        (0.20, 0.40, 0.50),  # track clamped to 0.40, guard to its ceiling 0.50
        (0.50, 0.40, 0.50),
        (0.15, 0.30, 0.45),  # no clamp
    ],
)
def test_the_tracking_and_guard_lags_and_their_clamps(
    tau: float, track: float, guard: float
) -> None:
    v = derive(tau_s=tau)
    assert v["TRACK_LAG_S"] == pytest.approx(track)
    assert v["GUARD_LAG_S"] == pytest.approx(guard)
    assert v["GUARD_LAG_S"] >= v["TRACK_LAG_S"] + 0.05 - 1e-12


@pytest.mark.parametrize(
    ("settle", "timeout", "stop"),
    [(0.1, 0.5, 1.0), (0.25, 0.5, 1.0), (0.5, 1.0, 1.5), (1.0, 2.0, 2.5), (3.0, 2.0, 2.5)],
)
def test_the_settle_and_stop_timeouts_and_their_clamps(
    settle: float, timeout: float, stop: float
) -> None:
    v = derive(settle_s=settle)
    assert v["SETTLE_TIMEOUT_S"] == pytest.approx(timeout)
    assert v["STOP_PLANNED_TIMEOUT_S"] == pytest.approx(stop)


@pytest.mark.parametrize(
    ("d_cap", "v_cap", "expected"),
    [
        (0.0, 18.0, 300.0),  # 444 ms, clamped down to 300
        (4.0, 18.0, 222.222),
        (5.0, 18.0, 200.0),  # 166 ms, clamped up to 200
        (7.9, 18.0, 200.0),
        (8.5, 18.0, 200.0),  # the stop is longer than the allowed 8 deg: still the floor
        (2.0, 36.0, 200.0),
        (6.0, 10.0, 200.0),
        (4.0, 14.0, 285.714),
    ],
)
def test_the_heartbeat_timeout_lets_the_arm_travel_at_most_8_degrees(
    d_cap: float, v_cap: float, expected: float
) -> None:
    v = derive(d_cap_deg=d_cap, v_cap_deg_s=v_cap)
    assert v["HEARTBEAT_TIMEOUT_MS"] == pytest.approx(expected, abs=1e-3)
    assert 200.0 <= v["HEARTBEAT_TIMEOUT_MS"] <= 300.0


# -- report on hand-made records -----------------------------------------------------------------


def record(
    joint: int,
    direction: int,
    fraction: float,
    *,
    nested: bool = True,
    lag: float = 0.1,
    settle: float = 0.4,
    stop_dist: float = 3.0,
    cruise: float = 1.3,
    end_reason: str = "released",
    host: str | None = "127.0.0.1",
    simulated: bool | None = False,
    run: str | None = "run-1",
    cap: float | None = 18.0,
    reach: float | None = CONFIGURED_REACH_MM,
    payload: float | dict[str, Any] | None = CONFIGURED_MASS_KG,
    recorded_utc: str | None = "2026-03-01T10:00:00Z",
    fault: str | None = None,
) -> dict[str, Any]:
    """A released joint jog as the server now writes it (ruling 94(a)); None leaves a field out.
    `payload` is a mass in kg (at the configured centre) or a whole payload mapping; the defaults
    are the setup of the configuration `write_tool_config` writes (the default payload, no end
    effector)."""
    if isinstance(payload, int | float) and not isinstance(payload, bool):
        payload = {"mass_kg": float(payload), "center_mm": list(CONFIGURED_CENTER_MM)}
    request = {"joint": joint, "direction": direction}
    row: dict[str, Any] = {
        "kind": "joint_jog",
        "speed_fraction": fraction,
        "end_reason": end_reason,
        "cruise_s": cruise,
        "lag_s": lag,
        "stop_time_s": 0.5,
        "stop_distance_deg": stop_dist,
        "settle_time_s": settle,
    }
    for name, value in (
        ("host", host),
        ("simulated", simulated),
        ("server_instance_id", run),
        ("joint_speed_cap_deg_s", cap),
        ("tool_reach_mm", reach),
        ("payload", payload),
        ("recorded_utc", recorded_utc),
        ("fault", fault),
    ):
        if value is not None:
            row[name] = value
    if nested:
        row["request"] = request
    else:
        row.update(request)
    return row


def full_set(**kw: Any) -> list[dict[str, Any]]:
    return [
        record(j, d, f, nested=(j + (d > 0)) % 2 == 0, **kw)
        for j in range(1, 7)
        for d in (1, -1)
        for f in FRACTIONS
    ]


def write_zip(path: Path, rows: list[dict[str, Any]], robot: str = "r0") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"robots/{robot}/motion_records.jsonl", "".join(json.dumps(r) + "\n" for r in rows)
        )
    return path


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return write_tool_config(tmp_path)


def report(
    zip_path: Path, env: Path, monkeypatch: pytest.MonkeyPatch, robot: str = "r0"
) -> tuple[int, str]:
    return run_tool(["report", str(zip_path), "--robot", robot, "--config", str(env)], monkeypatch)


def document_of(zip_path: Path) -> dict[str, Any]:
    path = zip_path.with_name(f"{zip_path.stem}.motion-calibration.json")
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return result


def test_fields_may_sit_at_the_top_or_under_request_and_the_largest_values_are_used(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = full_set()
    rows.append(
        record(2, 1, 0.5, lag=0.17, settle=0.9)
    )  # a second record in a cell: the larger wins
    rows.append(record(4, -1, 1.0, stop_dist=5.5))
    rows.append(record(5, 1, 0.25, stop_dist=9.0))  # not at fraction 1.0: not part of d_cap
    zip_path = write_zip(tmp_path / "a.zip", rows)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_OK, text
    assert "51 records" in text
    document = document_of(zip_path)
    assert document["measured"] == {
        "tau_s": pytest.approx(0.17),
        "settle_s": pytest.approx(0.9),
        "d_cap_deg": pytest.approx(5.5),
        "v_cap_deg_s": 18.0,
        "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
        "tool_reach_mm": 0.0,
    }
    assert document["values"]["TRACK_LAG_S"] == pytest.approx(0.34)
    assert document["values"]["GUARD_LAG_S"] == pytest.approx(0.50)  # 0.51 clamped
    assert document["values"]["HEARTBEAT_TIMEOUT_MS"] == 200.0  # 139 ms, clamped up


def test_the_measured_cap_is_the_configured_joint_speed_cap(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    config = write_config(
        tmp_path / "config36.yaml",
        config_document(
            robots=[robot_entry("r0", "127.0.0.1")],
            server={"data_dir": str(tmp_path / "data")},
            limits={"joint_speed_cap_deg_s": 30.0},
        ),
    )
    zip_path = write_zip(tmp_path / "b.zip", full_set(stop_dist=2.0, cap=30.0))
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(config)], monkeypatch
    )
    assert code == EXIT_OK, text
    document = document_of(zip_path)
    assert document["measured"]["v_cap_deg_s"] == 30.0
    assert document["values"]["HEARTBEAT_TIMEOUT_MS"] == pytest.approx(1000 * 6.0 / 30.0)


def test_report_lists_every_missing_cell_by_name(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [r for r in full_set() if (r.get("request") or r)["joint"] not in (2, 5)]
    zip_path = write_zip(tmp_path / "c.zip", rows)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_FAILED
    assert "Coverage: INCOMPLETE, 16 cell(s) have no usable record:" in text
    for joint in (2, 5):
        for sign in ("+", "-"):
            for fraction in ("0.05", "0.25", "0.5", "1"):
                assert f"J{joint} {sign} at {fraction}: needs a released joint jog" in text
    assert document_of(zip_path)["coverage"]["complete"] is False
    assert len(document_of(zip_path)["coverage"]["missing"]) == 16


@pytest.mark.parametrize("cruise", [0.0, 0.99, 0.999])
def test_a_record_needs_at_least_one_second_at_cruise(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cruise: float
) -> None:
    rows = list(full_set())
    for r in rows:
        if (r.get("request") or r)["joint"] == 3 and (r.get("request") or r)["direction"] == 1:
            r["cruise_s"] = cruise
    zip_path = write_zip(tmp_path / "d.zip", rows)
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_FAILED
    assert text.count("needs a released joint jog") == 4  # J3 + at the four fractions


def test_exactly_one_second_at_cruise_is_enough(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    zip_path = write_zip(tmp_path / "e.zip", full_set(cruise=1.0))
    code, text = report(zip_path, env, monkeypatch)
    assert code == EXIT_OK, text


def test_report_with_an_unusable_or_wrong_configuration_exits_with_the_right_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    zip_path = write_zip(tmp_path / "f.zip", full_set())
    broken = tmp_path / "broken.yaml"
    broken.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(broken)], monkeypatch
    )
    assert code == EXIT_CONFIG
    assert not list(tmp_path.glob("*.motion-calibration.json"))
    other = write_tool_config(tmp_path / "other", "cr3", "127.0.0.1")
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(other)], monkeypatch
    )
    assert code == EXIT_FAILED
    assert 'There is no robot "r0" in the configuration' in text
    assert not list(tmp_path.glob("*.motion-calibration.json"))


def test_the_document_names_the_robot_host_and_zip_and_is_valid_json(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    zip_path = write_zip(tmp_path / "g.zip", full_set())
    assert report(zip_path, env, monkeypatch)[0] == EXIT_OK
    path = tmp_path / "g.motion-calibration.json"
    raw = path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    document = json.loads(raw)
    assert document["format_version"] == 1
    assert (document["robot_id"], document["host"]) == ("r0", "127.0.0.1")
    assert document["source_zip"] == "g.zip"
    assert document["created_utc"].endswith("Z")


def test_report_never_writes_where_the_server_reads(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    zip_path = write_zip(tmp_path / "h.zip", full_set())
    assert report(zip_path, env, monkeypatch)[0] == EXIT_OK
    assert not (tmp_path / "data").exists()
