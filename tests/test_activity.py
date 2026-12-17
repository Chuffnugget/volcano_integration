"""Volcano sessions, connection diagnostics and failure triggers."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_PUMP_NOTIFICATIONS,
    UUID_TEMP,
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain
from .test_standby import report


@pytest.fixture
def sensor(hass, integration):
    def state(key):
        entity_id = er.async_get(hass).async_get_entity_id(
            "sensor", DOMAIN, f"volcano_{key}_{integration.bt_address}"
        )
        assert entity_id is not None
        return hass.states.get(entity_id)

    return state


@pytest.fixture
def captured(hass):
    return async_capture_events(hass, EVENT_TYPE)


def kinds(events):
    return [event.data["type"] for event in events]


async def test_session_spans_heat_and_air(hass, integration, peripheral, sensor, captured, freezer):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    assert sensor("last_used").state == STATE_UNKNOWN
    assert float(sensor("session_duration").state) == 0
    report(peripheral, HEATER_ENABLED_MASK)
    first = sensor("last_used").state
    assert dt_util.parse_datetime(first)
    freezer.tick(timedelta(seconds=15))
    async_fire_time_changed(hass)
    await drain()
    assert float(sensor("session_duration").state) == 15
    report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
    report(peripheral, PUMP_ENABLED_MASK)
    peripheral.notification_callback(None, bytearray(1))
    assert sensor("session_duration").state == STATE_UNKNOWN
    report(peripheral, PUMP_ENABLED_MASK)
    freezer.tick(timedelta(seconds=6))
    report(peripheral, 0)
    await drain()
    assert sensor("last_used").state == first
    assert float(sensor("session_duration").state) == 0
    assert kinds(captured).count("session_started") == 1
    assert kinds(captured).count("session_ended") == 1
    assert captured[-1].data["duration"] == 21


@pytest.mark.parametrize("heat", [True, False])
async def test_drop_and_reconnect(integration, peripheral, captured, heat, monkeypatch):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK if heat else 0).to_bytes(
        2, "little"
    )
    await connect_manager(integration)
    ready = asyncio.Event()
    resume = asyncio.Event()

    async def pause(_delay):
        ready.set()
        await resume.wait()

    monkeypatch.setattr(integration, "_wait_retry", pause)
    peripheral.drop()
    await asyncio.wait_for(ready.wait(), 2)
    await drain()
    assert kinds(captured).count("connection_lost") == 1
    assert kinds(captured).count("connection_lost_while_heating") == int(heat)
    assert "session_ended" not in kinds(captured)
    resume.set()
    await integration.wait_until_connected(timeout=2)
    await drain()
    assert kinds(captured).count("reconnected") == 1
    assert "session_started" not in kinds(captured)
    await integration.async_user_disconnect()
    await drain()
    assert kinds(captured).count("connection_lost") == 1
    assert "connection_failed" not in kinds(captured)


async def test_connection_failures_do_not_repeat_notifications(
    hass, entry, integration, ble, captured, sensor, monkeypatch
):
    original = ble.side_effect
    retries = 0

    async def retry(_delay):
        nonlocal retries
        retries += 1
        if retries == 3:
            ble.side_effect = original

    monkeypatch.setattr(integration, "_wait_retry", retry)
    ble.side_effect = TimeoutError("private adapter details")
    await connect_manager(integration)
    await drain()
    assert retries == 3
    assert kinds(captured) == ["connection_failed", "connected"]
    failure = sensor("last_connection_failure")
    assert dt_util.parse_datetime(failure.state)
    assert failure.attributes["reason"] == captured[0].data["reason"] == "Connection timed out"
    connected = sensor("last_connected").state
    assert dt_util.parse_datetime(connected)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert sensor("last_connected").state == connected
    assert sensor("last_connection_failure").state == failure.state
    assert sensor("last_connection_failure").attributes["reason"] == "Connection timed out"


@pytest.mark.parametrize("command", ["stop_all", "disconnect", "heat_off"])
async def test_shutdown_failure_event(hass, integration, peripheral, captured, command):
    await connect_manager(integration)
    peripheral.refused_writes.add(UUID_HEAT_OFF)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(DOMAIN, command, {}, blocking=True)
    await drain()
    failures = [e.data for e in captured if e.data["type"] == "shutdown_failed"]
    assert len(failures) == 1
    assert failures[0]["action"] == command
    assert "heat" in failures[0]["outputs"]
    assert "session_ended" not in kinds(captured)


async def test_standby_last_thirty_seconds(hass, integration, peripheral, sensor, freezer):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True, standby_delay=37)

    async def advance(seconds):
        freezer.tick(seconds)
        async_fire_time_changed(hass)
        await drain()
        return float(sensor("standby_remaining").state)

    # A 37 second timer needs a shorter tick to land on 30.
    assert await advance(1) == 37
    assert await advance(4) == 32
    assert await advance(2) == 30
    for remaining in range(29, -1, -1):
        assert await advance(1) == remaining


async def test_standby_restart_replaces_fast_ticks(hass, integration, peripheral, sensor, freezer):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True, standby_delay=10)
    freezer.tick(1)
    async_fire_time_changed(hass)
    await drain()
    assert float(sensor("standby_remaining").state) == 9
    integration.standby.configure(standby_delay=120)
    freezer.tick(1)
    async_fire_time_changed(hass)
    await drain()
    assert float(sensor("standby_remaining").state) == 120
    freezer.tick(4)
    async_fire_time_changed(hass)
    await drain()
    assert float(sensor("standby_remaining").state) == 115


async def test_unload_stops_standby_ticks(hass, entry, integration, peripheral, freezer):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True, standby_delay=10)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with patch(
        "custom_components.volcano_integration.sensor.StandbyRemaining.async_write_ha_state"
    ) as write:
        freezer.tick(1)
        async_fire_time_changed(hass)
        await drain()
        write.assert_not_called()


@pytest.mark.parametrize("cancel", ["heat", "disable", "expire"])
async def test_standby_remaining_and_cancellation(
    hass, integration, peripheral, captured, sensor, freezer, cancel
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    assert float(sensor("standby_remaining").state) == 300
    freezer.tick(timedelta(seconds=25))
    async_fire_time_changed(hass)
    await drain()
    assert float(sensor("standby_remaining").state) == 275
    if cancel == "heat":
        report(peripheral, HEATER_ENABLED_MASK)
    elif cancel == "disable":
        standby.configure(enabled=False)
    else:
        freezer.tick(timedelta(seconds=275))
        async_fire_time_changed(hass)
    await drain()
    assert kinds(captured).count("idle_countdown_cancelled") == int(cancel != "expire")
    if cancel == "expire":
        assert float(sensor("standby_remaining").state) == 0
    else:
        assert sensor("standby_remaining").state == STATE_UNKNOWN


async def test_temperature_difference_is_signed(integration, peripheral, sensor):
    await connect_manager(integration)
    for actual in (165, 175):
        peripheral.values[UUID_TEMP] = (actual * 10).to_bytes(2, "little")
        await integration._read_temperature()
        delta = sensor("temperature_difference")
        assert delta.attributes["unit_of_measurement"] == "°C"
        assert float(delta.state) == 170 - actual
    await integration.async_user_disconnect()
    assert sensor("temperature_difference").state == STATE_UNAVAILABLE


async def test_active_adapter_can_differ_from_latest_signal(
    hass, entry, integration, peripheral, sensor
):
    peripheral._connected_scanner = SimpleNamespace(name="Kitchen proxy")
    info = SimpleNamespace(source="Office adapter", rssi=-64)
    with patch(
        "custom_components.volcano_integration.sensor.bluetooth.async_last_service_info",
        return_value=info,
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        manager = await connect_manager(entry.runtime_data)
        assert sensor("bluetooth_adapter").state == "Kitchen proxy"
        strength = sensor("bluetooth_signal_strength")
        assert float(strength.state) == -64
        assert strength.attributes["source"] == "Office adapter"
        await manager.async_user_disconnect()
        assert sensor("bluetooth_adapter").state == STATE_UNAVAILABLE
        del peripheral._connected_scanner
        await connect_manager(manager)
        assert sensor("bluetooth_adapter").state == STATE_UNKNOWN
