"""T4.4 criteria 5 to 7: confirmation tokens (session.md section 7)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace

import pytest

from backend.core.config import PayloadConfig
from backend.session.tokens import (
    CONFIRMATION_ACTIONS,
    VOID_REASONS,
    Binding,
    TokenStore,
    confirmation_message,
    params_digest,
)

NS = 1_000_000_000
JOINTS = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
PARAMS = {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]}


def binding(**changes: object) -> Binding:
    fields: dict[str, object] = {
        "robot_id": "r0",
        "client_id": "tab-1",
        "action": "enable",
        "params_digest": params_digest(PARAMS),
        "session_epoch": 3,
        "joints_deg": JOINTS,
    }
    fields.update(changes)
    return Binding(**fields)  # type: ignore[arg-type]


def redeem(
    store: TokenStore, token: str, present: Binding | None = None, at_s: float = 1.0
) -> str | None:
    return store.redeem(token, present or binding(), arm_tolerance_deg=0.5, now_ns=round(at_s * NS))


def issue(store: TokenStore, bound: Binding | None = None, at_s: float = 0.0, **kw: object) -> str:
    return store.issue(bound or binding(), lifetime_s=30.0, now_ns=round(at_s * NS), **kw)  # type: ignore[arg-type]


# -- the digest and the token string -------------------------------------------------------------


def test_params_digest_is_sha256_of_canonical_json() -> None:
    params = {"b": [1, 2], "a": "é"}
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    assert params_digest(params) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert params_digest({"a": 1, "b": 2}) == params_digest({"b": 2, "a": 1})
    assert params_digest({}) == hashlib.sha256(b"{}").hexdigest()


def test_tokens_are_urlsafe_24_byte_secrets_and_all_different() -> None:
    store = TokenStore()
    tokens = {issue(store) for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert re.fullmatch(r"[A-Za-z0-9_-]{32}", token), token  # token_urlsafe(24)


def test_a_given_token_string_is_used_as_it_is() -> None:
    store = TokenStore()
    assert issue(store, token="plan-17") == "plan-17"
    assert redeem(store, "plan-17") is None


# -- redemption ----------------------------------------------------------------------------------


def test_a_valid_token_redeems_once() -> None:
    store = TokenStore()
    token = issue(store)
    assert redeem(store, token) is None
    assert redeem(store, token) == "used"
    assert redeem(store, token) == "used"


def test_void_reasons_are_the_documented_ones() -> None:
    assert set(VOID_REASONS) == {
        "unknown",
        "expired",
        "used",
        "other_client",
        "other_action",
        "session_reset",
        "arm_moved",
        "point_changed",
        "frames_changed",
    }
    assert set(CONFIRMATION_ACTIONS) == {"enable", "drag_start", "gripper_home"}


def test_unknown() -> None:
    assert redeem(TokenStore(), "never-issued") == "unknown"


def test_expired_at_the_lifetime_and_not_before() -> None:
    store = TokenStore()
    token = issue(store, at_s=0.0)
    assert redeem(store, token, at_s=29.9) is None
    store2 = TokenStore()
    token2 = issue(store2, at_s=0.0)
    assert redeem(store2, token2, at_s=30.1) == "expired"


def test_an_expired_token_is_not_consumed_into_used() -> None:
    store = TokenStore()
    token = issue(store)
    assert redeem(store, token, at_s=31.0) == "expired"
    assert redeem(store, token, at_s=0.5) in ("expired", None)  # never "used": it was not redeemed


def test_other_client() -> None:
    store = TokenStore()
    token = issue(store)
    assert redeem(store, token, binding(client_id="tab-2")) == "other_client"


def test_other_action_and_other_parameters() -> None:
    store = TokenStore()
    assert redeem(store, issue(store), binding(action="drag_start")) == "other_action"
    other = params_digest({"mass_kg": 2.0, "center_mm": [0.0, 0.0, 60.0]})
    assert redeem(store, issue(store), binding(params_digest=other)) == "other_action"


def test_a_token_used_on_another_robot_is_void_with_other_action() -> None:
    """Orchestrator's ruling (M4 packages)."""
    store = TokenStore()
    assert redeem(store, issue(store), binding(robot_id="r1")) == "other_action"


def test_session_reset() -> None:
    store = TokenStore()
    assert redeem(store, issue(store), binding(session_epoch=4)) == "session_reset"


@pytest.mark.parametrize(
    ("delta_deg", "reason"), [(0.4, None), (0.5, None), (0.6, "arm_moved"), (-2.0, "arm_moved")]
)
def test_arm_moved_beyond_the_tolerance(delta_deg: float, reason: str | None) -> None:
    store = TokenStore()
    token = issue(store)
    moved = (JOINTS[0], JOINTS[1], JOINTS[2], JOINTS[3], JOINTS[4], JOINTS[5] + delta_deg)
    assert redeem(store, token, binding(joints_deg=moved)) == reason


def test_the_tolerance_is_a_parameter_of_redeem() -> None:
    store = TokenStore()
    token = issue(store)
    moved = (*JOINTS[:5], JOINTS[5] + 0.3)
    assert (
        store.redeem(token, binding(joints_deg=moved), arm_tolerance_deg=0.1, now_ns=NS)
        == "arm_moved"
    )


def test_point_and_frames_changes() -> None:
    store = TokenStore()
    base = binding(point_revision=5, frames=(1.0, 2.0))
    assert redeem(store, issue(store, base), binding(point_revision=6, frames=(1.0, 2.0))) == (
        "point_changed"
    )
    assert redeem(store, issue(store, base), binding(point_revision=None, frames=(1.0, 2.0))) == (
        "point_changed"
    )
    assert redeem(store, issue(store, base), binding(point_revision=5, frames=(1.0, 3.0))) == (
        "frames_changed"
    )
    assert redeem(store, issue(store, base), binding(point_revision=5, frames=(1.0, 2.0))) is None


def test_a_failed_redemption_does_not_consume_the_token() -> None:
    store = TokenStore()
    token = issue(store)
    assert redeem(store, token, binding(client_id="tab-2")) == "other_client"
    assert redeem(store, token, binding(session_epoch=9)) == "session_reset"
    assert redeem(store, token) is None


# -- the order of the reasons --------------------------------------------------------------------


def test_reasons_are_checked_in_the_documented_order() -> None:
    base = binding(point_revision=1, frames=(1.0, 2.0))
    present = replace(
        base,
        client_id="tab-2",
        action="drag_start",
        session_epoch=9,
        joints_deg=(99.0,) * 6,
        point_revision=7,
        frames=(1.0,),
    )
    store = TokenStore()
    assert redeem(store, "nope", present) == "unknown"
    assert redeem(store, issue(store, base), present, at_s=99.0) == "expired"
    token = issue(store, base)
    assert redeem(store, token, base) is None
    assert redeem(store, token, present) == "used"
    # fix the present binding one field at a time, in the order of the table
    steps = [
        ("other_client", {"client_id": "tab-1"}),
        ("other_action", {"action": "enable"}),
        ("session_reset", {"session_epoch": 3}),
        ("arm_moved", {"joints_deg": JOINTS}),
        ("point_changed", {"point_revision": 1}),
        ("frames_changed", {"frames": (1.0, 2.0)}),
    ]
    for reason, fix in steps:
        assert redeem(store, issue(store, base), present) == reason
        present = replace(present, **fix)  # type: ignore[arg-type]
    assert redeem(store, issue(store, base), present) is None


# -- the live-token limit ------------------------------------------------------------------------


def test_the_65th_live_token_of_a_client_pushes_out_the_oldest() -> None:
    store = TokenStore()
    tokens = [issue(store, at_s=i * 0.001) for i in range(65)]
    assert redeem(store, tokens[0], at_s=1.0) == "unknown"
    for token in tokens[1:]:
        assert redeem(store, token, at_s=1.0) is None


def test_the_limit_is_per_client_and_configurable() -> None:
    store = TokenStore(max_live_per_client=2)
    a = [issue(store, binding(client_id="a"), at_s=i * 0.001) for i in range(2)]
    b = [issue(store, binding(client_id="b"), at_s=i * 0.001) for i in range(2)]
    issue(store, binding(client_id="a"), at_s=0.01)
    assert redeem(store, a[0], binding(client_id="a")) == "unknown"
    assert redeem(store, a[1], binding(client_id="a")) is None
    assert redeem(store, b[0], binding(client_id="b")) is None


def test_a_used_token_does_not_count_as_live() -> None:
    store = TokenStore(max_live_per_client=2)
    first = issue(store, at_s=0.0)
    second = issue(store, at_s=0.001)
    assert redeem(store, first) is None
    issue(store, at_s=0.002)
    assert redeem(store, second) is None


# -- messages -----------------------------------------------------------------------------------


def test_the_three_confirmation_messages() -> None:
    payload = PayloadConfig(mass_kg=1.3, center_mm=(0.0, 0.0, 60.0))
    assert confirmation_message("enable", payload=payload) == (
        "Enable the arm? It will hold its position under power. Payload 1.3 kg at (0, 0, 60) mm "
        "will be set. Keep clear of the arm and keep the E-stop within reach."
    )
    assert confirmation_message("drag_start", payload=payload) == (
        "Turn on drag mode? The arm will move freely under your hand. Keep a hand on the arm "
        "before you confirm."
    )
    assert confirmation_message("gripper_home", payload=payload) == (
        "Home the gripper? The jaws will open fully. Anything it is holding will be released."
    )


def test_the_enable_message_follows_the_payload() -> None:
    payload = PayloadConfig(mass_kg=0.75, center_mm=(1.5, -2.0, 80.0))
    text = confirmation_message("enable", payload=payload)
    assert "Payload 0.75 kg at (1.5, -2, 80) mm" in text


def test_an_unknown_action_has_no_message() -> None:
    with pytest.raises((ValueError, KeyError)):
        confirmation_message("jog", payload=PayloadConfig())
