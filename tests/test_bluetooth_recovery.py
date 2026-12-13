"""Recover missing GATT services and route actions without deprecated registry reads."""

import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest
from bleak.exc import BleakCharacteristicNotFoundError
from bleak_retry_connector import BleakClientWithServiceCache
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from custom_components.volcano_integration import bluetooth_coordinator as bt
from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    REGISTER2_UUID,
    UUID_HEAT_OFF,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_TEMP,
)

from .conftest import connect_manager


async def test_targeted_actions_do_not_read_deprecated_device_entries(hass, entry, integration):
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    guard = (
        patch.object(
            dr.DeviceEntry,
            "config_entries",
            new_callable=PropertyMock,
            side_effect=AssertionError("Deprecated config_entries read"),
        )
        if hasattr(device, "config_entry_id")
        else nullcontext()
    )
    with guard:
        for service in ("connect", "heat_off", "disconnect"):
            await hass.services.async_call(DOMAIN, service, {"device_id": device.id}, blocking=True)


@pytest.mark.parametrize("missing", [UUID_TEMP, UUID_PUMP_NOTIFICATIONS])
async def test_missing_required_characteristic_clears_cache_then_reconnects(
    manager, peripheral, ble, monkeypatch, missing
):
    peripheral.properties[missing] = None

    async def clear_cache():
        assert not manager.connected
        peripheral.read_gatt_char.assert_not_awaited()
        del peripheral.properties[missing]
        return True

    peripheral.clear_cache = AsyncMock(side_effect=clear_cache)
    monkeypatch.setattr(manager, "_wait_retry", AsyncMock())
    await connect_manager(manager)
    assert manager.connected
    assert manager.state.current_temperature == 170
    peripheral.clear_cache.assert_awaited_once()
    peripheral.disconnect.assert_awaited_once()
    assert ble.await_count == 2
    assert ble.call_args_list[0].args[0] is BleakClientWithServiceCache
    assert ble.call_args_list[0].kwargs["use_services_cache"] is True
    assert ble.call_args_list[1].kwargs["use_services_cache"] is False


async def test_unit_change_followed_by_lost_services_recovers_in_fahrenheit(
    manager, peripheral, ble, monkeypatch
):
    await connect_manager(manager)
    await manager.set_temperature_unit("F")
    assert peripheral.values[REGISTER2_UUID] == bytes.fromhex("0002")
    original = peripheral.read_gatt_char.side_effect
    cached = True

    async def stale_read(uuid):
        if cached and uuid == UUID_TEMP:
            raise BleakCharacteristicNotFoundError(uuid)
        return await original(uuid)

    async def clear_cache():
        nonlocal cached
        cached = False
        return True

    peripheral.read_gatt_char.side_effect = stale_read
    peripheral.clear_cache = AsyncMock(side_effect=clear_cache)
    monkeypatch.setattr(manager, "_wait_retry", AsyncMock())
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.TEMP_POLL_INTERVAL", 0.001
    )
    # Wake the existing poll immediately; the missing characteristic appears on reconnect.
    peripheral.drop()
    await manager.wait_until_connected(timeout=2)
    assert manager.state.temperature_unit == "F"
    assert ble.await_count == 3
    peripheral.clear_cache.assert_awaited_once()
    await manager.set_heater_temperature(350, unit="F")
    assert peripheral.values[UUID_HEATER_SETPOINT] == (1767).to_bytes(4, "little")


@pytest.mark.parametrize("cache_error", [TimeoutError(), OSError("Adapter disappeared")])
async def test_cache_clear_failure_keeps_retry_worker_alive(
    manager, peripheral, ble, monkeypatch, cache_error
):
    original = peripheral.read_gatt_char.side_effect
    first = True

    async def stale_read(uuid):
        nonlocal first
        if first and uuid == UUID_TEMP:
            first = False
            raise BleakCharacteristicNotFoundError(uuid)
        return await original(uuid)

    peripheral.read_gatt_char.side_effect = stale_read
    peripheral.clear_cache = AsyncMock(side_effect=cache_error)
    monkeypatch.setattr(manager, "_wait_retry", AsyncMock())
    await connect_manager(manager)
    assert manager.connected
    assert ble.call_args.kwargs["use_services_cache"] is False


async def test_stop_cancels_cache_clear_and_releases_connection(manager, peripheral):
    started = asyncio.Event()

    async def clear_cache():
        started.set()
        await asyncio.Event().wait()

    peripheral.read_gatt_char.side_effect = BleakCharacteristicNotFoundError(UUID_TEMP)
    peripheral.clear_cache = AsyncMock(side_effect=clear_cache)
    await manager.async_user_connect()
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.wait_for(manager.stop(), 1)
    assert not manager.connection_requested
    assert manager._run_task is None
    peripheral.disconnect.assert_awaited_once()


async def test_permanently_missing_characteristic_keeps_backoff_and_cannot_become_ready(
    manager, peripheral, monkeypatch
):
    retrying = asyncio.Event()
    peripheral.services.get_characteristic = lambda uuid: None
    peripheral.clear_cache = AsyncMock(return_value=True)

    async def wait_retry(delay):
        assert delay == 5
        retrying.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "_wait_retry", wait_retry)
    await manager.async_user_connect()
    await asyncio.wait_for(retrying.wait(), 1)
    assert not manager.connected
    assert manager.connection_requested
    with pytest.raises(HomeAssistantError, match="Timed out"):
        await manager.wait_until_connected(timeout=0.01)
    peripheral.read_gatt_char.assert_not_awaited()
    peripheral.clear_cache.assert_awaited_once()


@pytest.mark.parametrize(
    "outputs", [HEATER_ENABLED_MASK, PUMP_ENABLED_MASK, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK]
)
async def test_cached_on_does_not_mask_lost_adapter(manager, peripheral, ble, monkeypatch, outputs):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.01)
    retrying = asyncio.Event()
    resume = asyncio.Event()

    async def wait_retry(delay):
        retrying.set()
        await resume.wait()

    monkeypatch.setattr(manager, "_wait_retry", wait_retry)
    await connect_manager(manager)
    peripheral.notification_callback(None, outputs.to_bytes(2, "little"))
    assert manager.state.heat_state or manager.state.pump_state
    # The adapter still claims a connection but no command gets a reply.
    peripheral.read_gatt_char.side_effect = EOFError("Adapter stopped responding")
    peripheral.write_gatt_char.side_effect = EOFError("Adapter stopped responding")
    with pytest.raises(HomeAssistantError, match="Adapter stopped responding"):
        await manager.set_led_brightness(72)
    await asyncio.wait_for(retrying.wait(), 2)
    assert manager.connection_requested and not manager.connected
    assert manager.state.heat_state is manager.state.pump_state is None
    peripheral.disconnect.assert_awaited_once()
    peripheral.read_gatt_char.side_effect = peripheral.read
    peripheral.write_gatt_char.side_effect = peripheral.write
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = outputs.to_bytes(2, "little")
    resume.set()
    await manager.wait_until_connected(timeout=2)
    assert ble.await_count == 2
    assert manager.state.heat_state or manager.state.pump_state
    await manager.async_stop_outputs()
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)


@pytest.mark.parametrize("reply", ["status", "unit", "ack", "brightness"])
async def test_fresh_response_keeps_partial_link(manager, peripheral, reply):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.properties[UUID_HEATER_SETPOINT] = ["write"]
    await connect_manager(manager)
    peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])

    async def read(uuid):
        if reply == "brightness" and uuid == UUID_LED_BRIGHTNESS:
            return await peripheral.read(uuid)
        raise EOFError("Sensor unavailable")

    peripheral.read_gatt_char.side_effect = read
    async with manager._io_lock:
        for _ in range(bt.MAX_FAILED_POLLS - 1):
            await manager._poll_sensors()
        if reply == "status":
            peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])
        elif reply == "unit":
            peripheral.notification_callbacks[REGISTER2_UUID](None, bytes(2))
        elif reply == "ack":
            await manager._write(UUID_LED_BRIGHTNESS, bytes(2))
        await manager._poll_sensors()
        assert manager.connected and manager.state.heat_state
        assert manager.state.current_temperature is None
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("brightness", ["ok", "missing", "refused", "stalled"])
async def test_failed_advertised_reads_leave_off_available(
    manager, peripheral, monkeypatch, brightness
):
    """The target advertises reads, but only auxiliary registers reply."""
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.4)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
    if brightness == "missing":
        peripheral.properties[UUID_LED_BRIGHTNESS] = None
    await connect_manager(manager)
    peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])
    fresh_reply = asyncio.Event()
    failed = 0

    async def read(uuid):
        nonlocal failed
        if uuid == UUID_TEMP:
            failed += 1
            raise EOFError("Temperature unavailable")
        if uuid == UUID_HEATER_SETPOINT:
            raise EOFError("Target unavailable")
        if uuid == UUID_LED_BRIGHTNESS:
            if brightness == "refused":
                raise EOFError("Brightness unavailable")
            if brightness == "stalled":
                await asyncio.Future()
        if failed >= bt.MAX_FAILED_POLLS and uuid in (UUID_LED_BRIGHTNESS, REGISTER2_UUID):
            fresh_reply.set()
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    await asyncio.wait_for(fresh_reply.wait(), 2)
    assert manager.connected and manager.state.heat_state
    await manager.async_stop_outputs()
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("fault", ["failed", "stalled", "dropped"])
async def test_off_waiting_during_link_probe(manager, peripheral, monkeypatch, fault):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.03)
    await connect_manager(manager)
    probing = asyncio.Event()
    release = asyncio.Event()

    async def read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            probing.set()
            await release.wait()
            if fault == "dropped":
                peripheral.drop()
        if uuid == UUID_PUMP_NOTIFICATIONS and UUID_PUMP_OFF in peripheral.values:
            return await peripheral.read(uuid)
        raise EOFError("No response")

    peripheral.read_gatt_char.side_effect = read
    await asyncio.wait_for(probing.wait(), 2)
    stop = asyncio.create_task(manager.async_stop_outputs())
    try:
        await asyncio.sleep(0)
        if fault != "stalled":
            release.set()
        if fault == "dropped":
            with pytest.raises(HomeAssistantError, match="not connected"):
                await asyncio.wait_for(stop, 1)
            peripheral.write_gatt_char.assert_not_awaited()
        else:
            await asyncio.wait_for(stop, 0.7)
            assert manager.connected
            assert manager.state.heat_state is manager.state.pump_state is False
            peripheral.disconnect.assert_not_awaited()
    finally:
        release.set()
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)
