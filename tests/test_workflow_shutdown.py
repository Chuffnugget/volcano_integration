"""Exercise the documented workflow and shutdown actions with real HA scripts."""

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_HEAT_ON,
    UUID_HEATER_SETPOINT,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
    UUID_TEMP,
)

from .conftest import connect_manager


@pytest.mark.parametrize("raw", [3001, 11800, 0x7FFF, 0xFF00, 0xFF4A])
async def test_bad_sample_aborts_wait_even_if_temperature_recovers(integration, peripheral, raw):
    await connect_manager(integration)
    wait = asyncio.create_task(integration.set_heater_temperature(180, wait=True))
    try:
        async with asyncio.timeout(2):
            while integration.state.target_temperature != 180:
                await integration._changed.wait()
        async with integration._io_lock:
            peripheral.values[UUID_TEMP] = raw.to_bytes(2, "little")
            await integration._read_temperature()
            assert integration.state.current_temperature is None
            peripheral.values[UUID_TEMP] = (2350).to_bytes(2, "little")
            await integration._read_temperature()
        with pytest.raises(HomeAssistantError, match="Could not read"):
            await asyncio.wait_for(wait, 1)
        assert integration.state.current_temperature == 235
        assert integration.connected
    finally:
        wait.cancel()
        await asyncio.gather(wait, return_exceptions=True)


@pytest.mark.parametrize("change", ["panel", "refused", "drop", "missing", "lost_read", "restored"])
async def test_script_verifies_target_before_starting_pump(hass, integration, peripheral, change):
    """A temperature sample can arrive before the next scheduled setpoint poll."""
    assert await async_setup_component(hass, "trace", {})
    script = {
        "sequence": [
            {
                "action": f"{DOMAIN}.set_temperature",
                "data": {"temperature": 180, "wait_until_reached": True},
            },
            {"action": f"{DOMAIN}.pump_on"},
        ]
    }
    assert await async_setup_component(hass, "script", {"script": {"session": script}})
    peripheral.values[UUID_TEMP] = (1790).to_bytes(2, "little")
    await connect_manager(integration)
    task = asyncio.create_task(hass.services.async_call("script", "session", {}, blocking=True))
    try:
        async with asyncio.timeout(2):
            while integration.state.target_temperature != 180:
                await integration._changed.wait()
        assert not task.done()

        async def read(uuid):
            if uuid == UUID_HEATER_SETPOINT:
                if change == "refused":
                    raise TimeoutError
                if change == "drop":
                    peripheral.drop()
            return await peripheral.read(uuid)

        peripheral.read_gatt_char.side_effect = read
        if change in ("panel", "missing", "lost_read"):
            peripheral.values[UUID_HEATER_SETPOINT] = (2100).to_bytes(2, "little")
        if change in ("missing", "lost_read"):
            peripheral.properties[UUID_HEATER_SETPOINT] = None if change == "missing" else ["write"]
        peripheral.values[UUID_TEMP] = (1800).to_bytes(2, "little")
        async with integration._io_lock:
            if change == "restored":
                # Restoring the same value must not revive a wait that lost its target.
                peripheral.properties[UUID_HEATER_SETPOINT] = None
                await integration._read_setpoint()
                del peripheral.properties[UUID_HEATER_SETPOINT]
                await integration._read_setpoint()
            await integration._read_temperature()
        with pytest.raises(HomeAssistantError, match="target changed|disconnected"):
            await asyncio.wait_for(task, 2)
        assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
            UUID_HEATER_SETPOINT
        ]
        if change == "panel":
            assert integration.state.target_temperature == 210
        elif change in ("missing", "lost_read"):
            assert integration.state.target_temperature is None
            assert integration.connected
        elif change == "restored":
            assert integration.state.target_temperature == 180
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("failure", ["initial_target", "pump_on", "dropped_heat", "dropped_air"])
async def test_documented_workflow_cleans_up_after_failure(
    hass, integration, peripheral, failure, workflow, monkeypatch
):
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.05
    )
    dropped = {"dropped_heat": UUID_HEAT_ON, "dropped_air": UUID_PUMP_ON}.get(failure)
    if dropped:
        peripheral.properties[dropped] = ["write-without-response"]
    assert await async_setup_component(hass, "trace", {})
    assert await async_setup_component(hass, "script", {"script": {"session": workflow}})
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_HEATER_SETPOINT] = (2200).to_bytes(2, "little")

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == dropped:
            assert not kwargs["response"]
            return
        if failure == "initial_target" and characteristic.uuid == UUID_HEATER_SETPOINT:
            return
        if failure == "pump_on" and characteristic.uuid == UUID_PUMP_ON:
            raise HomeAssistantError("Pump failed")
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    await hass.services.async_call("script", "session", {}, blocking=True)
    writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
    assert writes[0] == UUID_HEATER_SETPOINT
    assert (UUID_HEAT_ON in writes) == (failure != "initial_target")
    assert (UUID_PUMP_ON in writes) == (failure in ("pump_on", "dropped_air"))
    if dropped:
        # The failed start is rolled back before the workflow's Stop all.
        rollback = UUID_HEAT_OFF if dropped == UUID_HEAT_ON else UUID_PUMP_OFF
        assert writes[-4:-2] == [dropped, rollback]
    assert writes[-2:] == [UUID_HEAT_OFF, UUID_PUMP_OFF]
    assert integration.state.heat_state is integration.state.pump_state is False


@pytest.mark.parametrize(
    ("action", "uuid", "mask"),
    [
        ("heat_off", UUID_HEAT_OFF, HEATER_ENABLED_MASK),
        ("pump_off", UUID_PUMP_OFF, PUMP_ENABLED_MASK),
    ],
)
async def test_individual_off_rejects_dropped_command(
    hass, integration, peripheral, monkeypatch, action, uuid, mask
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = mask.to_bytes(2, "little")
    peripheral.properties[uuid] = ["write-without-response"]
    await connect_manager(integration)
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.03
    )

    async def drop(characteristic, data, **kwargs):
        assert characteristic.uuid == uuid and kwargs["response"] is False

    peripheral.write_gatt_char.side_effect = drop
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await hass.services.async_call(DOMAIN, action, {}, blocking=True)
    assert integration.connected
    assert int.from_bytes(peripheral.values[UUID_PUMP_NOTIFICATIONS], "little") & mask
