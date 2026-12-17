"""Exercise Volcano actions through HA's device picker and script engine."""

import asyncio
from pathlib import Path

import pytest
import voluptuous as vol
import yaml
from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    InvalidDeviceAutomationConfig,
    _async_get_device_automation_capabilities,
    async_get_device_automations,
)
from homeassistant.core import Context, CoreState
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import script
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.volcano_integration import SERVICE_SCHEMAS, device_action
from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_HEATER_SETPOINT,
    UUID_PUMP_NOTIFICATIONS,
)

from .conftest import connect_manager


@pytest.fixture
def device_id(hass, entry, integration):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


def action(device_id, name, **fields):
    return {"domain": DOMAIN, "device_id": device_id, "type": name, **fields}


@pytest.fixture
def services():
    path = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "services.yaml"
    return yaml.safe_load(path.read_text(encoding="utf8"))


async def test_picker_matches_device_services_and_defaults(hass, device_id, services):
    found = await async_get_device_automations(hass, DeviceAutomationType.ACTION, [device_id])
    offered = {item["type"]: item for item in found[device_id] if item["domain"] == DOMAIN}
    assert set(offered) == {k for k, s in services.items() if "device_id" in s["fields"]}
    labels = await async_get_translations(hass, "en", "device_automation", [DOMAIN])
    for name, item in offered.items():
        assert item["device_id"] == device_id
        assert labels[f"component.{DOMAIN}.device_automation.action_type.{name}"]

    for name, config in offered.items():
        fields = services[name]["fields"]
        capabilities = await _async_get_device_automation_capabilities(
            hass, DeviceAutomationType.ACTION, config
        )
        extra = {field["name"] for field in capabilities["extra_fields"]}
        expected = set(fields) - {"device_id"}
        if name == "stop_all":
            expected = {"stop_entities"}
            warning = labels[
                f"component.{DOMAIN}.device_automation.extra_fields_descriptions.stop_entities"
            ]
            assert "check the volcano" in warning.lower()
        assert extra == expected, name
        for key in extra:
            assert labels[f"component.{DOMAIN}.device_automation.extra_fields.{key}"]
        values = {"temperature": 175} if name == "set_temperature" else {}
        validated = await script.async_validate_action_config(hass, {**config, **values})
        for key, field in fields.items():
            if "default" in field:
                assert validated["data"][key] == field["default"], name


async def test_picker_and_direct_calls_reject_other_devices(hass, integration):
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    unrelated = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "example")}
    )
    for other_id in (unrelated.id, "missing"):
        assert await device_action.async_get_actions(hass, other_id) == []
        with pytest.raises(InvalidDeviceAutomationConfig):
            await device_action.async_call_action_from_config(
                hass, action(other_id, "connect"), {}, Context()
            )
    step = await script.async_validate_action_config(hass, action(unrelated.id, "connect"))
    with pytest.raises(ServiceValidationError):
        await script.Script(hass, [step], "Connect", "script").async_run(context=Context())
    assert not integration.connection_requested


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("unknown", {}),
        ("stop_automation_runs", {}),
        ("pump_on", {"seconds": 5}),
        ("set_temperature", {}),
        ("set_temperature", {"temperature": 231}),
        ("run_pump", {"seconds": 2.5}),
        ("run_pump", {"seconds": True}),
        ("connect", {"timeout": False}),
        ("wait_for_temperature", {"timeout": 901}),
        ("set_led_brightness", {"brightness": False}),
        ("set_auto_shutoff_setting", {"minutes": 29}),
        ("stop_all", {"stop_entities": ["light.kitchen"]}),
    ],
)
async def test_invalid_action(hass, device_id, name, fields):
    with pytest.raises(vol.Invalid):
        await script.async_validate_action_config(hass, action(device_id, name, **fields))


async def test_script_loaded_before_entry_keeps_target_and_cancellation(hass, entry, device_id):
    assert await hass.config_entries.async_unload(entry.entry_id)
    try:
        config = action(device_id, "run_pump", seconds=30, alias="Fill bag", enabled=False)
        step = await script.async_validate_action_config(hass, config)
        assert step["action"] == "volcano_integration.run_pump"
        assert step["enabled"] is False
        assert step["alias"] == "Fill bag"
        assert script.Script(hass, [step], "Fill", "script").referenced_devices == {device_id}
    finally:
        assert await hass.config_entries.async_setup(entry.entry_id)


async def test_script_waits_for_connection_on_second_volcano(hass, integration, peripheral):
    second = MockConfigEntry(domain=DOMAIN, version=2, data={"bt_address": "11:22:33:44:55:66"})
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    try:
        (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), second.entry_id)
        sequence = [
            action(device.id, "connect", timeout=2),
            action(device.id, "set_temperature", temperature=185, wait_until_reached=False),
        ]
        validated = await script.async_validate_actions_config(hass, sequence)
        await script.Script(hass, validated, "Preheat", "script").async_run(context=Context())
        assert not integration.connected
        assert second.runtime_data.connected
        assert int.from_bytes(peripheral.values[UUID_HEATER_SETPOINT], "little") == 1850
    finally:
        await hass.config_entries.async_unload(second.entry_id)


@pytest.mark.parametrize("stop", ["turn_off", "stop_all"])
async def test_stopping_script_interrupts_timed_air(hass, device_id, integration, peripheral, stop):
    hass.set_state(CoreState.running)
    assert await async_setup_component(hass, "trace", {})
    scripts = {
        "fill": {"sequence": [action(device_id, "run_pump", seconds=180)]},
        "finish": {"sequence": [action(device_id, "stop_all", stop_entities=["script.fill"])]},
    }
    assert await async_setup_component(hass, "script", {"script": scripts})
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    target = {"entity_id": "script.fill"}
    async with asyncio.timeout(5):
        await hass.services.async_call("script", "turn_on", target, blocking=True)
        while not integration.state.pump_state:
            await integration._changed.wait()
        if stop == "turn_off":
            await hass.services.async_call("script", "turn_off", target, blocking=True)
        else:
            await hass.services.async_call("script", "finish", {}, blocking=True)
        while integration.state.pump_state is not False:
            await integration._changed.wait()
    assert hass.states.is_state("script.fill", "off")
    assert integration.connected


@pytest.mark.parametrize("direct", [True, False])
async def test_stop_all_forwards_selection_and_context_and_waits(hass, device_id, direct):
    completed = []

    async def stop_all(call):
        await asyncio.sleep(0)
        completed.append(call)

    hass.services.async_register(DOMAIN, "stop_all", stop_all, schema=SERVICE_SCHEMAS["stop_all"])
    selected = ["script.fill_bag", "automation.preheat"]
    config = action(device_id, "stop_all", stop_entities=selected, alias="Finish session")
    context = Context()
    if direct:
        await device_action.async_call_action_from_config(hass, config, {}, context)
    else:
        validated = await script.async_validate_action_config(hass, config)
        await script.Script(hass, [validated], "Shutdown", "script").async_run(context=context)
    (call,) = completed
    assert call.context is context
    assert call.data == {"device_id": [device_id], "entity_id": selected}


async def test_read_only_user_cannot_start_pump(hass, device_id, integration, peripheral):
    await hass.auth.async_create_user("Owner")
    viewer = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_READ_ONLY])
    await connect_manager(integration)
    config = await script.async_validate_action_config(hass, action(device_id, "pump_on"))
    context = Context(user_id=viewer.id)
    with pytest.raises(Unauthorized):
        await script.Script(hass, [config], "Run pump", "script").async_run(context=context)
    peripheral.write_gatt_char.assert_not_awaited()
