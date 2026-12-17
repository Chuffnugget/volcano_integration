"""Exercise the Volcano conditions through HA's picker, validation and script engine."""

import asyncio

import pytest
import voluptuous as vol
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
    async_get_device_automations,
)
from homeassistant.helpers import condition
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.volcano_integration import device_condition
from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    REGISTER2_UUID,
    UUID_PUMP_NOTIFICATIONS,
    UUID_TEMP,
)

from .conftest import connect_manager
from .test_standby import expire_countdown


@pytest.fixture
def device_id(hass, entry, integration):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def test_condition_picker_and_labels(hass, device_id):
    found = await async_get_device_automations(hass, DeviceAutomationType.CONDITION, [device_id])
    offered = [item for item in found[device_id] if item["domain"] == DOMAIN]
    assert {item["type"] for item in offered} == set(device_condition.CONDITION_TYPES)
    labels = await async_get_translations(hass, "en", "device_automation", [DOMAIN])
    for item in offered:
        assert item["condition"] == "device"
        assert item["device_id"] == device_id
        assert labels[f"component.{DOMAIN}.device_automation.condition_type.{item['type']}"]


async def test_reject_unrelated_device_and_unknown_condition(hass, device_id):
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    unrelated = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "example")}
    )
    config = (await device_condition.async_get_conditions(hass, device_id))[0]
    with pytest.raises(vol.Invalid):
        await condition.async_validate_condition_config(hass, {**config, "type": "unknown"})
    for other_id in (unrelated.id, "missing"):
        assert await device_condition.async_get_conditions(hass, other_id) == []
        with pytest.raises(InvalidDeviceAutomationConfig):
            await device_condition.async_validate_condition_config(
                hass, {**config, "device_id": other_id}
            )


@pytest.fixture
async def matching(hass, device_id):
    checks = {}
    for config in await device_condition.async_get_conditions(hass, device_id):
        validated = await condition.async_validate_condition_config(hass, config)
        checks[config["type"]] = await condition.async_from_config(hass, validated)
    yield lambda: {name for name, check in checks.items() if check(hass, {})}
    for check in checks.values():
        if hasattr(check, "async_unload"):
            check.async_unload()


async def test_conditions_follow_panel_updates_and_unavailable_readings(
    matching, integration, peripheral
):
    assert matching() == {"is_disconnected", "auto_standby_disabled"}
    await connect_manager(integration)
    assert matching() == {
        "is_connected",
        "is_heating",
        "is_not_pumping_air",
        "is_active",
        "is_at_target_temperature",
        "uses_celsius",
        "vibration_on",
        "auto_standby_disabled",
    }
    peripheral.notification_callback(None, PUMP_ENABLED_MASK.to_bytes(2, "little"))
    await integration.set_temperature_unit("F")
    await integration.set_vibration(False)
    peripheral.values[UUID_TEMP] = (1690).to_bytes(2, "little")
    await integration._read_temperature()
    assert matching() == {
        "is_connected",
        "is_not_heating",
        "is_pumping_air",
        "is_active",
        "uses_fahrenheit",
        "vibration_off",
        "auto_standby_disabled",
    }
    peripheral.notification_callback(None, b"")
    assert matching() == {
        "is_connected",
        "uses_fahrenheit",
        "vibration_off",
        "auto_standby_disabled",
    }


@pytest.mark.parametrize(
    ("output", "mask", "condition", "other"),
    [
        ("heat", HEATER_ENABLED_MASK, "is_not_heating", "is_not_pumping_air"),
        ("pump", PUMP_ENABLED_MASK, "is_not_pumping_air", "is_not_heating"),
    ],
)
async def test_pending_start_invalidates_only_its_own_off_report(
    hass, matching, integration, peripheral, output, mask, condition, other
):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    notify = peripheral.notification_callback
    notify(None, bytes(2))
    sensor = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"volcano_{output}_status_{integration.bt_address}"
    )
    assert hass.states.get(sensor).state == "OFF" and condition in matching()
    sent = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        sent.set()

    peripheral.write_gatt_char.side_effect = write
    start = asyncio.create_task(hass.services.async_call(DOMAIN, f"{output}_on", {}, blocking=True))
    try:
        await asyncio.wait_for(sent.wait(), 1)
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == mask.to_bytes(2, "little")
        assert condition not in matching()
        notify(None, bytes(2))  # A delayed OFF packet can predate the command.
        assert hass.states.get(sensor).state == "unknown"
        assert condition not in matching() and other in matching()
    finally:
        notify(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])
        await asyncio.wait_for(start, 1)
    assert hass.states.get(sensor).state == "ON"


async def test_idle_and_standby_are_distinct(hass, matching, integration, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.properties[REGISTER2_UUID] = None
    await connect_manager(integration)
    assert "is_idle" in matching()
    # The integration's Celsius fallback is not a reading of the display unit.
    assert not matching().intersection({"uses_celsius", "uses_fahrenheit"})
    integration.standby.configure(enabled=True)
    assert {"auto_standby_enabled", "is_idle"} <= matching()
    assert "is_in_standby" not in matching()
    await expire_countdown(hass, integration.standby)
    assert "is_in_standby" in matching()
    assert "is_idle" not in matching()
    await integration.async_user_disconnect()
    assert matching() == {"is_disconnected", "auto_standby_enabled"}


async def test_condition_survives_reload_and_never_matches_another_device(hass, matching, entry):
    second = MockConfigEntry(domain=DOMAIN, version=2, data={"bt_address": "11:22:33:44:55:66"})
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    try:
        second.runtime_data.standby.configure(enabled=True)
        assert "auto_standby_enabled" not in matching()
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert not matching()
        assert await hass.config_entries.async_setup(entry.entry_id)
        entry.runtime_data.standby.configure(enabled=True)
        assert "auto_standby_enabled" in matching()
    finally:
        await hass.config_entries.async_unload(second.entry_id)
