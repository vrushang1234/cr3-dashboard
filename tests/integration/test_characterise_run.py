"""T5.8 (M5 section 7.3, motion.md 16) on bundles made by real jogs against the fake robot.

Two characterisation runs are made once per module: 48 released joint jogs (6 joints, both
directions, speed fractions 0.05, 0.25, 0.5 and 1.0) through the real core with the fake robot's
`follower_tau_factor` at 1.0 and at 2.0, exported as real diagnostics zips (the records of four
fake robots, one per speed fraction, put into robot `r0`'s member: see `tests/charutil.py`). The
tool's `report` and `apply` are run on them; the prompt of `apply` is driven through standard
input, as the phase tool's tests do, and the final test starts a core on the applied file.

The fake follower's time constant is `follower_tau_factor * 0.1 s` (fake-robot.md 9.1).
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from backend.core.calibration import calibration_path
from backend.session.phase_lock import grant_for
from backend.tools._common import EXIT_FAILED, EXIT_OK, EXIT_RUNNING
from tests.charutil import Bundle, make_bundle, run_tool, write_tool_config
from tests.childproc import hold_instance
from tests.conftest import CoreFactory
from tests.motionutil import fake_config
from tests.phase2 import snap

pytestmark = [
    pytest.mark.slow,
    pytest.mark.serial,  # c: four fake robots jogging in real time at once
    pytest.mark.timeout(400),
]

FACTORS = (1.0, 2.0)


@pytest.fixture(scope="module")
def bundles(tmp_path_factory: pytest.TempPathFactory) -> dict[float, Bundle]:
    return {f: make_bundle(tmp_path_factory.mktemp(f"run{f:g}"), f) for f in FACTORS}


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A configuration for robot r0 and its own data folder; the robot lock kept out of the way."""
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    return write_tool_config(tmp_path)


def records(bundle: Bundle) -> list[dict[str, Any]]:
    return bundle.records


def reported(bundle: Bundle, env: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str, dict]:
    code, text = run_tool(
        ["report", str(bundle.zip_path), "--robot", "r0", "--config", str(env)], monkeypatch
    )
    document_path = bundle.zip_path.with_name(f"{bundle.zip_path.stem}.motion-calibration.json")
    document = json.loads(document_path.read_text(encoding="utf-8"))
    return code, text, document


# -- the bundles themselves ----------------------------------------------------------------------


@pytest.mark.parametrize("factor", FACTORS)
def test_the_run_has_one_released_record_per_cell_with_enough_cruise(
    bundles: dict[float, Bundle], factor: float
) -> None:
    rows = records(bundles[factor])
    assert len(rows) == 48
    cells = {(r["request"]["joint"], r["request"]["direction"], r["speed_fraction"]) for r in rows}
    assert len(cells) == 48
    for r in rows:
        assert r["kind"] == "joint_jog"
        assert r["end_reason"] == "released"
        assert r["fault"] is None
        assert r["cruise_s"] >= 1.0
    with zipfile.ZipFile(bundles[factor].zip_path) as archive:
        assert "robots/r0/motion_records.jsonl" in archive.namelist()
        assert "robots/r0/motion_health.json" in archive.namelist()


# -- report --------------------------------------------------------------------------------------


@pytest.mark.parametrize("factor", FACTORS)
def test_report_on_a_complete_run_prints_the_table_and_writes_the_document(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, factor: float
) -> None:
    bundle = bundles[factor]
    code, text, document = reported(bundle, env, monkeypatch)
    assert code == EXIT_OK, text
    assert "48 records" in text
    assert "Coverage: complete, all 48 cells." in text
    for joint in range(1, 7):
        for fraction in ("0.05", "0.25", "0.5", "1"):
            assert f"J{joint}    +   {fraction} " in text or f"J{joint}    -   {fraction} " in text
    assert document["format_version"] == 1
    assert document["robot_id"] == "r0"
    assert document["host"] == "127.0.0.1"
    assert document["source_zip"] == bundle.zip_path.name
    assert document["coverage"] == {"complete": True, "missing": []}
    assert "applied_utc" not in document  # `report` never applies
    assert set(document["values"]) == {
        "TRACK_LAG_S", "GUARD_LAG_S", "SETTLE_TIMEOUT_S", "STOP_PLANNED_TIMEOUT_S",
        "HEARTBEAT_TIMEOUT_MS",
    }  # fmt: skip
    assert not calibration_path(env.parent / "data", "r0").exists()  # nothing stored


@pytest.mark.parametrize("factor", FACTORS)
def test_the_derived_values_follow_the_formulas_and_the_clamps_of_motion_md_16(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, factor: float
) -> None:
    rows = records(bundles[factor])
    _, _, document = reported(bundles[factor], env, monkeypatch)
    # an independent calculation from the records themselves
    tau = max(r["lag_s"] for r in rows)
    settle = max(r["settle_time_s"] for r in rows)
    d_cap = max(r["stop_distance_deg"] for r in rows if r["speed_fraction"] == 1.0)
    clamp = lambda x, lo, hi: min(max(x, lo), hi)  # noqa: E731
    track = clamp(2.0 * tau, 0.05, 0.40)
    guard = clamp(3.0 * tau, track + 0.05, 0.50)
    settle_timeout = clamp(2.0 * settle, 0.5, 2.0)
    stop = clamp(0.5 + settle_timeout, 1.0, 2.5)
    heartbeat = clamp(1000.0 * (8.0 - d_cap) / 18.0, 200.0, 300.0)
    measured = document["measured"]
    assert measured["tau_s"] == pytest.approx(tau)
    assert measured["settle_s"] == pytest.approx(settle)
    assert measured["d_cap_deg"] == pytest.approx(d_cap)
    assert measured["v_cap_deg_s"] == 18.0
    values = document["values"]
    assert values["TRACK_LAG_S"] == pytest.approx(track)
    assert values["GUARD_LAG_S"] == pytest.approx(guard)
    assert values["SETTLE_TIMEOUT_S"] == pytest.approx(settle_timeout)
    assert values["STOP_PLANNED_TIMEOUT_S"] == pytest.approx(stop)
    assert values["HEARTBEAT_TIMEOUT_MS"] == pytest.approx(heartbeat)
    # every value inside its bounds
    assert 0.05 <= values["TRACK_LAG_S"] <= 0.40
    assert values["TRACK_LAG_S"] + 0.05 - 1e-9 <= values["GUARD_LAG_S"] <= 0.50
    assert 0.5 <= values["SETTLE_TIMEOUT_S"] <= 2.0
    assert 1.0 <= values["STOP_PLANNED_TIMEOUT_S"] <= 2.5
    assert 200.0 <= values["HEARTBEAT_TIMEOUT_MS"] <= 300.0


def test_with_a_follower_twice_as_slow_the_values_hit_their_clamps(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, slow = reported(bundles[2.0], env, monkeypatch)
    values = slow["values"]
    assert values["TRACK_LAG_S"] == 0.40  # 2 x tau is above 0.40
    assert values["GUARD_LAG_S"] == 0.50  # 3 x tau is above 0.50
    assert values["HEARTBEAT_TIMEOUT_MS"] == 200.0  # the stop travels 6 deg: 111 ms, clamped up


def test_the_measured_lag_follows_the_followers_time_constant_factor(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, one = reported(bundles[1.0], env, monkeypatch)
    _, _, two = reported(bundles[2.0], env, monkeypatch)
    tau1, tau2 = one["measured"]["tau_s"], two["measured"]["tau_s"]
    # doubling the fake's time constant (0.1 s to 0.2 s) adds about 0.1 s to the measured lag
    assert tau2 - tau1 == pytest.approx(0.1, rel=0.10)
    assert tau2 > 1.5 * tau1
    assert one["measured"]["settle_s"] < two["measured"]["settle_s"]
    assert one["measured"]["d_cap_deg"] < two["measured"]["d_cap_deg"]


# the most the command and the measurement can add to the trailing time: one tick (30 ms) from a
# target being computed to the next one, and one feedback period (8 ms), rounded up
TRANSPORT_DELAY_MAX_S = 0.040


@pytest.mark.parametrize("factor", FACTORS)
def test_the_reported_tau_is_the_fakes_time_constant_plus_the_transport_delay(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, factor: float
) -> None:
    # M5 7.3 acceptance (1) as amended by BOARD.md ruling 79: the reported tau is the time the arm
    # trails its target (`motion.md` 16), which on the fake robot is the follower's time constant
    # (follower_tau_factor x 0.100 s) plus the transport delay, never less than the time constant
    _, _, document = reported(bundles[factor], env, monkeypatch)
    time_constant_s = factor * 0.100
    tau_s = document["measured"]["tau_s"]
    assert 0.95 * time_constant_s <= tau_s <= time_constant_s + TRANSPORT_DELAY_MAX_S


# -- coverage ------------------------------------------------------------------------------------


def zip_without(source: Bundle, target: Path, drop: Any) -> Path:
    """A copy of the bundle whose records exclude those for which `drop(record)` is true."""
    with zipfile.ZipFile(source.zip_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    kept = [json.dumps(r) + "\n" for r in source.records if not drop(r)]
    members["robots/r0/motion_records.jsonl"] = "".join(kept).encode("utf-8")
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return target


def cell(r: dict[str, Any]) -> tuple[int, int, float]:
    return r["request"]["joint"], r["request"]["direction"], r["speed_fraction"]


def test_incomplete_coverage_names_each_missing_cell_and_cannot_be_applied(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = bundles[1.0]

    def drop(r: dict[str, Any]) -> bool:
        return cell(r) in {(3, -1, 0.5), (6, 1, 1.0)}

    zip_path = zip_without(source, tmp_path / "gaps.zip", drop)
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(env)], monkeypatch
    )
    assert code == EXIT_FAILED
    assert "Coverage: INCOMPLETE, 2 cell(s) have no usable record" in text
    assert "J3 - at 0.5: needs a released joint jog" in text
    assert "J6 + at 1: needs a released joint jog" in text
    assert text.count("needs a released joint jog") == 2
    assert "It cannot be applied" in text
    document_path = tmp_path / "gaps.motion-calibration.json"
    document = json.loads(document_path.read_text(encoding="utf-8"))
    assert document["coverage"] == {"complete": False, "missing": [[3, -1, 0.5], [6, 1, 1.0]]}
    # apply refuses it, whatever is typed
    code, text = run_tool(
        ["apply", str(document_path), "--robot", "r0", "--config", str(env)],
        monkeypatch,
        "r0 calibration",
    )
    assert code == EXIT_FAILED
    assert "coverage is incomplete" in text
    assert "Nothing was changed." in text
    assert not calibration_path(env.parent / "data", "r0").exists()


@pytest.mark.parametrize(
    ("what", "unusable"),
    [
        ("a record with less than 1 s at cruise", lambda r: r.update(cruise_s=0.9)),
        ("a record that ended in a fault", lambda r: r.update(end_reason="fault")),
        ("a record that ended by arriving", lambda r: r.update(end_reason="arrived")),
        ("a record with no lag", lambda r: r.update(lag_s=None)),
        ("a record of another kind", lambda r: r.update(kind="cartesian_step")),
    ],
)
def test_a_cell_whose_only_record_is_unusable_counts_as_missing(
    bundles: dict[float, Bundle],
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    what: str,
    unusable: Any,
) -> None:
    source = bundles[1.0]
    spoiled = []
    for r in source.records:
        copy = json.loads(json.dumps(r))
        if cell(copy) == (2, 1, 0.25):
            unusable(copy)
        spoiled.append(copy)
    with zipfile.ZipFile(source.zip_path) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    members["robots/r0/motion_records.jsonl"] = "".join(
        json.dumps(r) + "\n" for r in spoiled
    ).encode()
    zip_path = tmp_path / "spoiled.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    code, text = run_tool(
        ["report", str(zip_path), "--robot", "r0", "--config", str(env)], monkeypatch
    )
    assert code == EXIT_FAILED, what
    assert "J2 + at 0.25: needs a released joint jog" in text, what
    assert text.count("needs a released joint jog") == 1


def test_report_refuses_a_zip_without_the_robots_records_and_one_that_is_not_a_zip(
    env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = tmp_path / "empty.zip"
    with zipfile.ZipFile(empty, "w") as archive:
        archive.writestr("manifest.json", "{}")
    code, text = run_tool(
        ["report", str(empty), "--robot", "r0", "--config", str(env)], monkeypatch
    )
    assert code == EXIT_FAILED
    assert "robots/r0/motion_records.jsonl" in text
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"this is not a zip")
    code, text = run_tool(["report", str(junk), "--robot", "r0", "--config", str(env)], monkeypatch)
    assert code == EXIT_FAILED
    assert "cannot be read as a diagnostics zip" in text
    assert not list(tmp_path.glob("*.motion-calibration.json"))


# -- apply: the refusals, the confirmation, the backup -------------------------------------------


def make_document(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, factor: float = 1.0
) -> Path:
    code, text, _ = reported(bundles[factor], env, monkeypatch)
    assert code == EXIT_OK, text
    return bundles[factor].zip_path.with_name(
        f"{bundles[factor].zip_path.stem}.motion-calibration.json"
    )


def stored(env: Path) -> Path:
    return calibration_path(env.parent / "data", "r0")


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "r0 calibration ",
        "R0 calibration",
        "r0  calibration",
        "yes",
        "r0 phase 0 passed",
        "r1 calibration",
    ],
)
def test_anything_but_the_exact_confirmation_changes_nothing(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, typed: str
) -> None:
    document = make_document(bundles, env, monkeypatch)
    code, text = run_tool(
        ["apply", str(document), "--robot", "r0", "--config", str(env)], monkeypatch, typed
    )
    assert code == EXIT_FAILED
    assert 'Type "r0 calibration" to confirm' in text
    assert "Not confirmed. Nothing was changed." in text
    assert not stored(env).exists()
    assert not (env.parent / "data" / "backups").exists()


def test_apply_needs_a_terminal(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = make_document(bundles, env, monkeypatch)
    code, text = run_tool(
        ["apply", str(document), "--robot", "r0", "--config", str(env)],
        monkeypatch,
        "r0 calibration",
        tty=False,
    )
    assert code == EXIT_FAILED
    assert "This command must be typed at the PC." in text
    assert not stored(env).exists()


def test_apply_is_refused_while_a_server_holds_the_lock(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = make_document(bundles, env, monkeypatch)
    child = hold_instance(env.parent / "data", need_robot_lock=False)
    try:
        assert child.status == "held"
        code, text = run_tool(
            ["apply", str(document), "--robot", "r0", "--config", str(env)],
            monkeypatch,
            "r0 calibration",
        )
    finally:
        child.finish()
    assert code == EXIT_RUNNING
    assert "Stop the dashboard first." in text
    assert not stored(env).exists()


def test_apply_refuses_documents_that_do_not_fit_the_robot_or_the_measurements(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good = json.loads(make_document(bundles, env, monkeypatch).read_text(encoding="utf-8"))

    def doc(**change: Any) -> dict[str, Any]:
        out = json.loads(json.dumps(good))
        for key, value in change.items():
            if key.startswith("values_"):
                out["values"][key.removeprefix("values_")] = value
            else:
                out[key] = value
        return out

    cases = {
        "another robot": doc(robot_id="r1"),
        "another host": doc(host="192.168.5.99"),
        "another format": doc(format_version=2),
        "no values": doc(values=None),
        "a value that does not follow the measurements": doc(values_TRACK_LAG_S=0.33),
        "a value outside its bounds": doc(values_HEARTBEAT_TIMEOUT_MS=900.0),
        "a non-numeric value": doc(values_SETTLE_TIMEOUT_S="long"),
    }
    for name, document in cases.items():
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        code, text = run_tool(
            ["apply", str(path), "--robot", "r0", "--config", str(env)],
            monkeypatch,
            "r0 calibration",
        )
        assert code == EXIT_FAILED, name
        assert "Nothing was changed." in text, name
        assert not stored(env).exists(), name
    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text("{ not json", encoding="utf-8")
    code, text = run_tool(
        ["apply", str(unreadable), "--robot", "r0", "--config", str(env)],
        monkeypatch,
        "r0 calibration",
    )
    assert code == EXIT_FAILED
    assert "cannot be read as a calibration document" in text
    code, text = run_tool(
        ["apply", str(tmp_path / "missing.json"), "--robot", "r0", "--config", str(env)],
        monkeypatch,
        "x",
    )
    assert code == EXIT_FAILED
    code, text = run_tool(
        ["apply", str(unreadable), "--robot", "nobody", "--config", str(env)], monkeypatch, "x"
    )
    assert code == EXIT_FAILED
    assert 'There is no robot "nobody" in config.yaml.' in text
    assert not stored(env).exists()


def test_the_right_confirmation_stores_the_document_atomically_and_keeps_a_backup(
    bundles: dict[float, Bundle], env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = make_document(bundles, env, monkeypatch, 1.0)
    code, text = run_tool(
        ["apply", str(first), "--robot", "r0", "--config", str(env)], monkeypatch, "r0 calibration"
    )
    assert code == EXIT_OK, text
    assert "Robot r0 at 127.0.0.1" in text
    assert "TRACK_LAG_S = " in text
    assert f"Calibration for r0 stored at {stored(env)}" in text
    assert "previous calibration" not in text  # there was none
    one = json.loads(stored(env).read_text(encoding="utf-8"))
    source = json.loads(first.read_text(encoding="utf-8"))
    assert one["applied_utc"].endswith("Z")
    assert {k: v for k, v in one.items() if k != "applied_utc"} == source
    assert [p.name for p in stored(env).parent.iterdir()] == ["r0.json"]  # no temporary file
    # a second application keeps the first as a backup
    second = make_document(bundles, env, monkeypatch, 2.0)
    code, text = run_tool(
        ["apply", str(second), "--robot", "r0", "--config", str(env)], monkeypatch, "r0 calibration"
    )
    assert code == EXIT_OK, text
    assert "The previous calibration is kept at " in text
    two = json.loads(stored(env).read_text(encoding="utf-8"))
    assert two["values"] != one["values"]
    backups = [p for p in (env.parent / "data" / "backups").rglob("*") if p.is_file()]
    assert len(backups) == 1
    assert json.loads(backups[0].read_text(encoding="utf-8"))["values"] == one["values"]


# -- the round trip: a server started afterwards uses the applied file ---------------------------


@pytest.mark.parametrize("factor", FACTORS)
def test_a_core_started_after_apply_reports_and_uses_the_applied_calibration(
    bundles: dict[float, Bundle],
    env: Path,
    monkeypatch: pytest.MonkeyPatch,
    core_factory: CoreFactory,
    tmp_path: Path,
    factor: float,
) -> None:
    document = make_document(bundles, env, monkeypatch, factor)
    code, text = run_tool(
        ["apply", str(document), "--robot", "r0", "--config", str(env)],
        monkeypatch,
        "r0 calibration",
    )
    assert code == EXIT_OK, text
    applied = json.loads(stored(env).read_text(encoding="utf-8"))
    # the tool wrote it where a core of robot r0 reads it: tmp_path / "data", the rig's folder
    assert env.parent == tmp_path
    rig = core_factory(
        robot_id="r0",
        fake_config=fake_config(),
        robot_extra={"joint_limits_deg": [[-150, 150]] * 6},
        granted=grant_for(2, simulated=False),
        simulated=False,
    )
    health = dict(rig.core.diagnostics_view().motion_health or {})
    in_use = health["calibration"]
    assert in_use["provisional"] is False
    assert in_use["source"].startswith("calibration file")
    assert bundles[factor].zip_path.name in in_use["source"]
    assert in_use["values"] == pytest.approx(applied["values"])
    control = snap(rig).control
    assert control.calibration_applied is True
    assert control.heartbeat_timeout_ms == pytest.approx(applied["values"]["HEARTBEAT_TIMEOUT_MS"])
    notices = [e for e in rig.events.since(0, limit=5000)[0] if e.kind == "notice"]
    assert not [n for n in notices if str(n.data.get("code", "")).startswith("calibration")]
