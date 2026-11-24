"""T6.29 tests, BOARD.md ruling 141(f): the final review's randomised runs of the Stop path, made a
test of the suite and extended (`tests/stoprandutil.py` has the generator, the recording
wrappers and the checks, and says what each check holds the product to).

Two profiles: ``full`` (every event of the review's script, and Enable, Power on, the arm
disabled or powered off from outside, jogs and go-tos, recoveries, the hang's sequence and the
give-up as scenarios placed at random); ``hang`` (ruling 141(a)'s set: the disable rung, its
claim, write, reply, timeout and close, the drop at rest, the reconnect, the restart, the view
showing disabled, 1.5 s passing, Clear Stop, a new latch).

The gate runs a fixed handful of seeds of the ``full`` profile (serial,
``test_stop_random_gate``; the ``hang`` profile's gate seeds are in
`tests/faults/test_stop_hang.py`). The long run is opt-in (``soak``); a summary per seed is
written where ``STOP_RANDOM_OUT`` names:

    STOP_RANDOM_N=300 STOP_RANDOM_OUT=out python -m pytest tests/soak/test_stop_random.py \\
        -m soak -n 0 -p no:cacheprovider -k full
    STOP_RANDOM_N=40 python -m pytest tests/soak/test_stop_random.py -m soak -n 0 -k hang

``STOP_RANDOM_BASE`` moves the first seed (default 1000, so that the soak's seeds are not the
gate's). A failing seed prints its whole timeline; run it again alone with
``STOP_RANDOM_BASE=<seed> STOP_RANDOM_N=1``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.conftest import CoreFactory
from tests.soakutil import Criterion, Result
from tests.stoprandutil import run_and_check

# Fixed seeds for the gate, chosen from a run of 300 (seeds 0 to 299, no violation) for what they
# catch: 6 a Stop command written again after a reply timeout (a DisableRobot() never answered);
# 8 the hang of ruling 141(a) (merge, drop at rest) and Enable admitted during the sequence;
# 9 Clear Stop admitted while a restart is due (drag mode on, StopDrag() just answered);
# 257 jogs, go-tos, a ResetRobot() between streams, Power on and Enable under the latch.
GATE_FULL = (6, 8, 9, 257)

N = int(os.environ.get("STOP_RANDOM_N", "20"))
BASE = int(os.environ.get("STOP_RANDOM_BASE", "1000"))


@pytest.mark.serial  # a: Clear Stop within 5 s of the heal; a reset a tick after the last ServoJ
@pytest.mark.parametrize("seed", GATE_FULL)
def test_stop_random_gate(core_factory: CoreFactory, seed: int) -> None:
    run_and_check(core_factory, seed, "full")


# S2's result (M7 8.6): one `soak-S2-<time>.json` and `.txt` per run, written when the module's
# soak tests are done (``SOAK_OUT``, default ``data/soak/``).
SEEDS: list[dict[str, object]] = []


@pytest.fixture(scope="module", autouse=True)
def _s2_result() -> Iterator[None]:
    began = datetime.now(UTC)
    yield
    if not SEEDS:
        return
    result = Result("S2", {"n": N, "base": BASE, "profiles": ["full", "hang"]}, _out_dir())
    result.start_utc = began
    failed = [r for r in SEEDS if not r["ok"]]
    heals = [float(r["heal_s"]) for r in SEEDS if r.get("heal_s") is not None]  # type: ignore[arg-type]
    result.extra["seeds"] = SEEDS
    result.criteria = [
        Criterion(
            1,
            "seeds with a violation of an invariant",
            "0",
            f"{len(failed)} of {len(SEEDS)}"
            + ("" if not failed else f"; first {failed[0]['profile']} {failed[0]['seed']}"),
            "PASS" if not failed else "FAIL",
        ),
        Criterion(
            2,
            "Clear Stop accepted within 3.0 s of the heal (ruling 144 measured 2.8 s)",
            "<= 3.0 s",
            f"longest {max(heals, default=0.0):.2f} s over {len(heals)} runs",
            "PASS" if not heals or max(heals) <= 3.0 else "FAIL",
        ),
    ]
    result.write()


def _out_dir() -> Path:
    return Path(os.environ.get("SOAK_OUT", "data/soak"))


@pytest.mark.soak
@pytest.mark.timeout(600)
@pytest.mark.parametrize("profile", ["full", "hang"])
@pytest.mark.parametrize("seed", range(BASE, BASE + N))
def test_stop_random_soak(core_factory: CoreFactory, profile: str, seed: int) -> None:
    try:
        verdict = run_and_check(core_factory, seed, profile)
    except AssertionError:
        SEEDS.append({"profile": profile, "seed": seed, "ok": False})
        raise
    SEEDS.append({"profile": profile, "seed": seed, "ok": True, "heal_s": verdict.heal_s})
