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

import pytest

from tests.conftest import CoreFactory
from tests.stoprandutil import run_and_check

# Fixed seeds for the gate, chosen from a run of 300 (seeds 0 to 299, no violation) for what they
# catch: 6 a Stop command written again after a reply timeout (a DisableRobot() never answered);
# 8 the hang of ruling 141(a) (merge, drop at rest) and Enable admitted during the sequence;
# 9 Clear Stop admitted while a restart is due (drag mode on, StopDrag() just answered);
# 257 jogs, go-tos, a ResetRobot() between streams, Power on and Enable under the latch.
GATE_FULL = (6, 8, 9, 257)

N = int(os.environ.get("STOP_RANDOM_N", "20"))
BASE = int(os.environ.get("STOP_RANDOM_BASE", "1000"))


@pytest.mark.serial
@pytest.mark.parametrize("seed", GATE_FULL)
def test_stop_random_gate(core_factory: CoreFactory, seed: int) -> None:
    run_and_check(core_factory, seed, "full")


@pytest.mark.soak
@pytest.mark.parametrize("profile", ["full", "hang"])
@pytest.mark.parametrize("seed", range(BASE, BASE + N))
def test_stop_random_soak(core_factory: CoreFactory, profile: str, seed: int) -> None:
    run_and_check(core_factory, seed, profile)
