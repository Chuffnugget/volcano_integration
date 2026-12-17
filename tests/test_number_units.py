"""Check writable numbers and Home Assistant duration conversions."""

import pytest
from homeassistant.components.number import UNIT_CONVERTERS, NumberDeviceClass
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
)

from .conftest import connect_manager, drain


@pytest.mark.parametrize("custom_name", [None, "Bedroom display"])
async def test_display_brightness_keeps_registered_id_and_name(
    hass, entry, integration, custom_name
):
    registry = er.async_get(hass)
    unique_id = f"volcano_led_brightness_number_{integration.bt_address}"
    entity_id = registry.async_get_entity_id("number", DOMAIN, unique_id)
    old_id = "number.volcano_led_brightness_writer"
    registry.async_update_entity(entity_id, new_entity_id=old_id, name=custom_name)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_reload(entry.entry_id)
    assert registry.async_get_entity_id("number", DOMAIN, unique_id) == old_id
    registered = registry.async_get(old_id)
    assert registered.original_name == "Current display brightness"
    assert registered.name == custom_name


@pytest.mark.parametrize(
    ("uuid", "key", "value"),
    [
        (UUID_HEATER_SETPOINT, "heater_temperature_setpoint", 190),
        (UUID_LED_BRIGHTNESS, "led_brightness_number", 38),
        (UUID_AUTO_SHUT_OFF_SETTING, "auto_shutoff_minutes", 50),
    ],
)
@pytest.mark.parametrize("mode", [None, "write", "write-without-response"])
async def test_number_availability_follows_write_support(
    hass, integration, peripheral, uuid, key, value, mode
):
    peripheral.properties[uuid] = ["read", mode] if mode else ["read"]
    await connect_manager(integration)
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"volcano_{key}_{integration.bt_address}"
    )
    assert (hass.states.get(entity_id).state != "unavailable") == (mode is not None)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )
    if mode:
        peripheral.write_gatt_char.assert_awaited_once()
        assert peripheral.write_gatt_char.await_args.kwargs["response"] == (mode == "write")
    else:
        peripheral.write_gatt_char.assert_not_awaited()
        await integration.stop()
        del peripheral.properties[uuid]
        await connect_manager(integration)
        assert hass.states.get(entity_id).state != "unavailable"


async def shutoff_entity(hass, integration, unit):
    if unit != "min" and NumberDeviceClass.DURATION not in UNIT_CONVERTERS:
        pytest.skip("This HA version does not support duration number unit conversion")
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "number", DOMAIN, "volcano_auto_shutoff_minutes_AA:BB:CC:DD:EE:FF"
    )
    registry.async_update_entity_options(entity_id, "number", {"unit_of_measurement": unit})
    await drain()
    await connect_manager(integration)
    assert hass.states.get(entity_id).attributes["unit_of_measurement"] == unit
    return entity_id


@pytest.mark.parametrize(("unit", "factor"), [("min", 1), ("s", 60), ("h", 1 / 60)])
@pytest.mark.parametrize("minutes", [30, 120, 123, 246, 360])
async def test_shutoff_units_preserve_whole_minutes(
    hass, integration, peripheral, unit, factor, minutes
):
    entity_id = await shutoff_entity(hass, integration, unit)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": minutes * factor}, blocking=True
    )
    assert int.from_bytes(peripheral.values[UUID_AUTO_SHUT_OFF_SETTING], "little") == minutes * 60
    assert integration.state.auto_shut_off_setting == minutes
    await hass.async_block_till_done()
    attrs = hass.states.get(entity_id).attributes
    assert attrs["native_value"] == minutes
    assert attrs["native_min_value"] == 30
    assert attrs["native_max_value"] == 360
    assert attrs["native_step"] == 1
    assert attrs["native_unit_of_measurement"] == "min"


@pytest.mark.parametrize("minutes", [-60, 361])
async def test_shutoff_hours_still_reject_out_of_range(hass, integration, peripheral, minutes):
    entity_id = await shutoff_entity(hass, integration, "h")
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": minutes / 60}, blocking=True
        )
    peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize(("value", "minutes"), [(122.999999999, 123), (245.999999999, 246)])
async def test_shutoff_native_rounding(hass, integration, peripheral, value, minutes):
    entity_id = await shutoff_entity(hass, integration, "min")
    entity = hass.data["number"].get_entity(entity_id)
    await entity.async_set_native_value(value)
    assert int.from_bytes(peripheral.values[UUID_AUTO_SHUT_OFF_SETTING], "little") == minutes * 60
