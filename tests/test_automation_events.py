"""Exercise actual changes from device samples through to Home Assistant events."""

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_ON,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_TEMP,
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain
from .test_standby import expire_countdown, report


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


@pytest.mark.parametrize(("action", "trigger"), [("heat_on", "heat_on"), ("pump_on", "air_on")])
async def test_start_before_first_status_report(
    hass, integration, peripheral, events, action, trigger
):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    await events()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])

    peripheral.write_gatt_char.side_effect = write
    await hass.services.async_call(DOMAIN, action, {}, blocking=True)
    await hass.services.async_call(DOMAIN, action, {}, blocking=True)
    started, session = await events()
    assert started["type"] == trigger
    assert session["type"] == "session_started"
    assert session["heating"] is (action == "heat_on")
    assert session["air"] is (action == "pump_on")
    report(peripheral, 0)
    assert [e["type"] for e in await events()] == [
        trigger.replace("_on", "_off"),
        "outputs_off",
        "session_ended",
    ]


async def test_first_passive_notification_does_not_replay_starts(integration, peripheral, events):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(integration)
    await events()
    report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
    assert await events() == []


async def test_connect_during_reload_reports_first_session(
    hass, entry, integration, peripheral, events
):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    forward = hass.config_entries.async_forward_entry_setups

    async def connect_before_entities(*args):
        await hass.services.async_call(
            DOMAIN, "connect", {"device_id": device.id, "timeout": 2}, blocking=True
        )
        return await forward(*args)

    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    with patch.object(hass.config_entries, "async_forward_entry_setups", connect_before_entities):
        assert await hass.config_entries.async_reload(entry.entry_id)
    assert await events() == [{"type": "connected", "device_id": device.id}]
    report(peripheral, HEATER_ENABLED_MASK)
    assert [e["type"] for e in await events()] == ["heat_on", "session_started"]


@pytest.mark.parametrize("heat_starts", [True, False])
async def test_pump_stops_while_heat_is_unconfirmed(integration, peripheral, events, heat_starts):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(integration)
    report(peripheral, 0)
    await events()
    report(peripheral, PUMP_ENABLED_MASK)
    sent = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_ON:
            sent.set()
            return  # Delay heat until after the pump stops.
        await peripheral.write(characteristic, data, **kwargs)
        peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])

    peripheral.write_gatt_char.side_effect = write
    start = asyncio.create_task(integration.write_gatt_command(UUID_HEAT_ON, b"\x01"))
    try:
        await asyncio.wait_for(sent.wait(), 1)
        await integration.write_gatt_command(UUID_PUMP_OFF, b"\x00")
        assert integration.state.heat_state is None
        assert [event["type"] for event in await events()] == [
            "air_on",
            "session_started",
            "air_off",
        ]
        if heat_starts:
            report(peripheral, HEATER_ENABLED_MASK)
            await asyncio.wait_for(start, 1)
            report(peripheral, 0)
    finally:
        if not start.done():
            start.cancel()
            with pytest.raises(asyncio.CancelledError):
                await start

    changes = ["heat_on", "heat_off"] if heat_starts else []
    assert [event["type"] for event in await events()] == [*changes, "outputs_off", "session_ended"]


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


@pytest.mark.parametrize("missing", [False, True])
async def test_lowering_target_between_samples(integration, peripheral, events, missing):
    peripheral.values[UUID_TEMP] = (1690).to_bytes(2, "little")
    peripheral.values[UUID_HEATER_SETPOINT] = (1850).to_bytes(2, "little")
    await connect_manager(integration)
    await events()
    if missing:
        peripheral.values[UUID_TEMP] = b""
        await integration._poll_sensors()
    # HA last saw 169, but the Volcano was already above 170 when we changed it.
    peripheral.values[UUID_TEMP] = (1710).to_bytes(2, "little")
    await integration.set_heater_temperature(170)
    await integration._read_temperature()
    await integration._read_temperature()
    assert [e["type"] for e in await events()] == ["target_temperature_changed"]

    for actual in (169, 170):
        peripheral.values[UUID_TEMP] = (actual * 10).to_bytes(2, "little")
        await integration._read_temperature()
    assert [e["type"] for e in await events()] == ["target_temperature_reached"]


async def test_unchanged_sample_after_lowering_target_arms_crossing(
    integration, peripheral, events
):
    peripheral.values[UUID_TEMP] = (1600).to_bytes(2, "little")
    await connect_manager(integration)
    await events()
    peripheral.values[UUID_HEATER_SETPOINT] = (1650).to_bytes(2, "little")
    await integration._read_setpoint()
    await integration._read_temperature()
    peripheral.values[UUID_TEMP] = (1660).to_bytes(2, "little")
    await integration._read_temperature()
    assert [e["type"] for e in await events()] == [
        "target_temperature_changed",
        "target_temperature_reached",
    ]


@pytest.mark.parametrize(("target", "first_tenths"), [(40, 400), (41, 415)])
async def test_first_reading_at_target_from_cold(
    integration, peripheral, events, target, first_tenths
):
    peripheral.values[UUID_TEMP] = bytes.fromhex("ffff")
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    await integration.set_heater_temperature(target)
    await integration.write_gatt_command(UUID_HEAT_ON, b"\x01")
    assert integration.state.current_temperature is None
    assert "target_temperature_reached" not in [event["type"] for event in await events()]

    peripheral.values[UUID_TEMP] = first_tenths.to_bytes(2, "little")
    await integration._read_temperature()
    (reached,) = await events()
    assert reached["type"] == "target_temperature_reached"
    assert reached["target"] == target
    assert reached["temperature"] == first_tenths / 10
    await integration._read_temperature()
    assert await events() == []


@pytest.mark.parametrize("invalid", [b"", (4000).to_bytes(2, "little"), bytes.fromhex("4bff")])
async def test_missing_reading_does_not_arm_target(integration, peripheral, events, invalid):
    peripheral.values[UUID_TEMP] = bytes.fromhex("ffff")
    peripheral.values[UUID_HEATER_SETPOINT] = (400).to_bytes(2, "little")
    await connect_manager(integration)
    await events()
    # A failed poll and a below-range report both leave the entity unknown.
    peripheral.values[UUID_TEMP] = invalid
    await integration._poll_sensors()
    assert integration.state.current_temperature is None
    peripheral.values[UUID_TEMP] = (400).to_bytes(2, "little")
    await integration._read_temperature()
    assert await events() == []


@pytest.mark.parametrize("read_only_status", [False, True])
@pytest.mark.parametrize("already_heating", [False, True])
async def test_crossing_before_queued_heat_on(
    hass, integration, peripheral, events, read_only_status, already_heating
):
    if read_only_status:
        peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    status = HEATER_ENABLED_MASK if already_heating else 0
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = status.to_bytes(2, "little")
    peripheral.values[UUID_TEMP] = (1690).to_bytes(2, "little")
    await connect_manager(integration)
    await events()

    # Queue Heat on behind the poll but ahead of its target verification.
    async with integration._io_lock:
        start = asyncio.create_task(hass.services.async_call(DOMAIN, "heat_on", {}, blocking=True))
        await drain()
        peripheral.values[UUID_TEMP] = (1700).to_bytes(2, "little")
        await integration._poll_sensors()
        assert integration.state.heat_state is already_heating
    await start
    await integration._read_temperature()
    expected = ["target_temperature_reached"] if already_heating else ["heat_on", "session_started"]
    assert [event["type"] for event in await events()] == expected

    # A repeated ON keeps the current cycle. Only a real start needs a new crossing.
    for actual in (169, 170, 171):
        peripheral.values[UUID_TEMP] = (actual * 10).to_bytes(2, "little")
        await integration._read_temperature()
        await drain()
    expected = [] if already_heating else ["target_temperature_reached"]
    assert [event["type"] for event in await events()] == expected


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


async def test_disconnect_does_not_start_an_idle_automation(hass, integration, events):
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    await events()
    await integration.async_user_disconnect()
    assert [e["type"] for e in await events()] == [
        "heat_off",
        "outputs_off",
        "session_ended",
        "brightness_changed",
        "disconnected",
    ]
    integration.standby.configure(standby_delay=10)
    await connect_manager(integration)
    assert [e["type"] for e in await events()] == [
        "connected",
        "idle_countdown_started",
        "brightness_changed",
    ]
    await expire_countdown(hass, integration.standby)
    assert "idle_mode_triggered" in [e["type"] for e in await events()]
    await integration.async_user_disconnect()
    await events()
    await connect_manager(integration)
    assert [e["type"] for e in await events()] == [
        "connected",
        "idle_countdown_started",
        "brightness_changed",
    ]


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


@pytest.mark.parametrize("source", ["restart", "panel", "service"])
async def test_countdown_reports_each_new_deadline_once(
    hass, integration, peripheral, events, freezer, source
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    first = standby.standby_at
    assert [e["standby_at"] for e in await events() if "standby_at" in e] == [first.isoformat()]

    freezer.tick(30)
    if source == "restart":
        await hass.services.async_call(DOMAIN, "restart_standby_countdown", {}, blocking=True)
    elif source == "panel":
        peripheral.values[UUID_HEATER_SETPOINT] = (1800).to_bytes(2, "little")
        await integration._read_setpoint()
    else:

        async def delayed_write(*args, **kwargs):
            freezer.tick(0.2)
            await peripheral.write(*args, **kwargs)

        peripheral.write_gatt_char.side_effect = delayed_write
        await integration.set_heater_temperature(180)

    assert standby.standby_at >= first + timedelta(seconds=30)
    integration.notify_listeners()
    standby.configure(standby_brightness=5)
    deadlines = [e["standby_at"] for e in await events() if e["type"] == "idle_countdown_started"]
    assert deadlines == [standby.standby_at.isoformat()]


@pytest.mark.parametrize("normal", [0, 5, 10])
async def test_timer_keeps_dimmer_display_and_reports_actual_level(
    hass, integration, peripheral, events, normal
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_LED_BRIGHTNESS] = normal.to_bytes(2, "little")
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    await events()
    async_fire_time_changed(hass, standby.standby_at + timedelta(seconds=1))
    integration.notify_listeners()
    (asleep,) = await events()
    assert asleep["type"] == "idle_mode_triggered"
    assert asleep["brightness"] == normal
    assert standby.standby_brightness == 10
    assert standby.status == "Standby"
    assert integration.state.led_brightness == normal
    peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize("failure", ["wake", "status"])
async def test_standby_error_cancels_a_live_countdown(integration, peripheral, events, failure):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    if failure == "wake":
        await standby.async_display_action("enter_standby")
        await events()
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
        with pytest.raises(HomeAssistantError, match="brightness"):
            await standby.async_display_action("wake_display")
    else:
        peripheral.notification_callback(None, b"")
    integration.notify_listeners()
    types = [event["type"] for event in await events()]
    assert types.count("idle_countdown_started") == 1
    assert types.count("idle_countdown_cancelled") == 1
    assert types.count("standby_error") == 1
    assert standby.standby_at is None


async def test_configuration_does_not_wake_or_restart_the_display(
    hass, integration, peripheral, events, freezer
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    first = standby.standby_at
    await events()
    freezer.tick(2)
    await integration.set_auto_shutoff_setting(42)
    await integration.set_temperature_unit("F")
    await integration.set_vibration(False)
    assert standby.standby_at == first
    assert "idle_countdown_started" not in [event["type"] for event in await events()]
    await expire_countdown(hass, standby)
    await events()
    standby.configure(standby_delay=37)
    await integration.set_auto_shutoff_setting(30)
    await integration.set_temperature_unit("C")
    await integration.set_vibration(True)
    assert [event["type"] for event in await events()] == [
        "auto_shutoff_changed",
        "temperature_unit_changed",
        "vibration_on",
    ]
    assert standby.status == "Standby"
    assert standby.standby_at is None
    assert integration.state.led_brightness == 10
    await integration.set_heater_temperature(182)
    await drain()
    assert standby.standby_at == dt_util.utcnow() + timedelta(seconds=37)
    assert integration.state.led_brightness == 20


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
