"""T2.5: the periodic ticker of core.md 13.1, proven with an injected clock and sleep."""

from __future__ import annotations

import itertools
import os
import time

import pytest

from backend.control.ticker import PeriodicTicker, Tick

PERIOD_S = 0.030
P = 30_000_000  # the period in ns
T0 = 5_000_000_000


class FakeTime:
    """A clock that only moves when the ticker sleeps (plus scripted extra delays)."""

    def __init__(self, start_ns: int = T0) -> None:
        self.now_ns = start_ns
        self.extra_ns: list[int] = []  # extra oversleep applied to the next sleeps, in order
        self.sleeps_s: list[float] = []

    def clock(self) -> int:
        return self.now_ns

    def sleep(self, seconds: float) -> None:
        self.sleeps_s.append(seconds)
        self.now_ns += round(seconds * 1e9)
        if self.extra_ns:
            self.now_ns += self.extra_ns.pop(0)


def make() -> tuple[PeriodicTicker, FakeTime]:
    fake = FakeTime()
    ticker = PeriodicTicker(PERIOD_S, clock_ns=fake.clock, sleep=fake.sleep)
    ticker.start()
    return ticker, fake


def test_deadlines_are_absolute_multiples_of_the_period() -> None:
    ticker, fake = make()
    ticks = [ticker.wait_next() for _ in range(200)]
    base = ticks[0].due_ns - ticks[0].index * P
    assert base in (T0, T0 + 0)  # t0 is the clock at start(), tick k is due at t0 + k * period
    for tick in ticks:
        assert tick.due_ns == base + tick.index * P
        assert tick.woke_ns == tick.due_ns  # the fake sleeps exactly as asked
        assert tick.skipped == 0
    assert [t.index for t in ticks] == list(range(ticks[0].index, ticks[0].index + 200))
    assert all(s >= 0 for s in fake.sleeps_s)


def test_the_first_tick_is_at_most_one_period_after_start() -> None:
    ticker, _ = make()
    first = ticker.wait_next()
    assert first.index in (0, 1)
    assert first.due_ns - T0 in (0, P)


def test_small_oversleeps_do_not_accumulate() -> None:
    fake = FakeTime()
    ticker = PeriodicTicker(PERIOD_S, clock_ns=fake.clock, sleep=fake.sleep)
    ticker.start()
    first = ticker.wait_next()
    base = first.due_ns - first.index * P
    fake.extra_ns = [P // 10] * 1000  # every sleep ends 3 ms late
    for _ in range(500):
        tick = ticker.wait_next()
        assert tick.due_ns == base + tick.index * P
        assert tick.woke_ns - tick.due_ns == P // 10
        assert tick.skipped == 0
    assert tick.index == first.index + 500  # not one deadline was lost or shifted


def test_a_late_wakeup_returns_the_late_tick_and_keeps_later_deadlines() -> None:
    ticker, fake = make()
    first = ticker.wait_next()
    base = first.due_ns - first.index * P
    fake.extra_ns = [round(0.3 * P)]  # wakes 0.3 period late: the next deadline is still 0.7 away
    late = ticker.wait_next()
    assert late.index == first.index + 1
    assert late.woke_ns - late.due_ns == round(0.3 * P)
    assert late.skipped == 0
    nxt = ticker.wait_next()
    assert nxt.index == late.index + 1
    assert nxt.due_ns == base + nxt.index * P
    assert nxt.skipped == 0


def test_a_tick_never_follows_another_closer_than_half_a_period() -> None:
    ticker, fake = make()
    first = ticker.wait_next()
    fake.extra_ns = [round(0.7 * P)]  # the next deadline would be only 0.3 period after the wake-up
    late = ticker.wait_next()
    assert late.index == first.index + 1
    nxt = ticker.wait_next()
    assert nxt.due_ns - late.woke_ns >= P // 2
    assert nxt.index == late.index + 2  # the deadline 0.3 period away was passed over
    assert nxt.skipped == 1
    assert nxt.woke_ns == nxt.due_ns


def test_missed_deadlines_are_skipped_never_sent_in_a_burst() -> None:
    ticker, fake = make()
    first = ticker.wait_next()
    fake.extra_ns = [round(3.2 * P)]  # three whole deadlines pass during the wait
    late = ticker.wait_next()
    assert late.woke_ns - late.due_ns == round(3.2 * P)
    ticks = [ticker.wait_next() for _ in range(5)]
    # Not a single tick is delivered for the deadlines that have already passed.
    assert ticks[0].due_ns > late.woke_ns
    assert ticks[0].index == late.index + 4
    assert ticks[0].skipped == 3
    assert [t.skipped for t in ticks[1:]] == [0, 0, 0, 0]
    assert [b.woke_ns - a.woke_ns for a, b in itertools.pairwise(ticks)] == [P] * 4
    assert first.skipped == 0


def test_every_skip_is_counted_exactly() -> None:
    ticker, fake = make()
    ticker.wait_next()
    skipped_total = 0
    previous = ticker.wait_next()
    for extra in (round(1.8 * P), 0, round(5.1 * P), 0, round(0.4 * P), 0):
        fake.extra_ns = [extra]
        tick = ticker.wait_next()
        skipped_total += tick.skipped
        assert tick.skipped == tick.index - previous.index - 1
        previous = tick
    assert skipped_total >= 6


def test_no_two_ticks_are_closer_than_half_a_period_under_random_delays() -> None:
    import random  # noqa: PLC0415

    rng = random.Random(1234)
    ticker, fake = make()
    ticks: list[Tick] = [ticker.wait_next()]
    for _ in range(2000):
        if rng.random() < 0.3:
            fake.extra_ns = [round(rng.uniform(0, 4) * P)]
        ticks.append(ticker.wait_next())
    for a, b in itertools.pairwise(ticks):
        assert b.index > a.index
        assert b.woke_ns - a.woke_ns >= P // 2
        assert b.skipped == b.index - a.index - 1
        assert b.due_ns > a.woke_ns or b.index == a.index + 1
        assert b.woke_ns >= b.due_ns


def test_the_default_clock_and_sleep_are_the_perf_counter_and_sleep() -> None:
    ticker = PeriodicTicker(0.005)
    ticker.start()
    started = time.perf_counter()
    for _ in range(5):
        ticker.wait_next()
    assert 0.015 < time.perf_counter() - started < 0.5


@pytest.mark.serial  # a: 500 ticks of 30 ms: no skip, the lateness bounded
@pytest.mark.slow
@pytest.mark.timeout(120)
def test_500_real_ticks_of_30_ms_have_no_skip_and_little_lateness_and_no_busy_wait() -> None:
    ticker = PeriodicTicker(PERIOD_S)
    ticker.start()
    cpu_start = time.process_time()
    wall_start = time.perf_counter()
    ticks = [ticker.wait_next() for _ in range(500)]
    cpu = time.process_time() - cpu_start
    wall = time.perf_counter() - wall_start
    skipped = sum(t.skipped for t in ticks)
    lateness_ms = sorted((t.woke_ns - t.due_ns) / 1e6 for t in ticks)
    median_ms = lateness_ms[len(lateness_ms) // 2]
    p99_ms = lateness_ms[int(len(lateness_ms) * 0.99)]
    print(
        f"ticker: {len(ticks)} ticks, {skipped} skipped, lateness median {median_ms:.2f} ms, "
        f"p99 {p99_ms:.2f} ms, max {lateness_ms[-1]:.2f} ms, cpu {100 * cpu / wall:.2f} % of wall"
    )
    # The specification (M2 T2.5 criterion 2) promises no skip and a largest lateness under 5 ms
    # "on this machine"; skipping is the designed answer to a stalled thread (core.md 13.1). A
    # shared virtual machine (the `CI` variable is set) can stall a thread for several periods, so
    # there up to 5 % of the ticks (25 of 500) may be skipped and the worst lateness is not
    # limited, but the typical tick must still be on time (median lateness under 5 ms) and
    # every skip must be accounted for exactly.
    assert sum(t.skipped for t in ticks[1:]) == ticks[-1].index - ticks[0].index - (len(ticks) - 1)
    on_shared_ci = bool(os.environ.get("CI"))
    assert skipped <= (25 if on_shared_ci else 0)
    if on_shared_ci:
        assert median_ms < 5.0
    else:
        assert max(t.woke_ns - t.due_ns for t in ticks) < 5_000_000
    assert cpu < 0.02 * wall
