"""Display standby settings in Home Assistant and the separate hardware shutoff timer."""

from datetime import datetime, timedelta

import pytest
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.volcano_integration.bluetooth_coordinator import SETTINGS_READS
from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
)

from .conftest import connect_manager, drain
from .test_standby import expire_countdown


def entity_id(hass, manager, platform, key):
    result = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"volcano_{key}_{manager.bt_address}"
    )
    assert result is not None
    return result


async def set_number(hass, manager, key, value):
    target = entity_id(hass, manager, "number", key)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": target, "value": value}, blocking=True
    )


@pytest.mark.parametrize(
    ("key", "default", "minimum", "maximum", "unit"),
    [
        ("standby_brightness", 10, 0, 100, "%"),
        ("active_brightness", None, 0, 100, "%"),
        ("standby_delay", 300, 10, 300, "s"),
    ],
)
async def test_standby_sliders_before_connect(
    hass, integration, key, default, minimum, maximum, unit
):
    slider = hass.states.get(entity_id(hass, integration, "number", key))
    if default is None:
        assert slider.state == "unknown"
    else:
        assert float(slider.state) == default
    assert slider.attributes["mode"] == "slider"
    assert slider.attributes["min"] == minimum
    assert slider.attributes["max"] == maximum
    assert slider.attributes["step"] == 1
    assert slider.attributes["unit_of_measurement"] == unit
    for invalid in (minimum - 1, maximum + 1):
        with pytest.raises(ServiceValidationError):
            await set_number(hass, integration, key, invalid)


@pytest.mark.parametrize(("minutes", "seconds"), [(0, 10), (1, 60), (5, 300), (60, 300)])
async def test_saved_delay_converts_minutes_once(hass, entry, integration, minutes, seconds):
    slider = entity_id(hass, integration, "number", "standby_delay")
    saved = {"active_brightness": 70, "standby_brightness": 0, "restore_from": 0}
    hass.config_entries.async_update_entry(
        entry, options={"auto_standby": {**saved, "standby_delay": minutes}, "other": True}
    )
    for _ in range(2):
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert float(hass.states.get(slider).state) == seconds
        assert entry.options["auto_standby"]["standby_delay_seconds"] == seconds
        assert "standby_delay" not in entry.options["auto_standby"]
        assert saved.items() <= entry.options["auto_standby"].items()
        assert entry.options["other"] is True


async def test_standby_preferences_survive_reload_without_a_connection(
    hass, entry, integration, ble, peripheral
):
    switch = entity_id(hass, integration, "switch", "auto_standby")
    status = entity_id(hass, integration, "sensor", "standby_status")
    assert hass.states.get(switch).state == "off"
    assert hass.states.get(status).state == "Disabled"
    values = {"standby_brightness": 0, "active_brightness": 100, "standby_delay": 60}
    for key, value in values.items():
        await set_number(hass, integration, key, value)

    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert hass.states.get(switch).state == "on"
    assert hass.states.get(status).state == "unavailable"
    for key, value in values.items():
        slider = hass.states.get(entity_id(hass, entry.runtime_data, "number", key))
        assert float(slider.state) == value
    ble.assert_not_awaited()
    peripheral.write_gatt_char.assert_not_awaited()


async def test_dimmed_slider_tracks_normal_brightness_and_keeps_the_preset(hass, integration):
    slider = entity_id(hass, integration, "number", "standby_brightness")
    await set_number(hass, integration, "active_brightness", 70)
    await set_number(hass, integration, "standby_brightness", 40)
    for normal in (20, 0, 80):
        await set_number(hass, integration, "active_brightness", normal)
        dimmed = hass.states.get(slider)
        assert dimmed.attributes["max"] == normal
        assert float(dimmed.state) == min(normal, 40)
        with pytest.raises(ServiceValidationError):
            await set_number(hass, integration, "standby_brightness", normal + 1)
    await set_number(hass, integration, "standby_brightness", 80)
    assert float(hass.states.get(slider).state) == 80


async def test_standby_delay_is_local_to_one_volcano(hass, integration):
    second = MockConfigEntry(
        domain=DOMAIN, title="Second Volcano", version=2, data={"bt_address": "11:22:33:44:55:66"}
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    try:
        await set_number(hass, integration, "standby_delay", 37)
        first_id = entity_id(hass, integration, "number", "standby_delay")
        second_id = entity_id(hass, second.runtime_data, "number", "standby_delay")
        assert float(hass.states.get(first_id).state) == 37
        assert float(hass.states.get(second_id).state) == 300
    finally:
        await hass.config_entries.async_unload(second.entry_id)


async def test_standby_status_explains_read_only_brightness(hass, integration, peripheral):
    peripheral.properties[UUID_LED_BRIGHTNESS] = ["read"]
    await connect_manager(integration)
    switch = entity_id(hass, integration, "switch", "auto_standby")
    status = entity_id(hass, integration, "sensor", "standby_status")
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert hass.states.get(status).state == "unknown"
    assert "brightness" in hass.states.get(status).attributes["error"]
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    assert "error" not in hass.states.get(status).attributes
    peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize("via_panel", [True, False])
async def test_manual_brightness_clears_failed_restore(hass, integration, peripheral, via_panel):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    status = entity_id(hass, integration, "sensor", "standby_status")
    switch = entity_id(hass, integration, "switch", "auto_standby")
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await expire_countdown(hass, integration.standby)
    assert integration.state.led_brightness == 10

    peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await drain()
    assert hass.states.get(status).attributes["error"]
    peripheral.refused_writes.clear()
    if via_panel:
        await integration._read_fields(SETTINGS_READS)
        assert integration.state.led_brightness == 10
        peripheral.values[UUID_LED_BRIGHTNESS] = (20).to_bytes(2, "little")
        await integration._read_fields(SETTINGS_READS)
    else:
        await set_number(hass, integration, "led_brightness_number", 20)
    await drain()
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 20
    assert hass.states.get(status).state == "Disabled"
    assert "error" not in hass.states.get(status).attributes


async def test_standby_countdown_is_independent_of_auto_shutoff(
    hass, integration, peripheral, freezer
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    switch = entity_id(hass, integration, "switch", "auto_standby")
    status = entity_id(hass, integration, "sensor", "standby_status")
    shutoff = entity_id(hass, integration, "number", "auto_shutoff_minutes")
    active = entity_id(hass, integration, "number", "active_brightness")
    assert float(hass.states.get(active).state) == 20
    assert float(hass.states.get(shutoff).state) == 30

    start = dt_util.utcnow()
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    idle = hass.states.get(status)
    assert idle.state == "Idle"
    deadline = datetime.fromisoformat(idle.attributes["standby_at"])
    assert start + timedelta(minutes=5) <= deadline <= dt_util.utcnow() + timedelta(minutes=5)
    peripheral.write_gatt_char.assert_not_awaited()

    peripheral.notification_callback(None, bytes.fromhex("2020"))
    await drain()
    assert hass.states.get(status).state == "Active"
    assert "standby_at" not in hass.states.get(status).attributes
    peripheral.notification_callback(None, bytes(2))
    await drain()

    await set_number(hass, integration, "standby_delay", 10)
    assert integration.standby.standby_at == dt_util.utcnow() + timedelta(seconds=10)
    freezer.tick(9)
    async_fire_time_changed(hass, dt_util.utcnow())
    await drain()
    assert hass.states.get(status).state == "Idle"
    peripheral.write_gatt_char.assert_not_awaited()
    freezer.tick(1)
    async_fire_time_changed(hass, dt_util.utcnow())
    await drain()
    assert hass.states.get(status).state == "Standby"
    assert "standby_at" not in hass.states.get(status).attributes
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 10
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await drain()
    assert hass.states.get(status).state == "Disabled"
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 20
    assert float(hass.states.get(shutoff).state) == 30
    assert int.from_bytes(peripheral.values[UUID_AUTO_SHUT_OFF_SETTING], "little") == 1800
    writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
    assert writes == [UUID_LED_BRIGHTNESS, UUID_LED_BRIGHTNESS]
