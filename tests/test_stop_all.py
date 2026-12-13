"""Exercise best-effort Stop all against HA services and a simulated Volcano."""

import asyncio
from unittest.mock import Mock

import pytest
import voluptuous as vol
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockUser

from custom_components.volcano_integration import SERVICE_SCHEMAS
from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_HEAT_OFF,
    UUID_HEAT_ON,
    UUID_PUMP_OFF,
)

from .conftest import connect_manager, drain


@pytest.mark.parametrize("data", [{}, {"entity_id": []}])
async def test_stop_all_without_routines_keeps_bluetooth_connected(
    hass, integration, peripheral, data
):
    await connect_manager(integration)
    await hass.services.async_call(DOMAIN, "stop_all", data, blocking=True)
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    assert integration.state.heat_state is integration.state.pump_state is False
    assert integration.connected


async def test_stop_all_finishes_after_an_in_flight_heat_on(hass, integration, peripheral):
    await connect_manager(integration)
    started, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_ON:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    async with asyncio.TaskGroup() as group:
        group.create_task(hass.services.async_call(DOMAIN, "heat_on", {}, blocking=True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            stop = group.create_task(
                hass.services.async_call(DOMAIN, "stop_all", {}, blocking=True)
            )
            await drain()
            assert not stop.done()
        finally:
            release.set()
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_ON,
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    assert integration.state.heat_state is integration.state.pump_state is False


async def test_workflow_order_and_failures_do_not_skip_outputs(hass, integration, peripheral):
    await connect_manager(integration)
    calls = []

    async def cancel(call):
        calls.append((call.domain, call.data["entity_id"], call.context))
        if call.domain == DOMAIN:
            raise HomeAssistantError("cannot stop run")

    hass.services.async_register(DOMAIN, "stop_automation_runs", cancel)
    hass.services.async_register("script", "turn_off", cancel)
    hass.states.async_set("script.bag", "on")
    context = Context()
    with pytest.raises(HomeAssistantError) as error:
        await hass.services.async_call(
            DOMAIN,
            "stop_all",
            {"entity_id": ["script.bag", "script.missing", "automation.heat", "script.bag"]},
            blocking=True,
            context=context,
        )
    assert "cannot stop run" in str(error.value)
    assert "script.missing" in str(error.value)
    assert calls == [(DOMAIN, "automation.heat", context), ("script", "script.bag", context)]
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    assert integration.connected


async def test_first_off_write_failure_still_attempts_pump(hass, integration, peripheral):
    await connect_manager(integration)

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            raise HomeAssistantError("heater write failed")
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    with pytest.raises(HomeAssistantError, match="heater write failed"):
        await hass.services.async_call(DOMAIN, "stop_all", {}, blocking=True)
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]


async def test_partial_permissions_only_stop_authorized_outputs_and_runs(
    hass, integration, peripheral
):
    await connect_manager(integration)
    entities = er.async_get(hass)
    pump = entities.async_get_entity_id(
        "button", DOMAIN, f"volcano_pump_off_button_{integration.bt_address}"
    )
    user = MockUser().add_to_hass(hass)
    user.mock_policy({CAT_ENTITIES: {"entity_ids": {pump: {POLICY_CONTROL: True}}}})
    hass.states.async_set("script.private", "on")
    stop_script = Mock()
    hass.services.async_register("script", "turn_off", stop_script)
    with pytest.raises(HomeAssistantError) as error:
        await hass.services.async_call(
            DOMAIN,
            "stop_all",
            {"entity_id": ["script.private", "automation.private"]},
            blocking=True,
            context=Context(user_id=user.id),
        )
    assert "heat_off" in str(error.value)
    assert "script.private" in str(error.value)
    assert "automation.private" in str(error.value)
    stop_script.assert_not_called()
    peripheral.write_gatt_char.assert_awaited_once()
    assert peripheral.write_gatt_char.await_args.args[0].uuid == UUID_PUMP_OFF


@pytest.mark.parametrize("target", ["all", "light.heater", ["script.bag", "switch.other"]])
def test_stop_all_requires_explicit_routines(target):
    with pytest.raises(vol.Invalid):
        SERVICE_SCHEMAS["stop_all"]({"entity_id": target})
