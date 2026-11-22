"""The `probe` fixture of the Windows probes: its figures go to the bench run's report, and into a
failing test's report as the section "probe measurements"."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.windows.probeutil import Probe


@pytest.fixture
def probe(
    request: pytest.FixtureRequest,
    report_attachments: Callable[[str, Callable[[], str]], None],
) -> Probe:
    # `record_property` itself raises a warning (an error here) when the run writes junit xml in
    # the default family; the item's own list is what it appends to and what reports read.
    made = Probe(lambda name, value: request.node.user_properties.append((name, value)))
    report_attachments("probe measurements", made.text)
    return made
