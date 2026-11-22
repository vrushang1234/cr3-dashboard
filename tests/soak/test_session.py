"""S1, the session (M7 section 8.2): one server, two fake robots, a page, hours of use, judged by
the 25 criteria of `tests/soakutil.judge_s1`.

    SOAK_MINUTES=480 python -m pytest tests/soak/test_session.py -m soak -n 0 -p no:cacheprovider

Parameters (all environment variables, the task file's values by default): ``SOAK_MINUTES`` (480),
``SOAK_OUT`` (``data/soak/``), ``SOAK_WARMUP_MIN`` (30), ``SOAK_SAMPLE_S`` (60), ``SOAK_HOUR_S``
(3600), ``SOAK_CYCLE_SCALE`` (1.0; scales the holds inside a cycle), ``SOAK_EVERY`` (10: a
diagnostics export and a timing self-test every that many cycles), ``SOAK_DISTURBANCES`` (comma
list; default all twelve in order), ``SOAK_EXPECTED_CODES`` (log codes that are not errors),
``SOAK_PAGE`` (0: no browser; criteria 6 to 8 are then INCOMPLETE).

``SOAK_INJECT`` and ``SOAK_INJECT_PAGE`` break the run on purpose, to prove a criterion can fail
(see the docstring of `tests/soakutil.py`).

The gate runs `test_session_gate` (marked `slow`, not `soak`): a short run of the whole harness,
so that it cannot rot. It does not judge the criteria (a short run cannot satisfy slopes); it
checks that the run completes, that every criterion is computed and that the result file is
complete (acceptance 1 and 4 of T7.8).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.soak.session import run_s1
from tests.soakutil import SoakParams


def _run(params: SoakParams, tmp: Path) -> tuple[object, Path]:
    result = run_s1(params, tmp / "server")
    return result, result.write()


@pytest.mark.soak
@pytest.mark.timeout(60 * 60 * 24)
def test_session_soak(tmp_path: Path) -> None:
    params = SoakParams.from_env()
    result, path = _run(params, tmp_path)
    print(f"\nS1 {result.verdict}: {path}")  # type: ignore[attr-defined]
    for c in result.criteria:  # type: ignore[attr-defined]
        print(f"{c.number:>3} {c.status:<10} {c.figure}: {c.measured}")
    # The verdict is in the file; a FAIL is a finding, not an exception of the harness.
    assert result.harness_error is None  # type: ignore[attr-defined]


@pytest.mark.slow
@pytest.mark.timeout(600)
def test_session_gate(tmp_path: Path) -> None:
    """A 2-minute S1 (parameters, not edits): the harness runs end to end and writes every field."""
    minutes = float(os.environ.get("SOAK_GATE_MINUTES", "2"))
    params = SoakParams(
        minutes=minutes,
        warmup_min=0.3,
        sample_s=10.0,
        hour_s=40.0,
        cycle_scale=0.1,
        out_dir=tmp_path / "out",
        disturbances=("dashboard_dropped", "alarm"),
        page=False,
    )
    _result, path = _run(params, tmp_path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    for key in (
        "format_version",
        "machine",
        "commit",
        "checkout_clean",
        "config",
        "start_utc",
        "end_utc",
        "samples",
        "criteria",
        "disturbances",
        "unexpected",
        "verdict",
    ):
        assert key in doc, key
    assert doc["format_version"] == 1
    assert [c["number"] for c in doc["criteria"]] == list(range(1, 26))
    assert path.with_suffix(".txt").is_file()
    assert doc["samples"], "no samples"
    assert doc["verdict"] in ("PASS", "FAIL", "INCOMPLETE")
