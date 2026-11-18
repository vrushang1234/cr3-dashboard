"""T5.10 criterion 9 and session.md 7: a ready plan is void (`expired`) 60 s after it was ready.

Real time: the plan's lifetime is read from the monotonic clock, which no test control scales.
The unit test of the same rule (`PlanRecord.expired` at a constructed clock) is in
`tests/unit/core/test_plan_records.py`.
"""

from __future__ import annotations

import time

import pytest

from tests.conftest import CoreFactory
from tests.motionutil import motion_rig, servoj_texts
from tests.stepsutil import make_plan, start_plan
from tests.support import wait_until


@pytest.mark.slow
@pytest.mark.timeout(120)
def test_a_ready_plan_expires_after_60_seconds(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    plan = make_plan(rig, frame="base", axis="x", direction=1, step=5.0)
    pid = plan["plan_id"]
    ready_at = time.perf_counter()
    assert 59.0 < plan["expires_in_s"] <= 60.0
    time.sleep(30.0)
    mid = rig.core.plan(pid)
    assert mid["status"] == "ready"
    assert 28.0 < mid["expires_in_s"] < 31.5
    wait_until(lambda: rig.core.plan(pid)["status"] == "void", 40.0, "the plan to expire")
    elapsed = time.perf_counter() - ready_at
    assert 59.5 <= elapsed <= 63.0, elapsed
    expired = rig.core.plan(pid)
    assert expired["void_reason"] == "expired"
    assert expired["expires_in_s"] is None
    rig.fake.clear_received()
    result, _ = start_plan(rig, pid)
    assert (result.accepted, result.code) == (False, "plan_void")
    assert result.data["reason"] == "expired"
    assert servoj_texts(rig) == []
