"""Exercise the device trigger picker and HA's event routing."""

import logging

import pytest
import voluptuous as vol
from homeassistant.components.automation.config import async_validate_config
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
    async_get_device_automations,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import trigger
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.volcano_integration import device_trigger
from custom_components.volcano_integration.const import DOMAIN
from custom_components.volcano_integration.events import EVENT_TYPE, TRIGGER_TYPES


@pytest.fixture
def device_id(hass, entry, integration):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def test_picker_lists_translated_triggers_before_connecting(hass, device_id):
    found = await async_get_device_automations(hass, DeviceAutomationType.TRIGGER, [device_id])
    triggers = [item for item in found[device_id] if item["domain"] == DOMAIN]
    assert {item["type"] for item in triggers} == set(TRIGGER_TYPES)
    assert len(triggers) == len(TRIGGER_TYPES)
    labels = await async_get_translations(hass, "en", "device_automation", [DOMAIN])
    for item in triggers:
        assert item["device_id"] == device_id
        assert labels[f"component.{DOMAIN}.device_automation.trigger_type.{item['type']}"]


async def test_reject_unknown_type_or_unrelated_device(hass, device_id):
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    unrelated = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "example")}
    )
    config = (await device_trigger.async_get_triggers(hass, device_id))[0]
    with pytest.raises(vol.Invalid):
        await trigger.async_validate_trigger_config(hass, [{**config, "type": "unknown"}])
    for other_id in (unrelated.id, "missing"):
        assert await device_trigger.async_get_triggers(hass, other_id) == []
        with pytest.raises(InvalidDeviceAutomationConfig):
            await device_trigger.async_validate_trigger_config(
                hass, {**config, "device_id": other_id}
            )


@pytest.mark.parametrize("bad_type", [["heat_on", "air_on"], {"heat_on": True}])
async def test_malformed_trigger_does_not_block_other_automations(hass, device_id, bad_type):
    bad = {"trigger": "device", "domain": DOMAIN, "device_id": device_id, "type": bad_type}
    good = {"trigger": "event", "event_type": "example"}
    config = {
        "automation": [
            {"alias": "Invalid", "triggers": [bad], "actions": [{"delay": 1}]},
            {"alias": "Unrelated", "triggers": [good], "actions": [{"delay": 1}]},
        ]
    }
    validated = await async_validate_config(hass, config)
    valid = [item["alias"] for item in validated["automation"] if not item.validation_error]
    assert valid == ["Unrelated"]


async def test_trigger_filters_events_and_detaches(hass, device_id):
    config = {
        "platform": "device",
        "domain": DOMAIN,
        "device_id": device_id,
        "type": "idle_mode_triggered",
        "id": "screen_dimmed",
    }
    runs = []

    async def record(variables, context):
        runs.append(variables["trigger"])

    configs = await trigger.async_validate_trigger_config(hass, [config])
    remove = await trigger.async_initialize_triggers(
        hass, configs, record, "automation", "Screen dimmed", logging.log
    )
    assert remove is not None
    event = {"device_id": device_id, "type": config["type"], "brightness": 10}
    try:
        hass.bus.async_fire(EVENT_TYPE, {**event, "device_id": "another_volcano"})
        hass.bus.async_fire(EVENT_TYPE, {**event, "type": "display_woke"})
        hass.bus.async_fire(EVENT_TYPE, event)
        await hass.async_block_till_done()
        (run,) = runs
        assert run["platform"] == "device"
        assert run["id"] == config["id"]
        assert run["event"].data == event
    finally:
        remove()

    hass.bus.async_fire(EVENT_TYPE, event)
    await hass.async_block_till_done()
    assert len(runs) == 1
