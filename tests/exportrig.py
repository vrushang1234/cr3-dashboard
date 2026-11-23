"""The rig of T7.16e: a diagnostics export and the timing self-test beside a jog (BOARD.md rulings
174 and 175).

A real server (``python -m backend.api --sim``) as a child process with two fake robots, a seeded
"full day" of data under its data directory (two logs of 10 and 6 MB, motion records near their
4 MiB bound, 100 recordings a robot), both robots jogging and recording, a plots subscriber and two
control clients. Kinds of trial, each judged against the control of the same run:

* ``control``: a jog on each robot and nothing else;
* ``export``: a diagnostics export during the jog;
* ``selftest``: the timing self-test during the jog;
* ``both``: the self-test and an export started together;
* ``handoff``: the other robot's jog ends and its record makes the store trim a motion-record file
  just under 4 MiB, inside the first robot's jog.

Only public interfaces are used: HTTP, the control and telemetry sockets, the fake robot's control
interface (``received`` with ``time_ns``) and files under the data directory. Used by the gate test
(`tests/integration/test_export_beside_jog.py`) and the soak tool
(`tests/soak/test_export_beside_jog.py`); both judge with `judge`, so they cannot differ.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

from backend.api.schema import schema_sha256
from backend.core.recording import CSV_COLUMNS
from tests.soak.session import ArrivalPoller, Client, TelemetryClient
from tests.soakutil import Criterion, ServerProcess, ok

KINDS = ("control", "export", "selftest", "both", "handoff")
ROBOTS = ("cr3", "cr3b")

SERVOJ_LIMIT_MS = 35.0  # an interval above this is counted (ruling 160(c))
LONGEST_LIMIT_MS = 45.0
GAP_LIMIT_MS = 30.0  # the self-test's own limit is 50; beside an export it must stay well below
ALLOWED_LATE = 0.001  # the share of a kind's intervals that may exceed what the control had
SWITCH_INTERVAL_S = 0.0005
MAX_MOTION_RECORDS_BYTES = 4 * 1024 * 1024
HOLD_S = 3.0  # what a trial that has no action of its own waits with the jogs running
RECORDINGS_HOUR_S = 2400.0  # a recording is bounded to an hour; they are restarted before

_UTC = "%Y-%m-%dT%H:%M:%SZ"


# -- the data of a day of use ------------------------------------------------------------------


def stub_ui(folder: Path) -> Path:
    """A minimal valid UI build (the server serves the session token only through one), so that
    the rig needs no built frontend and works in a scratch copy of the checkout."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(
        '<!doctype html><meta name="cr3-token" content="__CR3_SESSION_TOKEN__">', encoding="utf-8"
    )
    info = {
        "buildId": "t716e-stub",
        "builtAt": "2026-01-01T00:00:00.000Z",
        "gitCommit": None,
        "apiSchemaSha256": schema_sha256(),
        "files": ["index.html"],
    }
    (folder / "build-info.json").write_text(json.dumps(info), encoding="utf-8")
    return folder


def _log_lines() -> list[bytes]:
    lines = []
    for k in range(40):
        row = {
            "ts": f"2026-11-01T08:{k % 60:02d}:00.000Z",
            "t_ns": 1_000_000_000 * k,
            "level": ("INFO", "INFO", "WARNING", "DEBUG")[k % 4],
            "logger": ("cr3.core.event", "cr3.api", "cr3.control.loop", "cr3.core.recording")[
                k % 4
            ],
            "thread": ("MainThread", "cr3-fb-cr3", "asyncio_0", "cr3-motion-cr3b")[k % 4],
            "msg": f"seed line {k}: a robot event with some text of ordinary length, k={k}",
            "robot_id": ROBOTS[k % 2],
            "data": {"what": "x", "n": k, "values": [k, k + 1, k + 2], "state": "enabled_idle"},
        }
        lines.append(json.dumps(row, separators=(",", ":")).encode("ascii") + b"\n")
    return lines


def _fill(path: Path, size: int, lines: list[bytes]) -> None:
    out = bytearray()
    while len(out) < size:
        for line in lines:
            out += line
            if len(out) >= size:
                break
    path.write_bytes(bytes(out))


def _motion_record(robot: str, k: int) -> dict[str, Any]:
    stamp = datetime(2026, 11, 1, tzinfo=UTC) + timedelta(seconds=k)
    return {
        "motion_id": uuid.uuid4().hex,
        "kind": "joint_jog",
        "owner_client_id": None,
        "hold": True,
        "request": {
            "joint": 6,
            "direction": 1,
            "effective_ns": None,
            "joint_caps_deg_s": [14.9, 14.9, 18.0, 18.0, 18.0, 18.0],
            "tool_cap_mm_s": 250.0,
        },
        "speed_fraction": 0.5,
        "v_s": 0.10193338062362638,
        "v_lim_deg_s": [0.0, 0.0, 0.0, 0.0, 0.0, 9.0],
        "path_tool_speed_mm_s": 0.0,
        "path": {"samples": 2, "length": 1.0, "dj_deg": [0.0] * 5 + [88.292961], "d_deg": 88.29},
        "lead_joint": 6,
        "start_deg": [106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039],
        "started_ns": None,
        "ended_ns": None,
        "end_reason": "released",
        "fault": None,
        "aborted": False,
        "final_s": 0.0979284872218511,
        "lag_s": 0.1189704981454835,
        "cruise_s": 0.84,
        "stop_time_s": 0.570045061,
        "stop_distance_deg": 1.708582659480939,
        "settle_time_s": 0.449800474,
        "speed_deg_s": 9.0,
        "peak_tracking_error_deg": [0.0, 0.0, 0.0, 0.0, 0.0, 1.077879492080669],
        "ticks": 53,
        "late_ticks": 0,
        "skipped_ticks": 0,
        "longest_send_interval_s": 0.030379683,
        "sends": 53,
        "guard_clamps": 0,
        "robot_id": robot,
        "recorded_utc": stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "release_reason": "pointerup",
        "plan_id": None,
        "host": "127.0.0.1",
        "simulated": True,
        "joint_speed_cap_deg_s": 18.0,
        "tool_reach_mm": 200.0,
        "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
    }


def motion_records_file(data_dir: Path, robot: str) -> Path:
    return data_dir / "state" / "motion-records" / "sim" / f"{robot}.jsonl"


def fill_motion_records(path: Path, robot: str, size: int) -> int:
    """Rewrite the records file with enough records to reach ``size`` bytes (a whole number of
    lines); returns its size."""
    path.parent.mkdir(parents=True, exist_ok=True)
    out = bytearray()
    k = 0
    while True:
        line = json.dumps(_motion_record(robot, k), separators=(",", ":")).encode("ascii") + b"\n"
        if len(out) + len(line) > size:
            break
        out += line
        k += 1
    path.write_bytes(bytes(out))
    return len(out)


def seed_day_of_data(data_dir: Path, recordings: int = 100) -> None:
    """What a server finds after a day of use: logs at their bounds, motion records near theirs,
    ``recordings`` finished recordings a robot. Written before the server starts."""
    shutil.rmtree(data_dir, ignore_errors=True)
    logs = data_dir / "logs"
    logs.mkdir(parents=True)
    lines = _log_lines()
    _fill(logs / "server.jsonl.1", 10 * 1024 * 1024 - 4096, lines)
    _fill(logs / "server.jsonl", 6 * 1024 * 1024, lines)
    for robot in ROBOTS:
        fill_motion_records(motion_records_file(data_dir, robot), robot, int(3.9 * 1024 * 1024))
        folder = data_dir / "recordings" / robot
        folder.mkdir(parents=True)
        header = ",".join(name for name, _ in CSV_COLUMNS)
        row = ",".join(["0.0"] * len(CSV_COLUMNS))
        body = (header + "\n" + "\n".join([row] * 120) + "\n").encode("ascii")
        for k in range(recordings):
            started = datetime(2026, 11, 1, tzinfo=UTC) + timedelta(minutes=k)
            name = f"rec-{started.strftime('%Y%m%dT%H%M%SZ')}-{robot}-seed{k}.csv"
            (folder / name).write_bytes(body)
            meta = {
                "format_version": 1,
                "kind": "cr3-dashboard recording",
                "csv_format_version": 1,
                "name": name,
                "robot_id": robot,
                "model": "CR3",
                "label": f"seed{k}",
                "server_version": "0.1.0",
                "started_utc": started.strftime(_UTC),
                "stopped_utc": (started + timedelta(seconds=30)).strftime(_UTC),
                "status": "complete",
                "stop_reason": "operator",
                "rows": 120,
                "dropped_rows": 0,
                "first_packet_seq": 1,
                "last_packet_seq": 120,
                "columns": [{"name": n, "unit": u} for n, u in CSV_COLUMNS],
            }
            (folder / name.replace(".csv", ".meta.json")).write_text(
                json.dumps(meta, indent=1), encoding="utf-8"
            )


# -- the run -----------------------------------------------------------------------------------


@dataclass
class Trial:
    """What one trial measured."""

    kind: str
    index: int
    intervals_ms: dict[str, list[float]] = field(default_factory=dict)
    backlog_delta: dict[str, int] = field(default_factory=dict)
    selftest_checks: list[dict[str, Any]] | None = None
    selftest_status: int | None = None
    export_status: int | None = None
    export_s: float | None = None
    export_path: str | None = None
    load: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    trim_seen: bool | None = None  # handoff only: the store trimmed the file inside the jog

    def all_intervals(self) -> list[float]:
        return [iv for values in self.intervals_ms.values() for iv in values]


class Rig:
    """One server, two fake robots, both jogging when a trial runs."""

    def __init__(self, work_dir: Path, *, selftest_s: float = 10.0, recordings: int = 100) -> None:
        self.work_dir = work_dir
        self.selftest_s = selftest_s
        self.server = ServerProcess(work_dir, ui_dir=stub_ui(work_dir / "ui"))
        seed_day_of_data(self.server.data_dir, recordings)
        self.clients: dict[str, Client] = {}
        self.plots: TelemetryClient | None = None
        self.polls: dict[str, ArrivalPoller] = {}
        self._recordings_started = 0.0
        self.counts: dict[str, int] = {}

    # -- set-up and tear-down ------------------------------------------------------------------

    def start(self) -> None:
        server = self.server
        server.start()
        c1 = Client(server, "rig-a")
        c1.until(lambda: c1.holds("cr3") and c1.holds("cr3b"), 5.0, "c1 holds both")
        c1.send({"type": "lock_release", "robot_id": "cr3b"})
        c1.until(lambda: not c1.holds("cr3b"), 5.0, "c1 released cr3b")
        c2 = Client(server, "rig-b")
        c2.lock("cr3b")
        self.clients = {"cr3": c1, "cr3b": c2}
        for robot, client in self.clients.items():
            client.enable(robot)
            reply = client.http.put(f"/robots/{robot}/speed", json={"fraction": 0.5})
            assert reply.status_code == 200, reply.text
        self.plots = TelemetryClient(server)
        self.polls = {robot: ArrivalPoller(server, robot) for robot in ROBOTS}
        c1.report_selftest = True  # control pings every 100 ms, the page "visible"
        self._start_recordings()
        time.sleep(3.0)

    def _start_recordings(self) -> None:
        for robot, client in self.clients.items():
            client.post(f"/robots/{robot}/recordings", expect=(200, 201, 409), label="rig")
        self._recordings_started = time.perf_counter()

    def close(self) -> int | None:
        for client in self.clients.values():
            client.close()
        if self.plots is not None:
            self.plots.close()
        return self.server.stop()

    # -- one trial -----------------------------------------------------------------------------

    def _joint6(self, robot: str) -> float:
        return float(self.clients[robot].state(robot)["feedback"]["joints_deg"][5])

    def _jog(self, robot: str) -> str:
        direction = -1 if self._joint6(robot) > 0 else 1
        return self.clients[robot].start_motion(
            robot, {"kind": "joint_jog", "joint": 6, "direction": direction}
        )

    def _backlog(self) -> dict[str, int]:
        return {r: int(c.state(r)["health"]["backlog_events"]) for r, c in self.clients.items()}

    def _export(self, trial: Trial) -> None:
        began = time.perf_counter()
        reply = self.clients["cr3"].http.post("/diagnostics", json={"note": "t716e"})
        trial.export_s = time.perf_counter() - began
        trial.export_status = reply.status_code
        if reply.status_code == 201:
            trial.export_path = str(reply.json().get("path"))

    def _selftest(self, trial: Trial, *, wait: bool = True) -> None:
        client = self.clients["cr3"]
        reply = client.http.post("/selftest", json={"duration_s": self.selftest_s})
        trial.selftest_status = reply.status_code
        if not wait:
            return
        self._wait_selftest(trial)

    def _wait_selftest(self, trial: Trial) -> None:
        client = self.clients["cr3"]
        deadline = time.perf_counter() + self.selftest_s + 20.0
        body: dict[str, Any] = {}
        while time.perf_counter() < deadline:
            body = client.http.get("/selftest").json()
            if not body["running"]:
                break
            time.sleep(0.25)
        latest = body.get("latest") or {}
        trial.selftest_checks = list(latest.get("checks", []))

    def run_trial(self, kind: str) -> Trial:
        index = self.counts.get(kind, 0)
        self.counts[kind] = index + 1
        if time.perf_counter() - self._recordings_started > RECORDINGS_HOUR_S:
            for robot, client in self.clients.items():
                client.post(f"/robots/{robot}/recordings/stop", expect=(200, 409))
            self._start_recordings()
        trial = Trial(kind, index)
        trial.load = list(os.getloadavg()) if hasattr(os, "getloadavg") else []
        for robot, client in self.clients.items():
            client.rest(robot)
        backlog0 = self._backlog()
        for poll in self.polls.values():
            poll.start()
        motions: dict[str, str] = {}
        ended: set[str] = set()
        for robot in ROBOTS:
            if kind == "handoff" and robot == "cr3b":
                continue
            motions[robot] = self._jog(robot)
        time.sleep(1.0)
        try:
            self._act(kind, trial, motions, ended)
        except Exception as exc:  # noqa: BLE001 - recorded; the trial still ends its jogs
            trial.errors.append(f"action: {exc!r}")
        time.sleep(1.0)
        for robot, motion_id in motions.items():
            if robot in ended:
                continue
            try:
                self.clients[robot].end_motion(motion_id, robot)
            except Exception as exc:  # noqa: BLE001
                trial.errors.append(f"end {robot}: {exc!r}")
        time.sleep(0.3)
        for robot, poll in self.polls.items():
            times = poll.stop()
            trial.intervals_ms[robot] = [(b - a) / 1e6 for a, b in pairwise(times)]
        after = self._backlog()
        trial.backlog_delta = {r: after[r] - backlog0[r] for r in ROBOTS}
        return trial

    def _act(self, kind: str, trial: Trial, motions: dict[str, str], ended: set[str]) -> None:
        began = time.perf_counter()
        if kind == "control":
            time.sleep(HOLD_S)
        elif kind == "export":
            self._export(trial)
            self._hold_until(began)
        elif kind == "selftest":
            self._selftest(trial)
        elif kind == "both":
            go = threading.Barrier(2)

            def selftest() -> None:
                go.wait()
                self._selftest(trial, wait=False)

            thread = threading.Thread(target=selftest, name="rig-selftest")
            thread.start()
            go.wait()
            self._export(trial)
            thread.join()
            self._wait_selftest(trial)
        elif kind == "handoff":
            self._handoff(trial, motions, ended)
            self._hold_until(began)
        else:
            raise ValueError(kind)

    @staticmethod
    def _hold_until(began: float) -> None:
        rest = began + HOLD_S - time.perf_counter()
        if rest > 0:
            time.sleep(rest)

    def _handoff(self, trial: Trial, motions: dict[str, str], ended: set[str]) -> None:
        """``cr3b`` jogs and stops; its record makes the store trim a file just under the bound."""
        path = motion_records_file(self.server.data_dir, "cr3b")
        # The file is made whole lines, ending a few hundred bytes under the bound.
        top_up_motion_records(path, "cr3b")
        sized = path.stat().st_size
        time.sleep(0.5)
        motions["cr3b"] = self._jog("cr3b")
        time.sleep(1.5)
        self.clients["cr3b"].end_motion(motions["cr3b"], "cr3b")
        ended.add("cr3b")
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline and path.stat().st_size >= sized:
            time.sleep(0.05)
        trial.trim_seen = path.stat().st_size < sized

    # -- the whole of it -----------------------------------------------------------------------

    def run(self, rounds: int, kinds: Iterable[str] = KINDS) -> list[Trial]:
        """``rounds`` rounds of ``kinds``, interleaved (every round runs each kind once)."""
        trials = []
        for _ in range(rounds):
            for kind in kinds:
                trials.append(self.run_trial(kind))
        return trials

    def manifest(self, trial: Trial) -> dict[str, Any]:
        """``manifest.json`` of the export of ``trial``."""
        assert trial.export_path is not None
        path = Path(trial.export_path)
        if not path.is_absolute():
            path = self.server.data_dir / path
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read("manifest.json").decode("utf-8"))


def top_up_motion_records(path: Path, robot: str) -> int:
    """Append records to ``path`` until it is just under the store's bound (a few hundred bytes),
    so that the next record the server writes makes it trim. Returns the new size."""
    size = path.stat().st_size
    out = bytearray()
    while True:
        line = json.dumps(_motion_record(robot, 0), separators=(",", ":")).encode("ascii") + b"\n"
        if size + len(out) + len(line) > MAX_MOTION_RECORDS_BYTES - 200:
            break
        out += line
    with path.open("ab") as handle:
        handle.write(bytes(out))
    return path.stat().st_size


# -- the judging -------------------------------------------------------------------------------


def _over(values: list[float]) -> int:
    return sum(1 for v in values if v > SERVOJ_LIMIT_MS)


def judge(trials: list[Trial], *, manifest_switch_s: float | None = None) -> list[Criterion]:
    """The criteria of the task, each against the same run's control; PASS or FAIL per criterion."""
    by_kind: dict[str, list[Trial]] = {}
    for trial in trials:
        by_kind.setdefault(trial.kind, []).append(trial)
    control = [iv for t in by_kind.get("control", []) for iv in t.all_intervals()]
    control_over = _over(control)
    out: list[Criterion] = []

    rises = [
        f"{t.kind}#{t.index} {t.backlog_delta}"
        for t in trials
        if any(v > 0 for v in t.backlog_delta.values())
    ]
    out.append(
        ok(
            1,
            "backlog_events",
            "no increase in any trial",
            f"{len(rises)} trials rose {rises[:4]}",
            not rises,
        )
    )

    rows = []
    bad = []
    for kind in KINDS:
        values = [iv for t in by_kind.get(kind, []) for iv in t.all_intervals()]
        if not values:
            continue
        over = _over(values)
        allowed = control_over + ALLOWED_LATE * len(values)
        rows.append(f"{kind} {over}/{len(values)}")
        if kind != "control" and over > allowed:
            bad.append(f"{kind} {over} > {allowed:.1f}")
    out.append(
        ok(
            2,
            "ServoJ intervals above 35 ms",
            "per kind at most control's count + 0.1 % of the kind's intervals",
            f"control {control_over}/{len(control)}; {'; '.join(rows)}"
            + (f"; EXCEEDED: {'; '.join(bad)}" if bad else ""),
            not bad and bool(control),
        )
    )

    longest = max((iv for t in trials for iv in t.all_intervals()), default=None)
    where = ""
    if longest is not None:
        worst = max(trials, key=lambda t: max(t.all_intervals(), default=0.0))
        where = f" ({worst.kind}#{worst.index})"
    out.append(
        ok(
            3,
            "longest ServoJ interval",
            f"at most {LONGEST_LIMIT_MS:.0f} ms",
            "no intervals" if longest is None else f"{longest:.1f} ms{where}",
            None if longest is None else longest <= LONGEST_LIMIT_MS,
        )
    )

    failed: list[str] = []
    measured = 0
    for t in trials:
        if t.kind not in ("both", "selftest") or t.selftest_checks is None:
            continue
        measured += 1
        failed += [
            f"{t.kind}#{t.index} {c['name']}={c['value']}"
            for c in t.selftest_checks
            if c.get("passed") is False and c["name"] != "tick_late_fraction"
        ]
    out.append(
        ok(
            4,
            "self-test checks",
            "no check but tick_late_fraction fails",
            f"{measured} self-tests; failed: {failed[:6] if failed else 'none'}",
            None if not measured else not failed,
        )
    )

    gaps = [
        (float(c["value"]), t)
        for t in trials
        if t.kind in ("both", "selftest")
        for c in (t.selftest_checks or [])
        if c["name"] == "publish_gap_max_ms" and c.get("value") is not None
    ]
    worst_gap = max(gaps, key=lambda pair: pair[0], default=None)
    out.append(
        ok(
            5,
            "publish_gap_max_ms",
            f"at most {GAP_LIMIT_MS:.0f} ms",
            "no self-test"
            if worst_gap is None
            else f"{worst_gap[0]:.1f} ms of {len(gaps)} self-tests",
            None if worst_gap is None else worst_gap[0] <= GAP_LIMIT_MS,
        )
    )

    errors = [f"{t.kind}#{t.index} {e}" for t in trials for e in t.errors]
    errors += [
        f"{t.kind}#{t.index} export {t.export_status}"
        for t in trials
        if t.export_status not in (None, 201)
    ]
    errors += [
        f"{t.kind}#{t.index} self-test {t.selftest_status}"
        for t in trials
        if t.selftest_status not in (None, 200, 201, 202)
    ]
    errors += [f"handoff#{t.index} no trim" for t in by_kind.get("handoff", []) if not t.trim_seen]
    out.append(
        ok(
            6,
            "the trials ran as planned",
            "no error, every action done",
            f"{errors[:4] or 'none'}",
            not errors,
        )
    )
    if manifest_switch_s is not None:
        out.append(
            ok(
                7,
                "environment.interpreter.switch_interval_s",
                f"{SWITCH_INTERVAL_S}",
                f"{manifest_switch_s}",
                manifest_switch_s == SWITCH_INTERVAL_S,
            )
        )
    return out


def report(criteria: list[Criterion]) -> str:
    return "\n".join(
        f"{c.number} {c.status} {c.figure}: {c.measured} [{c.limit}]" for c in criteria
    )
