"""T2.8 criteria 1 to 3: recording (core.md 10)."""

from __future__ import annotations

import csv
import itertools
import json
import re
import shutil
import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core import recording
from backend.core.config import Config
from backend.core.errors import CoreError
from backend.core.events import EventBus
from backend.core.recording import CSV_COLUMNS, Recorder, RecordingError, RecordingInfo
from backend.core.snapshot import FeedbackView
from backend.robot.feedback import decode
from tests.conftest import CoreFactory
from tests.coreutil import config_document, make_config
from tests.support import pack_packet, wait_until

MS = 1_000_000


def view(seq: int, *, rx_ns: int | None = None) -> FeedbackView:
    packet = decode(pack_packet({"timestamp_ms": 1000 + 8 * seq, "robot_mode": 4}))
    return FeedbackView(packet, seq, 1, rx_ns if rx_ns is not None else seq * 8 * MS, 0.0, 8)


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(tmp_path / "cfg", config_document(recording={"max_duration_s": 10}))


@pytest.fixture
def events() -> EventBus:
    return EventBus()


@pytest.fixture
def recorder(config: Config, tmp_path: Path, events: EventBus) -> Iterator[Recorder]:
    rec = Recorder(config.robots[0], config.recording, data_dir=tmp_path / "data", events=events)
    yield rec
    rec.close()


def read_rows(info: RecordingInfo) -> tuple[list[str], list[list[str]]]:
    with Path(info.path).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    return rows[0], rows[1:]


def meta_of(info: RecordingInfo) -> dict[str, Any]:
    candidates = [Path(info.path).with_suffix(".meta.json"), Path(str(info.path) + ".meta.json")]
    for path in candidates:
        if path.exists():
            document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            return document
    raise AssertionError(f"no meta file beside {info.path}")


def test_files_names_and_header(recorder: Recorder, tmp_path: Path) -> None:
    info = recorder.start()
    assert re.fullmatch(r"rec-\d{8}T\d{6}Z-cr3\.csv", info.name), info.name
    path = Path(info.path)
    assert path.parent == tmp_path / "data" / "recordings" / "cr3"
    assert path.name == info.name
    assert (info.status, info.robot_id, info.label, info.stop_reason) == (
        "recording",
        "cr3",
        None,
        None,
    )
    assert recorder.active() is not None
    assert recorder.active().name == info.name
    for i in range(1, 6):
        recorder.offer(view(i))
    final = recorder.stop()
    header, rows = read_rows(final)
    assert header == [name for name, _ in CSV_COLUMNS]
    assert len(header) == 56
    assert len(rows) == 5
    assert all(len(r) == 56 for r in rows)
    raw = path.read_bytes()
    assert raw.isascii()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    assert (final.status, final.stop_reason, final.rows, final.dropped_rows) == (
        "complete",
        "operator",
        5,
        0,
    )
    assert final.stopped_utc is not None
    assert final.size_bytes == len(raw)
    assert recorder.active() is None


def test_meta_file_content(recorder: Recorder) -> None:
    info = recorder.start(label="trial-1")
    assert info.label == "trial-1"
    assert info.name.endswith("-cr3-trial-1.csv")
    during = meta_of(info)
    assert during["status"] == "recording"
    assert during["stopped_utc"] is None
    assert during["rows"] is None
    for i in range(10, 15):
        recorder.offer(view(i))
    final = recorder.stop()
    meta = meta_of(final)
    assert meta["format_version"] == 1
    assert meta["kind"] == "cr3-dashboard recording"
    assert meta["csv_format_version"] == 1
    assert meta["name"] == info.name
    assert (meta["robot_id"], meta["model"], meta["label"]) == ("cr3", "CR3", "trial-1")
    assert (meta["status"], meta["stop_reason"], meta["rows"], meta["dropped_rows"]) == (
        "complete",
        "operator",
        5,
        0,
    )
    assert (meta["first_packet_seq"], meta["last_packet_seq"]) == (10, 14)
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", meta["started_utc"])
    assert meta["stopped_utc"]
    assert len(meta["columns"]) == 56
    assert meta["columns"][0] == {"name": "packet_seq", "unit": "count"}
    assert meta["columns"][1] == {"name": "host_time_s", "unit": "s"}
    assert [c["name"] for c in meta["columns"]] == [n for n, _ in CSV_COLUMNS]
    assert "server_version" in meta


def test_rows_have_contiguous_seq_and_host_time_from_the_first_row(recorder: Recorder) -> None:
    info = recorder.start()
    for i in range(1, 201):
        recorder.offer(view(i, rx_ns=5_000_000_000 + i * 8 * MS))
    _, rows = read_rows(recorder.stop())
    seqs = [int(r[0]) for r in rows]
    assert seqs == list(range(1, 201))
    times = [float(r[1]) for r in rows]
    assert times[0] == 0.0
    assert all(b > a for a, b in itertools.pairwise(times))
    assert times[1] == pytest.approx(0.008)
    controller = [int(r[2]) for r in rows]
    assert {b - a for a, b in itertools.pairwise(controller)} == {8}
    assert info.name


def test_only_one_recording_at_a_time_and_stop_without_one(recorder: Recorder) -> None:
    with pytest.raises(RecordingError) as not_recording:
        recorder.stop()
    assert not_recording.value.code == "not_recording"
    recorder.start()
    with pytest.raises(RecordingError) as twice:
        recorder.start()
    assert twice.value.code == "already_recording"
    assert isinstance(twice.value, CoreError)
    recorder.stop()
    recorder.start()  # and again after stopping
    recorder.stop()


@pytest.mark.parametrize(
    "label", ["", " ", "a b", "x" * 33, "caf\u00e9", "a/b", "../x", "a.b", "a\n"]
)
def test_bad_labels_are_refused(recorder: Recorder, label: str) -> None:
    with pytest.raises(RecordingError) as info:
        recorder.start(label=label)
    assert info.value.code == "invalid_request"
    assert recorder.active() is None


@pytest.mark.parametrize("label", ["a", "A-b_9", "x" * 32])
def test_good_labels_are_accepted(recorder: Recorder, label: str) -> None:
    assert recorder.start(label=label).label == label
    recorder.stop()


def test_list_delete_and_the_active_one_cannot_be_deleted(recorder: Recorder) -> None:
    first = recorder.start(label="one")
    recorder.offer(view(1))
    recorder.stop()
    time.sleep(1.1)  # file names carry seconds
    second = recorder.start(label="two")
    listed = recorder.list()
    assert [i.name for i in listed] == [
        second.name,
        first.name,
    ]  # newest first, the active one included
    with pytest.raises(RecordingError) as info:
        recorder.delete(second.name)
    assert info.value.code == "already_recording"
    recorder.stop()
    recorder.delete(first.name)
    assert [i.name for i in recorder.list()] == [second.name]
    assert not Path(first.path).exists()
    assert not list(Path(first.path).parent.glob(f"{first.name[:-4]}*"))
    for bad in ("nope.csv", "../x.csv", "..", "a/b.csv"):
        with pytest.raises(RecordingError) as missing:
            recorder.delete(bad)
        assert missing.value.code in ("not_found", "invalid_request")


def test_close_stops_with_reason_shutdown(recorder: Recorder) -> None:
    info = recorder.start()
    recorder.offer(view(1))
    recorder.close()
    meta = meta_of(info)
    assert (meta["status"], meta["stop_reason"]) == ("complete", "shutdown")
    assert recorder.active() is None
    recorder.close()  # idempotent


def test_a_recording_still_saying_recording_is_interrupted_at_start_up(
    config: Config, tmp_path: Path, events: EventBus
) -> None:
    folder = tmp_path / "data" / "recordings" / "cr3"
    folder.mkdir(parents=True)
    name = "rec-20260101T000000Z-cr3.csv"
    (folder / name).write_text(",".join(n for n, _ in CSV_COLUMNS) + "\n", encoding="utf-8")
    meta = {
        "format_version": 1,
        "kind": "cr3-dashboard recording",
        "csv_format_version": 1,
        "name": name,
        "robot_id": "cr3",
        "model": "CR3",
        "label": None,
        "server_version": "0.1.0",
        "started_utc": "2026-01-01T00:00:00Z",
        "stopped_utc": None,
        "status": "recording",
        "stop_reason": None,
        "rows": None,
        "dropped_rows": 0,
        "first_packet_seq": None,
        "last_packet_seq": None,
        "columns": [{"name": n, "unit": u} for n, u in CSV_COLUMNS],
    }
    meta_path = folder / "rec-20260101T000000Z-cr3.meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    rec = Recorder(config.robots[0], config.recording, data_dir=tmp_path / "data", events=events)
    try:
        listed = rec.list()
        assert [(i.name, i.status, i.rows) for i in listed] == [(name, "interrupted", None)]
        stored = json.loads(meta_path.read_text(encoding="utf-8"))
        assert stored["status"] == "interrupted"
        assert stored["rows"] is None
    finally:
        rec.close()


@pytest.mark.serial  # a: a rate: 125 rows a second against a writer slowed to drop them
def test_the_queue_is_2500_and_a_slow_writer_drops_rows_counted_and_visible(
    config: Config, tmp_path: Path, events: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert recording.QUEUE_CAPACITY == 2500
    real = recording.format_row

    def slow(v: FeedbackView, first: int) -> str:
        time.sleep(0.002)
        return real(v, first)

    monkeypatch.setattr(recording, "format_row", slow)
    rec = Recorder(config.robots[0], config.recording, data_dir=tmp_path / "data", events=events)
    try:
        rec.start()
        offered = 4000
        durations = []
        for i in range(1, offered + 1):
            t0 = time.perf_counter_ns()
            rec.offer(view(i))
            durations.append(time.perf_counter_ns() - t0)
        info = rec.stop()
    finally:
        rec.close()
    assert statistics.median(durations) < 100_000  # offer never blocks on the writer
    assert sorted(durations)[int(len(durations) * 0.9)] < 100_000
    assert info.dropped_rows > 0
    _, rows = read_rows(info)
    seqs = [int(r[0]) for r in rows]
    assert info.rows == len(rows)
    assert len(rows) + info.dropped_rows == offered
    assert seqs == sorted(seqs)
    gaps = sum(b - a - 1 for a, b in itertools.pairwise(seqs))
    assert gaps == info.dropped_rows - (offered - seqs[-1]) - (
        seqs[0] - 1
    )  # gaps are the dropped rows
    assert meta_of(info)["dropped_rows"] == info.dropped_rows
    warnings = [
        e for e in events.since(0, limit=1000)[0] if e.kind == "recording" and e.level == "warning"
    ]
    assert warnings  # while rows are being dropped a warning event is published (one per second)


def test_disk_low_refuses_to_start_and_stops_a_running_recording(
    config: Config, tmp_path: Path, events: EventBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = Recorder(config.robots[0], config.recording, data_dir=tmp_path / "data", events=events)
    real = shutil.disk_usage
    low = {"on": False}

    def usage(path: Any) -> Any:
        result = real(path)
        if low["on"]:
            return type(result)(result.total, result.total - 1_000_000, 1_000_000)  # 1 MB free
        return result

    monkeypatch.setattr(shutil, "disk_usage", usage)
    try:
        info = rec.start()
        for i in range(1, 11):
            rec.offer(view(i))
        low["on"] = True
        wait_until(
            lambda: rec.active() is None, 8.0, "the writer's 5 s check to stop the recording"
        )
        stopped = next(i for i in rec.list() if i.name == info.name)
        assert stopped.stop_reason == "disk_low"
        assert stopped.status == "complete"
        with pytest.raises(RecordingError) as refused:
            rec.start()
        assert refused.value.code == "disk_low"
        assert any(e.kind == "recording" for e in events.since(0, limit=100)[0])
    finally:
        rec.close()


def test_max_duration_stops_the_recording(config: Config, tmp_path: Path, events: EventBus) -> None:
    rec = Recorder(config.robots[0], config.recording, data_dir=tmp_path / "data", events=events)
    try:
        info = rec.start()  # max_duration_s is 10 in this configuration
        rec.offer(view(1))
        wait_until(lambda: rec.active() is None, 17.0, "max_duration")
        stopped = next(i for i in rec.list() if i.name == info.name)
        assert (stopped.stop_reason, stopped.status) == ("max_duration", "complete")
    finally:
        rec.close()


@pytest.mark.slow
def test_a_ten_second_recording_against_the_fake_robot(core_factory: CoreFactory) -> None:
    rig = core_factory()
    wait_until(lambda: rig.core.snapshot().health.packets_total > 20, 3.0)
    rec = rig.core.recorder()
    rec.start()
    started = time.perf_counter()
    wait_until(lambda: time.perf_counter() - started >= 10.0, 12.0)
    time.sleep(0.01)
    info = rec.stop()
    assert rig.core.snapshot().recording is None
    header, rows = read_rows(info)
    assert header == [n for n, _ in CSV_COLUMNS]
    assert len(rows) == pytest.approx(1250, abs=15)
    seqs = [int(r[0]) for r in rows]
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    times = [float(r[1]) for r in rows]
    assert all(b >= a for a, b in itertools.pairwise(times))  # packets of a cycle share a time
    controller = [int(r[2]) for r in rows]
    assert {b - a for a, b in itertools.pairwise(controller)} == {8}
    truth = rig.fake.snapshot()
    first = rows[0]
    assert [float(v) for v in first[5:11]] == pytest.approx(list(truth.joints_deg), abs=1e-4)
    assert first[4] == "4"
    assert first[47] == "50.0"
    assert (info.dropped_rows, info.rows) == (0, len(rows))
