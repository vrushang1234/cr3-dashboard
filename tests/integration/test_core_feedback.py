"""T2.7 criterion 4: read cycles, drain-to-newest and the counters of core.md 4.3."""

from __future__ import annotations

import csv
import threading
import time
from pathlib import Path

import pytest

from backend.core.snapshot import RobotSnapshot
from backend.core.state_machine import RobotState
from backend.core.tracker import is_fresh
from tests.conftest import CoreFactory, CoreRig
from tests.support import wait_until


def snap(rig: CoreRig) -> RobotSnapshot:
    return rig.core.snapshot()


def ready(rig: CoreRig) -> None:
    wait_until(lambda: snap(rig).state is RobotState.DISABLED, 3.0)
    wait_until(lambda: snap(rig).health.packets_total >= 100, 3.0, "100 packets")


def fresh_now(rig: CoreRig) -> bool:
    return is_fresh(snap(rig).feedback, time.perf_counter_ns())


def test_a_healthy_stream_is_fresh(core_factory: CoreFactory) -> None:
    rig = core_factory()
    ready(rig)
    assert all(fresh_now(rig) or time.sleep(0.002) for _ in range(50)) or fresh_now(rig)
    assert snap(rig).control.at_rest is True


@pytest.mark.serial  # an exact backlog count: a starved machine adds a cycle of its own (ruling 29)
def test_a_backlog_burst_counts_once_publishes_the_last_packet_and_records_every_packet(
    core_factory: CoreFactory,
    tmp_path: Path,  # noqa: ARG001
) -> None:
    rig = core_factory()
    ready(rig)
    recorder = rig.core.recorder()
    info = recorder.start(label="burst")
    published: set[int] = set()
    stop = threading.Event()

    def watch() -> None:
        while not stop.is_set():
            view = snap(rig).feedback
            if view is not None:
                published.add(view.packet_seq)
            time.sleep(0.0005)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    before = snap(rig).health
    time.sleep(0.2)
    rig.fake.faults.feedback_pause_s = 0.2  # under the 0.25 s byte deadline
    wait_until(lambda: rig.fake.faults.feedback_pause_s == 0.0, 3.0, "the pause to end")
    wait_until(lambda: snap(rig).health.backlog_events > before.backlog_events, 2.0, "the burst")
    time.sleep(0.4)
    stop.set()
    thread.join(timeout=3)
    health = snap(rig).health
    assert health.backlog_events - before.backlog_events == 1  # one burst, one backlog event
    assert health.packets_superseded - before.packets_superseded >= 15  # all but the newest
    final = recorder.stop()
    with Path(final.path).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    seqs = [int(r["packet_seq"]) for r in rows]
    assert seqs == list(
        range(seqs[0], seqs[0] + len(seqs))
    )  # the recorder was offered every packet
    assert final.dropped_rows == 0
    # The burst's superseded packets were recorded but never published.
    missed = [s for s in seqs if s not in published]
    assert len(missed) >= 15
    assert info.name.endswith("-burst.csv")
    wait_until(lambda: fresh_now(rig), 1.0, "fresh again after the burst")


@pytest.mark.parametrize("fault", ["feedback_delay_s", "feedback_timestamp_frozen"])
def test_old_or_frozen_packets_make_the_view_not_fresh_and_it_recovers(
    core_factory: CoreFactory, fault: str
) -> None:
    rig = core_factory()
    ready(rig)
    value: float | bool = 0.3 if fault == "feedback_delay_s" else True
    setattr(rig.fake.faults, fault, value)
    wait_until(lambda: not fresh_now(rig), 3.0, "the view to become not fresh")
    # it stays not fresh while the fault lasts (sampled for half a second)
    deadline = time.perf_counter() + 0.5
    while time.perf_counter() < deadline:
        view = snap(rig).feedback
        assert view is not None
        if fault == "feedback_timestamp_frozen":
            assert not is_fresh(view, view.t_rx_ns)  # controller_dt_ms is 0 (F2)
        time.sleep(0.01)
    assert snap(rig).state is RobotState.DISABLED  # not fresh is not a state change (core.md 7.2)
    setattr(rig.fake.faults, fault, 0.0 if fault == "feedback_delay_s" else False)
    wait_until(lambda: fresh_now(rig), 3.0, "the view to be fresh again")


def test_a_silent_stream_is_not_fresh_after_100_ms(core_factory: CoreFactory) -> None:
    rig = core_factory()
    ready(rig)
    view = snap(rig).feedback
    assert view is not None
    assert is_fresh(view, view.t_rx_ns + 50_000_000)
    assert not is_fresh(view, view.t_rx_ns + 150_000_000)


def test_plot_samples_follow_the_packets(core_factory: CoreFactory) -> None:
    rig = core_factory()
    ready(rig)
    samples = rig.core.plot_samples(0, limit=500)
    assert 0 < len(samples) <= 500
    seqs = [s.packet_seq for s in samples]
    assert seqs == sorted(seqs)
    newer = rig.core.plot_samples(seqs[-1] - 5)
    assert all(s.packet_seq > seqs[-1] - 5 for s in newer)
    sample = samples[-1]
    assert len(sample.q_actual_deg) == 6
    assert len(sample.motor_temperatures) == 6
    assert sample.t_rx_ns > 0


def test_diagnostics_view_holds_the_rings(core_factory: CoreFactory) -> None:
    rig = core_factory()
    ready(rig)
    view = rig.core.diagnostics_view()
    assert 0 < len(view.feedback_ring) <= 250
    seqs = [p.packet_seq for p in view.feedback_ring]
    assert seqs == sorted(seqs)
    assert all(len(p.data) == 1440 for p in view.feedback_ring)
    assert len(view.exchanges) >= 2
    assert len(view.exchanges) <= 2000
    assert view.state_history  # the changes of state so far
