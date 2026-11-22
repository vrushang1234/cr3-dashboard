"""S4, the deep property run (M7 section 8.5).

With ``SOAK_PROPERTY=1`` every property test runs 20 times its own number of examples (the
number its ``@settings`` gives, or the profile's default), not derandomised, with the seed
printed::

    SOAK_PROPERTY=1 python -m pytest tests/property -n 0 -p no:cacheprovider

``SOAK_PROPERTY_FACTOR`` (20) changes the factor for a short proving run, ``SOAK_PROPERTY_SEED``
fixes the seed (otherwise one is drawn and printed in the report header, and used by every test as
``--hypothesis-seed`` would). Without ``SOAK_PROPERTY`` this file does nothing at all, so the gate's
property tests stay derandomised and as they were.

A failing example is a finding: it is pinned as an ordinary test with its fix (ruling 113); the
failure's own report carries the ``@reproduce_failure`` blob (``print_blob``) and the seed.
"""

from __future__ import annotations

import os
import random

import pytest
from hypothesis import settings

_ON = os.environ.get("SOAK_PROPERTY") == "1"
_FACTOR = int(os.environ.get("SOAK_PROPERTY_FACTOR", "20"))
_SEED = int(os.environ.get("SOAK_PROPERTY_SEED", str(random.SystemRandom().randrange(2**31))))

if _ON:
    settings.register_profile("cr3-deep", derandomize=False, deadline=None, print_blob=True)
    settings.load_profile("cr3-deep")


def pytest_report_header(config: pytest.Config) -> str | None:  # noqa: ARG001
    if not _ON:
        return None
    return f"S4 deep property run: x{_FACTOR} examples, not derandomised, seed {_SEED}"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:  # noqa: ARG001
    if not _ON:
        return
    for item in items:
        func = getattr(item, "obj", None)
        own = getattr(func, "_hypothesis_internal_use_settings", None)
        if own is None:
            continue
        # `derandomize=False` overrides the tests' own `derandomize=True`; the examples are
        # multiplied from the number the test itself asks for.
        func._hypothesis_internal_use_settings = settings(
            own,
            max_examples=max(own.max_examples, 1) * _FACTOR,
            derandomize=False,
            print_blob=True,
        )
        func._hypothesis_internal_use_seed = _SEED
