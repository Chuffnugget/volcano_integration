"""Exercise actual changes from device samples through to Home Assistant events."""

from datetime import timedelta

import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.volcano_integration.const import (
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_TEMP,
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain
from .test_standby import report


@pytest.fixture
def events(hass):
    captured = async_capture_events(hass, EVENT_TYPE)

    async def take():
        await drain()
        result = [event.data for event in captured]
        captured.clear()
        return result

    return take


async def test_initial_readings_and_reconnect_do_not_replay_events(
    hass, entry, integration, peripheral, events
):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    for _ in range(2):
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
        await connect_manager(integration)
        assert await events() == [{"type": "connected", "device_id": device.id}]
        report(peripheral, HEATER_ENABLED_MASK)
        report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
        report(peripheral, PUMP_ENABLED_MASK)
        report(peripheral, 0)
        report(peripheral, 0)
        report(peripheral, HEATER_ENABLED_MASK)
        assert [e["type"] for e in await events()] == [
            "air_on",
            "heat_off",
            "air_off",
            "outputs_off",
            "session_ended",
            "heat_on",
            "session_started",
        ]
        await integration.async_user_disconnect()
        assert [e["type"] for e in await events()] == [
            "heat_off",
            "outputs_off",
            "session_ended",
            "disconnected",
        ]


async def test_target_reached_once_per_heating_cycle_or_new_target(integration, peripheral, events):
    peripheral.values[UUID_TEMP] = (1600).to_bytes(2, "little")
    await connect_manager(integration)
    await events()
    for actual in (162, 169, 170, 171, 169, 171):
        peripheral.values[UUID_TEMP] = (actual * 10).to_bytes(2, "little")
        await integration._read_temperature()
        await drain()
    (reached,) = await events()
    assert reached["type"] == "target_temperature_reached"
    assert reached["temperature"] == reached["target"] == 170

    peripheral.values[UUID_HEATER_SETPOINT] = b""
    await integration._read_setpoint()
    for target in (165, 175):
        peripheral.values[UUID_HEATER_SETPOINT] = (target * 10).to_bytes(2, "little")
        await integration._read_setpoint()
    peripheral.values[UUID_TEMP] = (1760).to_bytes(2, "little")
    await integration._read_temperature()
    assert [(e["type"], e.get("value")) for e in await events()] == [
        ("target_temperature_changed", 165),
        ("target_temperature_changed", 175),
        ("target_temperature_reached", None),
    ]


@pytest.mark.parametrize("change", ["raised", "off", "invalid", "recovered", "heating"])
async def test_crossing_checks_physical_settings(integration, peripheral, events, change):
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    peripheral.values[UUID_TEMP] = (1690).to_bytes(2, "little")
    if change == "heating":
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    await events()
    if change == "off":
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    elif change == "heating":
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
    elif change == "raised":
        peripheral.values[UUID_HEATER_SETPOINT] = (1900).to_bytes(2, "little")
    else:
        peripheral.values[UUID_HEATER_SETPOINT] = b""
        if change == "recovered":
            await integration._read_setpoint()
            peripheral.values[UUID_HEATER_SETPOINT] = (1700).to_bytes(2, "little")
    peripheral.values[UUID_TEMP] = (1710).to_bytes(2, "little")
    async with integration._io_lock:
        await integration._poll_sensors()
    fired = [event["type"] for event in await events()]
    assert ("target_temperature_reached" in fired) == (change in ("heating", "recovered"))


async def test_disconnect_does_not_start_an_idle_automation(integration, events):
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    await events()
    await integration.async_user_disconnect()
    assert [e["type"] for e in await events()] == [
        "heat_off",
        "outputs_off",
        "session_ended",
        "disconnected",
    ]
    integration.standby.configure(standby_delay=0)
    await connect_manager(integration)
    assert "idle_mode_triggered" in [e["type"] for e in await events()]
    await integration.async_user_disconnect()
    await events()
    await connect_manager(integration)
    assert [e["type"] for e in await events()] == ["connected"]


async def test_device_settings_fire_only_on_real_changes(integration, events):
    await connect_manager(integration)
    await events()
    await integration.set_led_brightness(66)
    await integration.set_led_brightness(66)
    await integration.set_auto_shutoff_setting(42)
    await integration.set_temperature_unit("F")
    await integration.set_vibration(False)
    await integration.set_vibration(True)
    assert [e["type"] for e in await events()] == [
        "brightness_changed",
        "auto_shutoff_changed",
        "temperature_unit_changed",
        "vibration_off",
        "vibration_on",
    ]


@pytest.mark.parametrize("refused", [False, True])
async def test_standby_event_needs_confirmation(hass, integration, peripheral, events, refused):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    await events()
    standby = integration.standby
    standby.configure(enabled=True, standby_brightness=0)
    enabled, countdown = await events()
    assert enabled["type"] == "auto_standby_enabled"
    assert countdown["type"] == "idle_countdown_started"
    assert countdown["standby_at"] == standby.standby_at.isoformat()
    if refused:
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    async with integration._io_lock:
        async_fire_time_changed(hass, standby.standby_at + timedelta(seconds=1))
        assert not await events()
    if refused:
        (failure,) = await events()
        assert failure["type"] == "standby_error"
        assert failure["message"] == standby.error
        return
    changed, asleep = await events()
    assert changed["type"] == "brightness_changed"
    assert asleep["type"] == "idle_mode_triggered"
    assert asleep["brightness"] == 0
    report(peripheral, 0)
    assert not await events()
    report(peripheral, PUMP_ENABLED_MASK)
    assert [e["type"] for e in await events()] == [
        "air_on",
        "session_started",
        "brightness_changed",
        "display_woke",
    ]
    standby.configure(enabled=False)
    assert [e["type"] for e in await events()] == ["auto_standby_disabled"]
