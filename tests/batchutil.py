"""Waiting scenarios run in batches (`docs/tasks/M7-hardening.md` 6.3, method 1).

The pattern of `tests/faults/test_stop_carrying.py`, made general for tests whose cost is waiting
(a timer of the product that runs for seconds, a reply the fake robot holds): the test's own body,
unchanged, becomes a scenario function; the scenarios of one batch run at the same time, at most
four, each on its own fake robot and core, each in a thread of its own; the batch is run by the
first test that needs one of its scenarios, and every test then reads its own scenario's kept
outcome. A scenario's assertions run inside the scenario, at the moment they always ran; one that
fails fails its own test with its own message and traceback, not the test that ran the batch.

Every batch reports its own stalls: what `tests/stallwatch.py` noted from the batch's start to its
end is kept with each outcome and attached to the report of a test that fails (ruling 82: a
failure is never called load unless that section shows the stall).

The limits of the method (M7 6.3): never for a scenario that stops its core, kills or suspends a
process, or asserts a bound below 50 ms; the tolerances are the scenario's own, unchanged. A
scenario must not patch anything the process shares (no `monkeypatch` of a module attribute):
the scenarios of a batch run in one process at the same time.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from tests import stallwatch

MAX_AT_ONCE: Final = 4  # M7 6.3: up to four at a time
SCENARIO_LIMIT_S: Final = 240.0  # a scenario still running after this fails its own test

Attach = Callable[[str, Callable[[], str]], None]


@dataclass(frozen=True)
class Outcome:
    """How one scenario of a batch ended, and what its batch noted."""

    key: Hashable
    value: Any
    error: BaseException | None
    batch: tuple[Hashable, ...]
    started_ns: int
    ended_ns: int
    stalls: str

    def report(self) -> str:
        return (
            f"batch {list(self.batch)}: {(self.ended_ns - self.started_ns) / 1e9:.2f} s\n"
            f"process stalls during the batch:\n{self.stalls}"
        )


def chunked(keys: Sequence[Hashable], size: int = MAX_AT_ONCE) -> list[list[Hashable]]:
    """`keys` in groups of `size`, in their order."""
    return [list(keys[i : i + size]) for i in range(0, len(keys), size)]


class Batches:
    """The batches of one test file.

    `groups`: the keys run together (at most `MAX_AT_ONCE` each, every key in one group).
    `scenario(key)`: the callable that runs scenario `key` from start to end, given the arguments
    that `run` is given (the fixtures of the test that runs the batch: a factory makes a new fake
    robot and core at each call, so each scenario has its own).
    `stagger_s`: the scenarios of a batch start this far apart (for scenarios that make a thing the
    product names to the second, such as a recording).
    """

    def __init__(
        self,
        groups: Sequence[Sequence[Hashable]],
        scenario: Callable[[Hashable], Callable[..., Any]],
        *,
        stagger_s: float = 0.0,
    ) -> None:
        keys = [key for group in groups for key in group]
        if len(keys) != len(set(keys)):
            raise ValueError(f"a scenario is in two batches: {groups}")
        if not all(0 < len(group) <= MAX_AT_ONCE for group in groups):
            raise ValueError(f"a batch of more than {MAX_AT_ONCE}: {groups}")
        self._groups = [list(group) for group in groups]
        self._scenario = scenario
        self._kept: dict[Hashable, Outcome] = {}
        self._stagger_s = stagger_s

    def run(self, key: Hashable, *args: Any, attach: Attach | None = None) -> Any:
        """The outcome of scenario `key`, its batch run first when it has not been: returns what
        the scenario returned, or raises what it raised; the batch's stalls are attached."""
        if key not in self._kept:
            group = next((g for g in self._groups if key in g), None)
            if group is None:
                raise KeyError(f"scenario {key!r} is in no batch")
            self._run_batch([k for k in group if k not in self._kept], args)
        outcome = self._kept[key]
        if attach is not None:
            attach("the batch this scenario ran in", outcome.report)
        if outcome.error is not None:
            raise outcome.error
        return outcome.value

    def _run_batch(self, keys: list[Hashable], args: tuple[Any, ...]) -> None:
        results: dict[Hashable, tuple[Any, BaseException | None]] = {}

        def one(key: Hashable) -> None:
            try:
                results[key] = (self._scenario(key)(*args), None)
            except BaseException as error:  # noqa: BLE001 - kept, raised by the test that reads it
                results[key] = (None, error)

        started_ns = time.perf_counter_ns()
        threads = [
            threading.Thread(target=one, args=(key,), name=f"test-batch-{n}", daemon=True)
            for n, key in enumerate(keys)
        ]
        for n, thread in enumerate(threads):
            if n and self._stagger_s:
                due_s = time.perf_counter() + self._stagger_s
                while time.perf_counter() < due_s:
                    time.sleep(max(0.0, due_s - time.perf_counter()))
            thread.start()
        deadline_s = time.perf_counter() + SCENARIO_LIMIT_S
        for thread in threads:
            thread.join(max(0.0, deadline_s - time.perf_counter()))
        ended_ns = time.perf_counter_ns()
        stalls = stallwatch.report_since(started_ns)
        for key in keys:
            value, error = results.get(
                key,
                (
                    None,
                    AssertionError(f"scenario {key!r} still ran after {SCENARIO_LIMIT_S} s"),
                ),
            )
            self._kept[key] = Outcome(key, value, error, tuple(keys), started_ns, ended_ns, stalls)
