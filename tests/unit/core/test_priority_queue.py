"""T2.7 criterion 9: the dashboard worker's priority queue (core.md 4.4), tested on the queue itself."""  # noqa: E501

from __future__ import annotations

import threading
import time

from backend.core.robot_core import Job, JobClass, JobQueue

STOP, COMMAND, QUERY, POLL = JobClass.STOP, JobClass.COMMAND, JobClass.QUERY, JobClass.POLL


def job(cls: JobClass, command: str, origin: str = "server") -> Job:
    return Job(cls, command, origin)  # type: ignore[arg-type]


def drain(queue: JobQueue) -> list[Job]:
    out = []
    while (item := queue.get(0.0)) is not None:
        out.append(item)
    return out


def test_classes_are_ordered_stop_command_query_poll() -> None:
    assert [int(c) for c in (STOP, COMMAND, QUERY, POLL)] == sorted(
        int(c) for c in (STOP, COMMAND, QUERY, POLL)
    )
    assert STOP < COMMAND < QUERY < POLL


def test_serves_stop_before_command_before_query_before_poll() -> None:
    queue = JobQueue()
    for item in (
        job(POLL, "GetErrorID()", "poll"),
        job(QUERY, "GetErrorID()"),
        job(COMMAND, "EnableRobot()", "operator"),
        job(STOP, "DisableRobot()"),
    ):
        assert queue.put(item) == "queued"
    assert [j.job_class for j in drain(queue)] == [STOP, COMMAND, QUERY, POLL]


def test_first_in_first_out_within_a_class() -> None:
    queue = JobQueue()
    for i in range(10):
        queue.put(job(QUERY, f"Q{i}()"))
    for i in range(5):
        queue.put(job(COMMAND, f"C{i}()", "operator"))
    served = [j.command for j in drain(queue)]
    assert served == [f"C{i}()" for i in range(5)] + [f"Q{i}()" for i in range(10)]


def test_a_later_stop_jumps_everything_queued() -> None:
    queue = JobQueue()
    for i in range(5):
        queue.put(job(COMMAND, f"C{i}()", "operator"))
    queue.put(job(STOP, "ResetRobot()"))
    assert queue.get(0.0) == job(STOP, "ResetRobot()")
    assert queue.get(0.0).command == "C0()"  # type: ignore[union-attr]


def test_one_pending_poll_per_command_a_second_is_dropped() -> None:
    queue = JobQueue()
    assert queue.put(job(POLL, "GetErrorID()", "poll")) == "queued"
    assert queue.put(job(POLL, "GetErrorID()", "poll")) == "dropped"
    assert queue.put(job(POLL, "RobotMode()", "poll")) == "queued"  # another command
    assert len(queue.pending()) == 2
    queue.get(0.0)  # frees the first
    assert queue.put(job(POLL, "GetErrorID()", "poll")) == "queued"


def test_query_bound_is_64_and_a_full_class_is_busy() -> None:
    queue = JobQueue()
    for i in range(64):
        assert queue.put(job(QUERY, f"Q{i}()")) == "queued"
    assert queue.put(job(QUERY, "Q64()")) == "busy"
    assert queue.put(job(COMMAND, "C()", "operator")) == "queued"  # other classes are separate
    assert queue.put(job(POLL, "P()", "poll")) == "queued"
    queue.get(0.0)  # the command, served first
    queue.get(0.0)  # a query is served...
    assert queue.put(job(QUERY, "again()")) == "queued"  # ...so there is room again


def test_command_bound_is_16() -> None:
    queue = JobQueue()
    for i in range(16):
        assert queue.put(job(COMMAND, f"C{i}()", "operator")) == "queued"
    assert queue.put(job(COMMAND, "C16()", "operator")) == "busy"
    assert len(queue.pending()) == 16


def test_stop_jobs_are_never_refused_and_duplicates_are_merged() -> None:
    queue = JobQueue()
    for i in range(16):
        queue.put(job(COMMAND, f"C{i}()", "operator"))
    for i in range(64):
        queue.put(job(QUERY, f"Q{i}()"))
    assert queue.put(job(STOP, "DisableRobot()")) == "queued"
    assert queue.put(job(STOP, "DisableRobot()")) == "merged"
    assert queue.put(job(STOP, "ResetRobot()")) == "queued"
    for i in range(100):  # distinct stop jobs are never refused
        assert queue.put(job(STOP, f"StopDrag{i}()")) == "queued"
    stops = [j for j in queue.pending() if j.job_class is STOP]
    assert len([j for j in stops if j.command == "DisableRobot()"]) == 1


def test_get_times_out_with_none_and_does_not_busy_wait() -> None:
    queue = JobQueue()
    started = time.perf_counter()
    cpu = time.process_time()
    assert queue.get(0.3) is None
    assert 0.25 < time.perf_counter() - started < 1.0
    assert time.process_time() - cpu < 0.1


def test_get_returns_as_soon_as_a_job_arrives_and_wake_releases_it() -> None:
    queue = JobQueue()
    result: list[Job | None] = []
    thread = threading.Thread(target=lambda: result.append(queue.get(5.0)))
    started = time.perf_counter()
    thread.start()
    time.sleep(0.05)
    queue.put(job(QUERY, "Q()"))
    thread.join(timeout=3)
    assert result == [job(QUERY, "Q()")]
    assert time.perf_counter() - started < 2.0
    waiter = threading.Thread(target=lambda: result.append(queue.get(5.0)))
    started = time.perf_counter()
    waiter.start()
    time.sleep(0.05)
    queue.wake()
    waiter.join(timeout=3)
    assert not waiter.is_alive()
    assert result[-1] is None
    assert time.perf_counter() - started < 2.0


def test_clear_keeps_stop_jobs_by_default() -> None:
    queue = JobQueue()
    queue.put(job(COMMAND, "C()", "operator"))
    queue.put(job(QUERY, "Q()"))
    queue.put(job(POLL, "P()", "poll"))
    queue.put(job(STOP, "DisableRobot()"))
    removed = queue.clear()
    assert {j.command for j in removed} == {"C()", "Q()", "P()"}
    assert [j.command for j in queue.pending()] == ["DisableRobot()"]
    removed = queue.clear(keep_stop=False)
    assert [j.command for j in removed] == ["DisableRobot()"]
    assert queue.pending() == ()


def test_custom_bounds() -> None:
    queue = JobQueue(query_bound=2, command_bound=1)
    assert queue.put(job(QUERY, "a")) == "queued"
    assert queue.put(job(QUERY, "b")) == "queued"
    assert queue.put(job(QUERY, "c")) == "busy"
    assert queue.put(job(COMMAND, "a", "operator")) == "queued"
    assert queue.put(job(COMMAND, "b", "operator")) == "busy"
