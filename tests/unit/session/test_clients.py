"""T2.3 criterion 6: clock offsets and the client registry (session.md 4)."""

from __future__ import annotations

import math

import pytest

from backend.session.clients import CHANNELS, ClientRegistry, ClockOffset

MS = 1_000_000


# -- ClockOffset ----------------------------------------------------------------------------------


def test_age_is_the_offset_above_the_window_minimum() -> None:
    clock = ClockOffset()
    # tab clock 0 at host 1000 ms: off = 1000
    assert clock.age_ms(0.0, 1000 * MS) == pytest.approx(0.0)
    assert clock.age_ms(100.0, 1100 * MS) == pytest.approx(0.0)
    assert clock.age_ms(200.0, 1230 * MS) == pytest.approx(30.0)  # delivered 30 ms late
    assert clock.age_ms(300.0, 1300 * MS) == pytest.approx(0.0)
    assert clock.age_ms(400.0, 1390 * MS) == pytest.approx(0.0)  # a new minimum: off = 990
    assert clock.age_ms(500.0, 1500 * MS) == pytest.approx(10.0)


def test_the_first_message_has_age_zero() -> None:
    assert ClockOffset().age_ms(123456.7, 5_000 * MS) == pytest.approx(0.0)


def test_age_is_never_negative() -> None:
    clock = ClockOffset()
    t = 0.0
    for jitter in [0, 7, -3, 11, -9, 0, 25, -25, 3]:
        t += 100.0
        assert clock.age_ms(t, round((10_000 + t + jitter) * MS)) >= 0.0


def test_the_baseline_is_a_thirty_second_window() -> None:
    clock = ClockOffset()
    assert clock.age_ms(0.0, 1000 * MS) == pytest.approx(0.0)  # off = 1000, the minimum
    ages = {}
    for k in range(1, 400):
        t = 100.0 * k
        ages[k] = clock.age_ms(t, round((1000 + t + 20) * MS))  # always 20 ms above that minimum
    assert ages[100] == pytest.approx(20.0)  # 10 s on: the first message is still in the window
    assert ages[290] == pytest.approx(20.0)  # 29 s
    assert ages[320] == pytest.approx(0.0)  # 32 s: it has left the window
    assert ages[399] == pytest.approx(0.0)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_a_non_finite_time_is_rejected(bad: float) -> None:
    clock = ClockOffset()
    with pytest.raises(ValueError, match=r"."):
        clock.age_ms(bad, 1000 * MS)


@pytest.mark.parametrize("bad", [None, "12", [1.0], object()])
def test_a_missing_or_non_numeric_time_is_rejected(bad: object) -> None:
    clock = ClockOffset()
    with pytest.raises((ValueError, TypeError)):
        clock.age_ms(bad, 1000 * MS)  # type: ignore[arg-type]


def test_a_decreasing_time_is_rejected_and_does_not_change_the_state() -> None:
    clock = ClockOffset()
    clock.age_ms(100.0, 1000 * MS)
    clock.age_ms(200.0, 1100 * MS)
    with pytest.raises(ValueError, match=r"."):
        clock.age_ms(199.9, 1200 * MS)
    assert clock.age_ms(200.0, 1100 * MS) == pytest.approx(0.0)  # equal to the previous is accepted
    assert clock.age_ms(300.0, 1250 * MS) == pytest.approx(50.0)


def test_synced_after_five_messages() -> None:
    clock = ClockOffset()
    assert clock.synced is False
    for k in range(4):
        clock.age_ms(10.0 * k, (1000 + 10 * k) * MS)
        assert clock.synced is False, k
    clock.age_ms(40.0, 1040 * MS)
    assert clock.synced is True
    clock.age_ms(50.0, 1050 * MS)
    assert clock.synced is True


def test_rejected_messages_do_not_count_towards_synced() -> None:
    clock = ClockOffset()
    for k in range(4):
        clock.age_ms(10.0 * k, (1000 + 10 * k) * MS)
    with pytest.raises(ValueError, match=r"."):
        clock.age_ms(math.nan, 1100 * MS)
    with pytest.raises(ValueError, match=r"."):
        clock.age_ms(5.0, 1100 * MS)
    assert clock.synced is False
    clock.age_ms(50.0, 1100 * MS)
    assert clock.synced is True


# -- ClientRegistry -------------------------------------------------------------------------------


def test_channels_and_labels() -> None:
    assert set(CHANNELS) == {"telemetry", "control"}
    assert ClientRegistry.label("1b4e28ba-2fa1-4d3b-a3a5-1f2c3d4e5f60") == "tab-1b4e"
    assert ClientRegistry.label("abcd") == "tab-abcd"


def test_connect_counts_per_channel() -> None:
    registry = ClientRegistry()
    assert registry.count() == 0
    assert registry.client_count() == 0
    assert not registry.attended
    assert registry.connect("aaaa-1", "telemetry", "ws1") is None
    assert registry.connect("aaaa-1", "control", "ws2") is None
    assert registry.connect("bbbb-2", "telemetry", "ws3") is None
    assert registry.count("telemetry") == 2
    assert registry.count("control") == 1
    assert registry.count() == 3
    assert registry.client_count() == 2
    assert registry.has_client("aaaa-1")
    assert not registry.has_client("cccc-3")
    assert registry.attended
    assert sorted(registry.labels()) == ["tab-aaaa", "tab-bbbb"]


def test_a_new_connection_of_the_same_client_and_channel_replaces_the_old_one() -> None:
    registry = ClientRegistry()
    registry.connect("aaaa-1", "control", "old")
    replaced = registry.connect("aaaa-1", "control", "new")
    assert replaced == "old"  # the caller closes it with 4410
    assert registry.count("control") == 1
    assert registry.client_count() == 1
    # the other channel of the same client is not affected
    registry.connect("aaaa-1", "telemetry", "t1")
    assert registry.connect("aaaa-1", "control", "newer") == "new"
    assert registry.count("telemetry") == 1


def test_disconnect_of_a_replaced_connection_does_not_remove_its_successor() -> None:
    registry = ClientRegistry()
    registry.connect("aaaa-1", "control", "old")
    registry.connect("aaaa-1", "control", "new")
    assert registry.disconnect("aaaa-1", "control", "old") is False
    assert registry.count("control") == 1
    assert registry.attended
    assert registry.disconnect("aaaa-1", "control", "new") is True
    assert registry.count("control") == 0
    assert not registry.attended
    assert registry.client_count() == 0
    assert registry.labels() == ()


def test_disconnect_of_an_unknown_connection_is_false() -> None:
    registry = ClientRegistry()
    assert registry.disconnect("zzzz", "telemetry", "x") is False
    registry.connect("aaaa-1", "telemetry", "t")
    assert registry.disconnect("aaaa-1", "control", "t") is False
    assert registry.disconnect("aaaa-1", "telemetry", "other") is False
    assert registry.count() == 1


def test_a_client_stays_while_any_channel_is_open() -> None:
    registry = ClientRegistry()
    registry.connect("aaaa-1", "telemetry", "t")
    registry.connect("aaaa-1", "control", "c")
    registry.disconnect("aaaa-1", "telemetry", "t")
    assert registry.has_client("aaaa-1")
    assert registry.attended
    assert registry.client_count() == 1
    registry.disconnect("aaaa-1", "control", "c")
    assert not registry.has_client("aaaa-1")
