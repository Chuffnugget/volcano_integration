"""Physical display units, bit commands and HA temperature conversion."""

import asyncio

import pytest
from bleak import BleakError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.volcano_integration.const import (
    DOMAIN,
    REGISTER2_UUID,
    UUID_HEATER_SETPOINT,
    UUID_PUMP_NOTIFICATIONS,
)
from custom_components.volcano_integration.protocol import (
    decode_temperature,
    decode_temperature_unit,
    encode_temperature,
    encode_temperature_unit,
)

from .conftest import connect_manager, drain


def test_official_unit_register_vectors():
    assert decode_temperature_unit(bytes.fromhex("0010")) == "C"
    assert decode_temperature_unit(bytes.fromhex("0012")) == "F"
    assert encode_temperature_unit("F") == bytes.fromhex("00020100")
    assert encode_temperature_unit("C") == bytes.fromhex("00020000")
    with pytest.raises(ValueError):
        encode_temperature_unit("K")


def test_every_whole_fahrenheit_target_survives_wire_rounding():
    previous = None
    for fahrenheit in range(104, 447):
        celsius = decode_temperature(encode_temperature(fahrenheit, "F"))
        assert round(celsius * 9 / 5 + 32) == fahrenheit
        if previous is not None:
            assert celsius > previous
        previous = celsius
    assert encode_temperature(350, "F") == bytes.fromhex("e7060000")  # 176.7 °C
    assert encode_temperature(104, "F") == (400).to_bytes(4, "little")
    assert encode_temperature(446, "F") == (2300).to_bytes(4, "little")


@pytest.mark.parametrize("value", [103.9, 446.1, float("nan"), float("inf")])
def test_fahrenheit_validation_precedes_rounding(value):
    with pytest.raises(ValueError):
        encode_temperature(value, "F")


async def test_unit_select_preserves_bits_and_updates_card_attributes(
    hass, integration, peripheral
):
    registry = er.async_get(hass)
    select_id = registry.async_get_entity_id(
        "select", DOMAIN, "volcano_temperature_unit_AA:BB:CC:DD:EE:FF"
    )
    current_id = registry.async_get_entity_id(
        "sensor", DOMAIN, "volcano_current_temperature_AA:BB:CC:DD:EE:FF"
    )
    target_id = registry.async_get_entity_id(
        "number", DOMAIN, "volcano_heater_temperature_setpoint_AA:BB:CC:DD:EE:FF"
    )
    assert hass.states.get(select_id).state == "unavailable"
    peripheral.values[REGISTER2_UUID] = bytes.fromhex("0010")
    await connect_manager(integration)
    assert hass.states.get(select_id).state == "°C"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select_id, "option": "°F"}, blocking=True
    )
    assert peripheral.values[REGISTER2_UUID] == bytes.fromhex("0012")
    assert hass.states.get(select_id).state == "°F"
    for entity_id in (current_id, target_id):
        assert hass.states.get(entity_id).attributes["device_temperature_unit"] == "F"
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select_id, "option": "°C"}, blocking=True
    )
    assert peripheral.values[REGISTER2_UUID] == bytes.fromhex("0010")
    peripheral.write_gatt_char.side_effect = None
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await integration.set_temperature_unit("F")
    assert hass.states.get(select_id).state == "°C"
    await integration.stop()
    assert hass.states.get(select_id).state == "unavailable"
    assert integration.state.temperature_unit is None


async def test_physical_notifications_and_polling_update_unit(manager, peripheral, monkeypatch):
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.TEMP_POLL_INTERVAL", 0.001
    )
    await connect_manager(manager)
    assert manager.state.temperature_unit == "C"
    peripheral.notification_callbacks[REGISTER2_UUID](None, bytes.fromhex("0002"))
    assert manager.state.temperature_unit == "F"
    async with asyncio.timeout(1):
        while manager.state.temperature_unit != "C":
            await manager._changed.wait()


async def test_unit_notification_wins_over_stale_read(manager, peripheral):
    await connect_manager(manager)
    original = peripheral.read_gatt_char.side_effect

    async def stale_read(uuid):
        data = await original(uuid)
        if uuid == REGISTER2_UUID:
            peripheral.notification_callbacks[uuid](None, bytes.fromhex("0002"))
        return data

    peripheral.read_gatt_char.side_effect = stale_read
    async with manager._io_lock:
        await manager._read_temperature_unit()
    assert manager.state.temperature_unit == "F"
    manager._unit_notification(object(), bytes(2))
    assert manager.state.temperature_unit == "F"
    await manager.stop()
    peripheral.notification_callbacks[REGISTER2_UUID](None, bytes.fromhex("0002"))
    assert manager.state.temperature_unit is None


@pytest.mark.parametrize("notify", [True, False])
@pytest.mark.parametrize("unit,expected", [("F", 1767), ("C", 1770)])
async def test_stale_unit_read_keeps_queued_number_in_correct_unit(
    manager, peripheral, notify, unit, expected
):
    previous = bytes(2) if unit == "F" else bytes.fromhex("0002")
    peripheral.values[REGISTER2_UUID] = previous
    if not notify:
        peripheral.properties[REGISTER2_UUID] = ["read", "write"]
    await connect_manager(manager)
    stale = asyncio.Event()

    async def read(uuid):
        if uuid == REGISTER2_UUID and (notify or not stale.is_set()):
            stale.set()
            return previous
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    change = asyncio.create_task(manager.set_temperature_unit(unit))
    await asyncio.wait_for(stale.wait(), 1)
    target = asyncio.create_task(
        manager.set_heater_temperature((350 - 32) * 5 / 9, use_device_unit=True)
    )
    try:
        if notify:
            await drain()
            assert not target.done()
            peripheral.notification_callbacks[REGISTER2_UUID](
                None, peripheral.values[REGISTER2_UUID]
            )
        await asyncio.wait_for(asyncio.gather(change, target), 2)
        assert manager.state.temperature_unit == unit
        assert peripheral.values[UUID_HEATER_SETPOINT] == expected.to_bytes(4, "little")
    finally:
        change.cancel()
        target.cancel()
        await asyncio.gather(change, target, return_exceptions=True)


@pytest.mark.parametrize("failure", ["cancel", "busy", "stall"])
async def test_stale_unit_then_failed_confirmation_blocks_queued_number(
    manager, peripheral, monkeypatch, failure
):
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.45
    )
    await connect_manager(manager)
    notify = peripheral.notification_callbacks[REGISTER2_UUID]
    notify(None, bytes(2))
    stale = asyncio.Event()
    reads = 0

    async def read(uuid):
        nonlocal reads
        if uuid == REGISTER2_UUID:
            reads += 1
            if failure == "stall" and reads >= 3:
                # The overall deadline cancels a third read after two old replies.
                await asyncio.Future()
            if failure == "busy" and stale.is_set():
                raise BleakError("Register busy")
            stale.set()
            return bytes(2)
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    change = asyncio.create_task(manager.set_temperature_unit("F"))
    await asyncio.wait_for(stale.wait(), 1)
    celsius = (350 - 32) * 5 / 9
    target = asyncio.create_task(manager.set_heater_temperature(celsius, use_device_unit=True))
    await drain()
    assert not target.done()
    if failure == "cancel":
        change.cancel()
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else HomeAssistantError):
        await change
    if failure == "stall":
        assert reads >= 3
    with pytest.raises(HomeAssistantError, match="unit is unknown"):
        await target
    peripheral.write_gatt_char.assert_awaited_once()
    assert manager.state.temperature_unit is manager.state.temperature_unit_fallback is None
    notify(None, peripheral.values[REGISTER2_UUID])
    await manager.set_heater_temperature(celsius, use_device_unit=True)
    assert peripheral.values[UUID_HEATER_SETPOINT] == (1767).to_bytes(4, "little")


async def test_unit_polling_works_when_notifications_are_unsupported(
    manager, peripheral, monkeypatch
):
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.TEMP_POLL_INTERVAL", 0.01
    )

    async def notify(uuid, callback):
        if uuid == REGISTER2_UUID:
            raise BleakError("Notifications unavailable")
        await peripheral.notify(uuid, callback)

    peripheral.start_notify.side_effect = notify
    peripheral.values[REGISTER2_UUID] = bytes.fromhex("0002")
    await connect_manager(manager)
    assert manager.state.temperature_unit == "F"
    assert REGISTER2_UUID not in peripheral.notification_callbacks

    # Change the unit on the panel after the initial read, without sending an update.
    peripheral.values[REGISTER2_UUID] = bytes(2)
    async with asyncio.timeout(1):
        while manager.state.temperature_unit != "C":
            await manager._changed.wait()
    assert manager.connected


async def test_indication_only_unit_change_does_not_delay_stop(manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    peripheral.properties[REGISTER2_UUID] = ["indicate", "write"]
    await connect_manager(manager)
    assert manager.supports_temperature_unit
    indicate = peripheral.notification_callbacks[REGISTER2_UUID]
    indicate(None, bytes.fromhex("0002"))
    assert manager.state.temperature_unit == "F"
    change = asyncio.create_task(manager.set_temperature_unit("C"))
    try:
        await drain()
        assert peripheral.values[REGISTER2_UUID] == bytes(2)
        await asyncio.wait_for(manager.async_stop_outputs(), 1)
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
        assert not change.done()
        indicate(None, bytes(2))
        await asyncio.wait_for(change, 1)
        assert manager.state.temperature_unit == "C"
    finally:
        change.cancel()
        await asyncio.gather(change, return_exceptions=True)


@pytest.mark.parametrize("subscribe", [True, False])
async def test_busy_unit_read_retries_without_blocking_stop(manager, peripheral, subscribe):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    if not subscribe:
        peripheral.properties[REGISTER2_UUID] = ["read", "write"]
    await connect_manager(manager)
    busy = asyncio.Event()

    async def read(uuid):
        if uuid == REGISTER2_UUID and peripheral.values[UUID_PUMP_NOTIFICATIONS] != bytes(2):
            busy.set()
            raise BleakError("Register busy")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    change = asyncio.create_task(manager.set_temperature_unit("F"))
    commands = [change]
    try:
        await asyncio.wait_for(busy.wait(), 1)
        target = asyncio.create_task(
            manager.set_heater_temperature((350 - 32) * 5 / 9, use_device_unit=True)
        )
        commands.append(target)
        await drain()
        assert not target.done()
        await asyncio.wait_for(manager.async_stop_outputs(), 1)
        await asyncio.wait_for(asyncio.gather(*commands), 1)
        assert manager.state.temperature_unit == "F"
        assert manager.state.target_temperature == 176.7
    finally:
        for task in commands:
            task.cancel()
        await asyncio.gather(*commands, return_exceptions=True)


@pytest.mark.parametrize("report", ["during_read", "between_reads", "none"])
async def test_hung_unit_read_yields_to_stop_and_requires_fresh_status(
    manager, peripheral, monkeypatch, report
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.5
    )
    notify = peripheral.notification_callbacks[REGISTER2_UUID]
    notify(None, bytes(2))
    reading = asyncio.Event()

    async def read(uuid):
        if uuid == REGISTER2_UUID:
            reading.set()
            if report == "during_read":
                notify(None, bytes.fromhex("0002"))
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    change = asyncio.create_task(manager.set_temperature_unit("C" if report == "none" else "F"))
    try:
        await asyncio.wait_for(reading.wait(), 1)
        await asyncio.wait_for(manager.async_stop_outputs(), 1)
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
        if report == "none":
            # The old C notification cannot confirm a write on a readable register.
            assert not change.done()
            with pytest.raises(HomeAssistantError, match="did not confirm"):
                await change
            assert manager.state.temperature_unit is None
        else:
            if report == "between_reads":
                assert not change.done()
                notify(None, bytes.fromhex("0002"))
            await asyncio.wait_for(change, 1)
            assert manager.state.temperature_unit == "F"
        assert manager.connected
    finally:
        change.cancel()
        await asyncio.gather(change, return_exceptions=True)


@pytest.mark.parametrize("notify_only", [False, True])
@pytest.mark.parametrize("failure", ["lost", "cancel", "matching"])
async def test_notification_during_failed_unit_write_cannot_misround_queued_target(
    manager, peripheral, notify_only, failure
):
    if notify_only:
        peripheral.notify_only(REGISTER2_UUID)
    await connect_manager(manager)
    notify = peripheral.notification_callbacks[REGISTER2_UUID]
    started = asyncio.Event()
    release = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid != REGISTER2_UUID:
            return await peripheral.write(characteristic, data, **kwargs)
        # The peripheral can repeat the old unit while the write is in flight.
        notify(None, bytes(2))
        if failure == "lost":
            notify(None, bytes(2))
        await peripheral.write(characteristic, data, **kwargs)
        if failure == "matching":
            notify(None, peripheral.values[REGISTER2_UUID])
        started.set()
        await release.wait()
        raise BleakError("Response lost")

    peripheral.write_gatt_char.side_effect = write
    change = asyncio.create_task(manager.set_temperature_unit("F"))
    await asyncio.wait_for(started.wait(), 1)
    celsius = (350 - 32) * 5 / 9
    target = asyncio.create_task(manager.set_heater_temperature(celsius, use_device_unit=True))
    await drain()
    assert not target.done()
    if failure == "cancel":
        change.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError if failure == "cancel" else HomeAssistantError):
        await change
    if failure == "matching":
        await target
    else:
        with pytest.raises(HomeAssistantError, match="unit is unknown"):
            await target
        peripheral.write_gatt_char.assert_awaited_once()
        notify(None, peripheral.values[REGISTER2_UUID])
        await manager.set_heater_temperature(celsius, use_device_unit=True)
    assert peripheral.values[UUID_HEATER_SETPOINT] == (1767).to_bytes(4, "little")


async def test_old_notification_and_interrupted_unit_readback_do_not_confirm_refusal(
    manager, peripheral
):
    await connect_manager(manager)
    reading = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == REGISTER2_UUID:
            peripheral.notification_callbacks[REGISTER2_UUID](None, bytes(2))
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        if uuid == REGISTER2_UUID:
            reading.set()
            return bytes(2)
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    change = asyncio.create_task(manager.set_temperature_unit("F"))
    await asyncio.wait_for(reading.wait(), 1)
    change.cancel()
    with pytest.raises(asyncio.CancelledError):
        await change
    assert manager.state.temperature_unit is manager.state.temperature_unit_fallback is None
    with pytest.raises(HomeAssistantError, match="unit is unknown"):
        await manager.set_heater_temperature((350 - 32) * 5 / 9, use_device_unit=True)
    peripheral.write_gatt_char.assert_awaited_once()


async def test_uncertain_unit_write_cannot_use_old_unit(manager, peripheral):
    peripheral.notify_only(REGISTER2_UUID)
    await connect_manager(manager)
    peripheral.notification_callbacks[REGISTER2_UUID](None, bytes(2))

    async def lost_response(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        raise BleakError("Response lost")

    peripheral.write_gatt_char.side_effect = lost_response
    with pytest.raises(HomeAssistantError):
        await manager.set_temperature_unit("F")
    assert manager.connected
    assert peripheral.values[REGISTER2_UUID] == bytes.fromhex("0002")
    await manager._read_temperature_unit()
    with pytest.raises(HomeAssistantError, match="unit is unknown"):
        await manager.set_heater_temperature(180, use_device_unit=True)
    peripheral.write_gatt_char.assert_awaited_once()


async def test_queued_unit_commands_do_not_follow_a_reconnect(manager, peripheral):
    await connect_manager(manager)
    async with manager._unit_lock:
        change = asyncio.create_task(manager.set_temperature_unit("F"))
        number = asyncio.create_task(manager.set_heater_temperature(180, use_device_unit=True))
        await drain()
        await manager.stop()
        await connect_manager(manager)
    for result in await asyncio.gather(change, number, return_exceptions=True):
        assert isinstance(result, HomeAssistantError)
    peripheral.write_gatt_char.assert_not_awaited()
    assert manager.state.temperature_unit == "C"


@pytest.mark.parametrize("payload", [None, b"\x02"])
async def test_missing_or_malformed_unit_is_unknown(hass, integration, peripheral, payload):
    if payload is None:
        peripheral.properties[REGISTER2_UUID] = None
    else:
        peripheral.values[REGISTER2_UUID] = payload
    await connect_manager(integration)
    assert integration.state.temperature_unit is None
    target_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, "volcano_heater_temperature_setpoint_AA:BB:CC:DD:EE:FF"
    )
    if payload is None:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": target_id, "value": 180}, blocking=True
        )
        assert peripheral.values[UUID_HEATER_SETPOINT] == (1800).to_bytes(4, "little")
        assert hass.states.get(target_id).attributes["device_temperature_unit"] is None
    else:
        with pytest.raises(HomeAssistantError, match="unit is unknown"):
            await hass.services.async_call(
                "number", "set_value", {"entity_id": target_id, "value": 180}, blocking=True
            )
        peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize("entity_unit", ["°C", "°F"])
async def test_number_uses_device_fahrenheit_regardless_of_ha_entity_unit(
    hass, integration, peripheral, entity_unit
):
    registry = er.async_get(hass)
    target_id = registry.async_get_entity_id(
        "number", DOMAIN, "volcano_heater_temperature_setpoint_AA:BB:CC:DD:EE:FF"
    )
    registry.async_update_entity_options(target_id, "number", {"unit_of_measurement": entity_unit})
    await drain()
    peripheral.values[REGISTER2_UUID] = bytes.fromhex("0002")
    await connect_manager(integration)
    value = 350 if entity_unit == "°F" else (350 - 32) * 5 / 9
    await hass.services.async_call(
        "number", "set_value", {"entity_id": target_id, "value": value}, blocking=True
    )
    assert peripheral.values[UUID_HEATER_SETPOINT] == (1767).to_bytes(4, "little")
    assert integration.state.target_temperature == 176.7
    # Existing automation actions keep their Celsius contract, even in device F mode.
    await hass.services.async_call(
        DOMAIN, "set_temperature", {"temperature": 180, "wait_until_reached": False}, blocking=True
    )
    assert peripheral.values[UUID_HEATER_SETPOINT] == (1800).to_bytes(4, "little")
