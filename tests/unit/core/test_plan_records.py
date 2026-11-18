"""The plan records (motion.md 13.4, session.md 7): lifetime, the book's bound and its API form."""

from __future__ import annotations

from backend.core.plans import PLAN_LIFETIME_S, PLANS_KEPT, PlanBook, PlanRecord

NS = 1_000_000_000


def record(plan_id: str = "p1", status: str = "ready", ready_ns: int | None = 5 * NS) -> PlanRecord:
    return PlanRecord(
        plan_id=plan_id,
        robot_id="r0",
        kind="cartesian_step",
        request={"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 5},
        status=status,  # type: ignore[arg-type]
        run_mode="click",
        progress=1.0,
        client_id="c",
        epoch=3,
        created_ns=NS,
        ready_ns=ready_ns,
    )


def test_a_ready_plan_expires_60_seconds_after_it_became_ready() -> None:
    assert PLAN_LIFETIME_S == 60.0
    plan = record()
    assert plan.expired(5 * NS + 59 * NS) is False
    assert plan.expired(5 * NS + 60 * NS) is True
    assert plan.expired(5 * NS + 61 * NS) is True


def test_only_a_ready_plan_expires() -> None:
    for status in ("planning", "refused", "running", "done", "void"):
        assert record(status=status).expired(10_000 * NS) is False


def test_expires_in_s_counts_down_while_ready_and_is_none_otherwise() -> None:
    plan = record()
    assert plan.to_api(5 * NS)["expires_in_s"] == 60.0
    assert plan.to_api(35 * NS)["expires_in_s"] == 30.0
    assert plan.to_api(500 * NS)["expires_in_s"] == 0.0
    assert record(status="done").to_api(6 * NS)["expires_in_s"] is None
    api = plan.to_api(6 * NS)
    assert set(api) == {
        "plan_id", "robot_id", "kind", "request", "status", "run_mode", "progress",
        "expires_in_s", "summary", "refusal", "void_reason",
    }  # fmt: skip
    assert "planned" not in api  # the path's samples are never published
    assert "client_id" not in api


def test_the_book_keeps_the_last_eight_plans_and_remembers_the_last_refused() -> None:
    assert PLANS_KEPT == 8
    book = PlanBook()
    refused = record("refused", status="refused")
    book.put(refused)
    for n in range(10):
        book.put(record(f"p{n}"))
    ids = [r.plan_id for r in book.records()]
    assert ids == [f"p{n}" for n in range(2, 10)]
    assert book.get("refused") is None  # forgotten...
    assert book.last_refused is refused  # ...but still the last refused plan
    assert len(book.forget_all()) == 8
    assert book.records() == ()
    assert book.get("p9") is None


def test_replacing_a_plan_does_not_push_another_out() -> None:
    book = PlanBook()
    for n in range(8):
        book.put(record(f"p{n}"))
    book.put(record("p3", status="void"))
    assert [r.plan_id for r in book.records()] == [f"p{n}" for n in range(8)]
    assert book.get("p3").status == "void"  # type: ignore[union-attr]
