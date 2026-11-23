"""`diagnostics_rows()` and `diagnostics_view()` give the same diagnostics (BOARD.md ruling 175,
`core.md` 12): the export is handed references and makes each row as it writes it, and what that
makes, materialised, is exactly what the view gives.

Proven by breaking the product: `RobotDiagnosticsRows.materialised` leaving out the operations
(`operations=()`) in `backend/core/diagnostics.py` (catalogue B206).
"""

from __future__ import annotations

import time
from dataclasses import fields

from backend.core.diagnostics import RobotDiagnostics, RobotDiagnosticsRows
from tests.conftest import CoreFactory
from tests.motionrig import enabled_rig


def _lengths(diag: RobotDiagnostics) -> dict[str, int]:
    return {
        "exchanges": len(diag.exchanges),
        "state_history": len(diag.state_history),
        "feedback_ring": len(diag.feedback_ring),
        "status_bytes": len(diag.status_bytes),
        "operations": len(diag.operations),
        "motion_tail": len(diag.motion_tail),
        "motion_records": len(diag.motion_records),
        "plans": len(diag.plans),
    }


def test_materialised_rows_equal_the_view_on_a_core_with_data_in_every_ring(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    rig.jog_works()  # a jog: motion records, the tick ring
    # The jog's motion has ended, but the arm is still settling: a plan run before the core reads
    # it at rest is refused `not_at_rest` (2 of 8 runs).
    rig.wait_core_at_rest()
    plan_id = rig.plan_step()  # a plan
    motion_id, result = rig.run_plan(plan_id)
    assert result.accepted, result
    rig.wait_motion_end(motion_id)
    rig.record(motion_id)
    core = rig.core
    # Every ring holds something now (the plans are a session's, and the core forgets them when
    # it stops, so they are compared here).
    before = core.diagnostics_view()
    empty = [name for name, count in _lengths(before).items() if count == 0]
    assert not empty, f"rings with no data: {empty} of {_lengths(before)}"
    assert core.diagnostics_rows().plans == core.diagnostics_view().plans != ()
    # The rest is compared on a stopped core, so that the dashboard's periodic exchanges and the
    # feedback packets cannot add a row between the two reads.
    core.stop()
    rows = core.diagnostics_rows()
    assert isinstance(rows, RobotDiagnosticsRows)
    materialised = rows.materialised()
    view = core.diagnostics_view()
    assert all(count > 0 for name, count in _lengths(view).items() if name != "plans"), _lengths(
        view
    )
    assert materialised == view
    for field in fields(view):
        assert getattr(materialised, field.name) == getattr(view, field.name), field.name


def test_each_read_of_the_rows_makes_them_again(core_factory: CoreFactory) -> None:
    """The rows are made when read, not kept: two reads of one `Rows` give the same rows."""
    rig = enabled_rig(core_factory)
    rig.jog_works()
    time.sleep(0.2)
    rig.core.stop()
    rows = rig.core.diagnostics_rows()
    assert list(rows.operations) == list(rows.operations)
    assert list(rows.motion_records) == list(rows.motion_records)
    assert len(list(rows.exchanges)) == len(rig.core.diagnostics_view().exchanges)
