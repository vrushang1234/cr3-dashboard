"""Each kind of S1 criterion can fail (T7.8 acceptance 2): a real leak, made by the harness's own
injector (`tests/soak/inject_site/sitecustomize.py`, switched on by ``SOAK_INJECT`` in the server
child; the page's by ``SOAK_INJECT_PAGE``), and the criterion that must report it.

    python -m pytest tests/soak/test_inject.py -m soak -n 0 -p no:cacheprovider -k memory

No product file is edited. Short parameters (warm-up 0.3 min, a sample every 10 s, a "bin" of 60 s,
cycles of a tenth of their length): the limits of the criteria are the task file's.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.soak.session import run_s1
from tests.soak.test_start_exit import run_s3
from tests.soakutil import SoakParams

# kind -> (SOAK_INJECT, SOAK_INJECT_PAGE, the criterion that must FAIL, uses the page)
CASES: dict[str, tuple[str, str, int, bool]] = {
    "memory": ("memory:600", "", 1, False),
    "threads": ("threads:20", "", 3, False),
    "samethreads": ("samethreads:20", "", 3, False),
    "sockets": ("sockets:20", "", 5, False),
    "logfile": ("logfile:600", "", 21, False),
    "drift": ("drift:6000", "", 11, False),
    "page_heap": ("", "heap:2000", 6, True),
    "page_console": ("", "console:5", 8, True),
}


@pytest.mark.soak
@pytest.mark.timeout(1500)
@pytest.mark.parametrize("kind", sorted(CASES))
def test_injected_failure_is_reported(kind: str, tmp_path: Path) -> None:
    inject, inject_page, number, page = CASES[kind]
    params = SoakParams(
        minutes=4.0,
        warmup_min=0.5,
        sample_s=10.0,
        hour_s=60.0,
        cycle_scale=0.1,
        out_dir=tmp_path / "out",
        inject=inject,
        inject_page=inject_page,
        disturbances=("dashboard_dropped",),
        page=page,
    )
    result = run_s1(params, tmp_path / "server")
    result.write()
    by_number = {c.number: c for c in result.criteria}
    print(f"\n{kind}: criterion {number} {by_number[number].status}: {by_number[number].measured}")
    assert by_number[number].status == "FAIL", by_number[number]


# S3 (start and exit): a server whose exit takes too long, and one that leaves a process behind.
S3_CASES = {"exit_slow": ("exit_slow:6", 2), "exit_child": ("exit_child:1", 1)}


@pytest.mark.soak
@pytest.mark.timeout(300)
@pytest.mark.parametrize("kind", sorted(S3_CASES))
def test_s3_break_is_reported(kind: str, tmp_path: Path) -> None:
    inject, number = S3_CASES[kind]
    result = run_s3(2, tmp_path / "out", tmp_path, inject=inject)
    result.write()
    by_number = {c.number: c for c in result.criteria}
    print(
        f"\n{kind}: S3 criterion {number} {by_number[number].status}: {by_number[number].measured}"
    )
    assert by_number[number].status == "FAIL", by_number[number]
