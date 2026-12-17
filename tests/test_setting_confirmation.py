"""Settings only succeed after readback or an explicit write acknowledgement."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.volcano_integration.bluetooth_coordinator import SETTINGS_READS
from custom_components.volcano_integration.const import (
    DOMAIN,
    REGISTER2_UUID,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_TEMP,
)

from .conftest import connect_manager, drain

SETTINGS = [
    (UUID_HEATER_SETPOINT, "set_heater_temperature", "target_temperature", 190, 170),
    (UUID_LED_BRIGHTNESS, "set_led_brightness", "led_brightness", 55, 20),
    (UUID_AUTO_SHUT_OFF_SETTING, "set_auto_shutoff_setting", "auto_shut_off_setting", 120, 30),
]


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS)
@pytest.mark.parametrize("acknowledged", [False, True])
async def test_dropped_readable_setting_publishes_actual_and_fails(
    manager, peripheral, uuid, setter, field, requested, previous, acknowledged
):
    peripheral.properties[uuid] = ["read", "write" if acknowledged else "write-without-response"]
    await connect_manager(manager)
    published = []
    unsubscribe = manager.async_add_listener(
        lambda: published.append(getattr(manager.state, field))
    )
    peripheral.write_gatt_char.side_effect = AsyncMock()
    try:
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await getattr(manager, setter)(requested)
    finally:
        unsubscribe()
    assert getattr(manager.state, field) == previous
    assert requested not in published
    assert manager.connected
    assert peripheral.write_gatt_char.await_args.kwargs["response"] is acknowledged


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS)
async def test_readback_confirms_setting_without_write_response(
    manager, peripheral, uuid, setter, field, requested, previous
):
    peripheral.properties[uuid] = ["read", "write-without-response"]
    await connect_manager(manager)
    await getattr(manager, setter)(requested)
    assert getattr(manager.state, field) == requested
    assert peripheral.write_gatt_char.await_args.kwargs["response"] is False


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS)
@pytest.mark.parametrize("acknowledged", [False, True])
async def test_unreadable_settings_require_acknowledgement(
    manager, peripheral, uuid, setter, field, requested, previous, acknowledged
):
    peripheral.properties[uuid] = ["write" if acknowledged else "write-without-response"]
    await connect_manager(manager)
    assert getattr(manager.state, field) is None
    if acknowledged:
        await getattr(manager, setter)(requested)
        assert getattr(manager.state, field) == requested
    else:
        with pytest.raises(HomeAssistantError, match="no readback or write acknowledgement"):
            await getattr(manager, setter)(requested)
        assert getattr(manager.state, field) is None
    assert manager.connected
    assert peripheral.write_gatt_char.await_args.kwargs["response"] is acknowledged
    assert uuid not in [call.args[0] for call in peripheral.read_gatt_char.await_args_list]


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS[1:])
async def test_write_only_setting_survives_polls_until_disconnect(
    manager, peripheral, uuid, setter, field, requested, previous
):
    peripheral.properties[uuid] = ["write"]
    await connect_manager(manager)
    await getattr(manager, setter)(requested)
    async with manager._io_lock:
        await manager._read_fields(SETTINGS_READS)
    assert getattr(manager.state, field) == requested
    await manager.stop()
    await connect_manager(manager)
    assert getattr(manager.state, field) is None


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS)
async def test_malformed_setting_readback_is_unknown_and_fails(
    manager, peripheral, uuid, setter, field, requested, previous
):
    await connect_manager(manager)
    peripheral.values[uuid] = b"\x00"
    peripheral.write_gatt_char.side_effect = AsyncMock()
    with pytest.raises(HomeAssistantError, match="reported an invalid"):
        await getattr(manager, setter)(requested)
    assert getattr(manager.state, field) is None
    assert manager.connected


@pytest.mark.parametrize("seconds", [0, 1740, 1801, 1859, 21660, 65535])
async def test_invalid_shutoff_stays_unknown_until_valid_poll(manager, peripheral, seconds):
    peripheral.values[UUID_AUTO_SHUT_OFF_SETTING] = seconds.to_bytes(2, "little")
    await connect_manager(manager)
    assert manager.state.auto_shut_off_setting is None
    peripheral.write_gatt_char.side_effect = AsyncMock()
    with pytest.raises(HomeAssistantError, match="invalid auto shutoff"):
        await manager.set_auto_shutoff_setting(30)
    async with manager._io_lock:
        await manager._read_fields(SETTINGS_READS)
        assert manager.state.auto_shut_off_setting is None
        peripheral.values[UUID_AUTO_SHUT_OFF_SETTING] = (360 * 60).to_bytes(2, "little")
        await manager._read_fields(SETTINGS_READS)
    assert manager.state.auto_shut_off_setting == 360
    assert manager.connected


@pytest.mark.parametrize("tenths", [0, 399, 2301, 2500, 11800, 65535])
async def test_invalid_target_stays_unknown_until_valid_poll(manager, peripheral, tenths):
    peripheral.values[UUID_HEATER_SETPOINT] = tenths.to_bytes(2, "little")
    peripheral.values[UUID_TEMP] = (2320).to_bytes(2, "little")
    await connect_manager(manager)
    assert manager.state.target_temperature is None
    assert manager.state.current_temperature == 232
    peripheral.write_gatt_char.side_effect = AsyncMock()
    with pytest.raises(HomeAssistantError, match="invalid target temperature"):
        await manager.set_heater_temperature(190, wait=True)
    async with manager._io_lock:
        await manager._read_setpoint()
        assert manager.state.target_temperature is None
        peripheral.values[UUID_HEATER_SETPOINT] = (1767).to_bytes(2, "little")
        await manager._read_setpoint()
    assert manager.state.target_temperature == 176.7
    assert manager.connected


async def test_dropped_target_cannot_complete_temperature_workflow(manager, peripheral):
    peripheral.properties[UUID_HEATER_SETPOINT] = ["read", "write-without-response"]
    await connect_manager(manager)
    peripheral.values[UUID_TEMP] = (2000).to_bytes(2, "little")
    peripheral.write_gatt_char.side_effect = AsyncMock()
    with pytest.raises(HomeAssistantError, match="did not confirm the target temperature"):
        await manager.set_heater_temperature(190, wait=True)
    assert manager.state.target_temperature == 170
    assert manager.connected


async def test_cancelled_setpoint_readback_invalidates_the_old_wait(manager, peripheral):
    await connect_manager(manager)
    waiter = asyncio.create_task(
        manager.wait_for_temperature(
            170, manager._generation, manager._temperature_sequence, timeout=2
        )
    )
    started = asyncio.Event()

    async def wait_for_read(uuid):
        if uuid == UUID_HEATER_SETPOINT:
            started.set()
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = wait_for_read
    change = asyncio.create_task(manager.set_heater_temperature(190))
    try:
        await asyncio.wait_for(started.wait(), 1)
        change.cancel()
        with pytest.raises(asyncio.CancelledError):
            await change
        assert manager.state.target_temperature is None
        with pytest.raises(HomeAssistantError, match="target changed"):
            await waiter
        peripheral.read_gatt_char.side_effect = peripheral.read
        await manager._read_setpoint()
        assert manager.state.target_temperature == 190
    finally:
        waiter.cancel()
        change.cancel()
        await asyncio.gather(waiter, change, return_exceptions=True)


@pytest.mark.parametrize("uuid,setter,field,requested,previous", SETTINGS)
@pytest.mark.parametrize(
    "initial,remaining",
    [(["read", "write"], None), (["read", "write"], ["write"]), (["write"], None)],
)
async def test_setting_lost_during_write_cannot_use_acknowledgement(
    manager, peripheral, uuid, setter, field, requested, previous, initial, remaining
):
    peripheral.properties[uuid] = initial
    await connect_manager(manager)
    assert getattr(manager.state, field) == (previous if "read" in initial else None)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        peripheral.properties[uuid] = remaining

    peripheral.write_gatt_char.side_effect = write
    with pytest.raises(HomeAssistantError, match="could not confirm"):
        await getattr(manager, setter)(requested)
    assert manager.connected and getattr(manager.state, field) is None
    await manager.stop()
    peripheral.properties[uuid] = ["write"]
    await connect_manager(manager)
    peripheral.write_gatt_char.side_effect = peripheral.write
    await getattr(manager, setter)(requested)
    assert getattr(manager.state, field) == requested


async def test_unreadable_acknowledged_target_still_waits_for_fresh_temperature(
    manager, peripheral
):
    peripheral.properties[UUID_HEATER_SETPOINT] = ["write"]
    await connect_manager(manager)
    waiter = asyncio.create_task(manager.set_heater_temperature(190, wait=True))
    try:
        await drain()
        assert manager.state.target_temperature == 190
        assert not waiter.done()
        # A missing readback must not erase an acknowledged desired target.
        async with manager._io_lock:
            await manager._read_setpoint()
        assert manager.state.target_temperature == 190
        peripheral.values[UUID_TEMP] = (1900).to_bytes(2, "little")
        async with manager._io_lock:
            await manager._read_temperature()
        await asyncio.wait_for(waiter, 1)
    finally:
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def test_target_is_not_published_while_readback_is_pending(manager, peripheral):
    await connect_manager(manager)
    reading, release = asyncio.Event(), asyncio.Event()
    original = peripheral.read_gatt_char.side_effect

    async def read(uuid):
        if uuid == UUID_HEATER_SETPOINT:
            reading.set()
            await release.wait()
        return await original(uuid)

    peripheral.read_gatt_char.side_effect = read
    command = asyncio.create_task(manager.set_heater_temperature(190))
    try:
        await asyncio.wait_for(reading.wait(), 1)
        assert manager.state.target_temperature == 170
        assert not command.done()
    finally:
        release.set()
        await asyncio.wait_for(command, 1)
    assert manager.state.target_temperature == 190


@pytest.mark.parametrize("initial,final,expected", [("C", "F", 1767), ("F", "C", 1770)])
async def test_number_queued_behind_unit_change_uses_completed_unit(
    hass, integration, peripheral, initial, final, expected
):
    peripheral.values[REGISTER2_UUID] = bytes.fromhex("0002") if initial == "F" else bytes(2)
    await connect_manager(integration)
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, "volcano_heater_temperature_setpoint_AA:BB:CC:DD:EE:FF"
    )
    number = hass.data["number"].get_entity(entity_id)
    written, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == REGISTER2_UUID:
            written.set()
            await release.wait()

    peripheral.write_gatt_char.side_effect = write
    unit_task = asyncio.create_task(integration.set_temperature_unit(final))
    temperature_task = None
    try:
        await asyncio.wait_for(written.wait(), 1)
        temperature_task = asyncio.create_task(number.async_set_native_value((350 - 32) * 5 / 9))
        await drain()
        assert not temperature_task.done()
    finally:
        release.set()
        await unit_task
        if temperature_task is not None:
            await temperature_task
    assert integration.state.temperature_unit == final
    assert peripheral.values[UUID_HEATER_SETPOINT] == expected.to_bytes(4, "little")


async def test_queued_number_rechecks_unknown_unit_before_writing(hass, integration, peripheral):
    await connect_manager(integration)
    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, "volcano_heater_temperature_setpoint_AA:BB:CC:DD:EE:FF"
    )
    number = hass.data["number"].get_entity(entity_id)
    async with integration._io_lock:
        command = asyncio.create_task(number.async_set_native_value(180))
        await drain()
        peripheral.notification_callbacks[REGISTER2_UUID](None, b"\x00")
    with pytest.raises(HomeAssistantError, match="unit is unknown"):
        await command
    peripheral.write_gatt_char.assert_not_awaited()
