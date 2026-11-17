"""Property test of event replay (api.md 6.2): any mix of publishes and reconnects, one server."""

from __future__ import annotations

import time
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.conftest import ServerFactory
from tests.wsutil import WsClient, telemetry

step = st.one_of(
    st.tuples(st.just("publish"), st.integers(1, 12)),
    st.tuples(st.just("reconnect"), st.booleans()),  # True: with the last seq, False: forget it
)


def drain(client: WsClient, seconds: float) -> list[int]:
    return [e["seq"] for m in client.collect(seconds) if m["type"] == "events" for e in m["events"]]


@settings(
    max_examples=10,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(st.lists(step, min_size=1, max_size=8))
@pytest.mark.slow
def test_a_client_sees_every_event_once_in_order_or_is_told_to_reset(
    server_factory: ServerFactory, steps: list[tuple[str, Any]]
) -> None:
    rig = _rig(server_factory)
    bus = rig.runtime.registry.events
    held: list[int] = []
    instance: str | None = None
    last: int | None = None
    client, welcome = telemetry(rig, client_id="tel-prop")
    try:
        instance = welcome["instance_id"]
        held += drain(client, 0.1)
        for kind, arg in steps:
            if kind == "publish":
                for n in range(arg):
                    bus.publish(kind="notice", message=f"p{n}", data={"code": "test"})
                held += drain(client, 0.12)
            else:
                client.close()
                bus.publish(kind="notice", message="while away", data={"code": "test"})
                last = held[-1] if held else None
                client, welcome = telemetry(
                    rig,
                    client_id="tel-prop",
                    instance_id=instance,
                    last_event_seq=last if arg else None,
                )
                if welcome["events_reset"]:
                    held = []
                else:
                    assert arg is True
                    assert last is not None
                held += drain(client, 0.15)
        held += drain(client, 0.2)
    finally:
        client.close()
    assert held == sorted(held)
    assert len(held) == len(set(held)), "an event was delivered twice"
    if held:
        assert held == list(range(held[0], held[0] + len(held))), "a gap"


_RIGS: dict[int, Any] = {}


def _rig(server_factory: ServerFactory) -> Any:
    key = id(server_factory)
    if key not in _RIGS:
        _RIGS.clear()
        _RIGS[key] = server_factory(robots=1)
        time.sleep(0.3)
    return _RIGS[key]
