"""What every Windows probe shares: recording a measurement, and the skip reasons.

A probe records each figure with `Probe.record` BEFORE it asserts, so the figure reaches the bench
run's report whether the test passes or fails (it goes to the item's `user_properties`, which is
what `record_property` appends to). The report prints `name = value`, the unit taken from the
name's suffix: `_ms`, `_s`, `_bytes` (`docs/tasks/M7-hardening.md` 11.2 row 5). The figures of a
failing test are also attached to its report as "probe measurements".
"""

from __future__ import annotations

import statistics
import sys
from collections.abc import Callable, Sequence

import pytest

WINDOWS = sys.platform == "win32"


def needs_windows(what: str) -> pytest.MarkDecorator:
    """Skip off Windows, saying which behaviour exists only there."""
    return pytest.mark.skipif(not WINDOWS, reason=f"Windows only: {what}")


class Probe:
    """Collects the measurements of one test."""

    def __init__(self, record_property: Callable[[str, object], None]) -> None:
        self._record_property = record_property
        self.values: dict[str, str] = {}

    def record(self, name: str, value: float | int | str) -> None:
        """Record `name = value`; the unit is the suffix of `name` (`_ms`, `_s`, `_bytes`...)."""
        text = f"{value:.6g}" if isinstance(value, float) else str(value)
        self.values[name] = text
        self._record_property(name, text)

    def record_intervals_ms(self, name: str, intervals_ms: Sequence[float], late_ms: float) -> None:
        """Median, 99.9th percentile, largest, and the share more than `late_ms` over the median
        period (the figures of WP4) of a list of intervals."""
        ordered = sorted(intervals_ms)
        period = statistics.median(ordered)
        self.record(f"{name}_count", len(ordered))
        self.record(f"{name}_median_ms", period)
        self.record(f"{name}_p999_ms", ordered[min(len(ordered) - 1, int(0.999 * len(ordered)))])
        self.record(f"{name}_max_ms", ordered[-1])
        self.record(
            f"{name}_late_share", sum(1 for v in ordered if v - period > late_ms) / len(ordered)
        )

    def text(self) -> str:
        return "\n".join(f"{name} = {value}" for name, value in self.values.items())
