"""A deliberate disconnect must stop both outputs before releasing Bluetooth."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from bleak import BleakError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_HEAT_OFF,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
)

from .conftest import connect_manager, drain


async def test_outputs_are_written_and_confirmed_before_disconnect(manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    events = []

    async def write(characteristic, data, **kwargs):
        events.append((characteristic.uuid, data))
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            events.append("status")
        return await peripheral.read(uuid)

    async def close():
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
        events.append("disconnect")
        await peripheral.close()

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    peripheral.disconnect.side_effect = close
    await manager.async_user_disconnect()
    assert events == [
        (UUID_HEAT_OFF, b"\x00"),
        (UUID_PUMP_OFF, b"\x00"),
        "status",
        "disconnect",
    ]
    assert not manager.connection_requested
    assert manager._run_task is None


@pytest.mark.parametrize("waiting_for_io", [False, True])
async def test_reload_during_disconnect_preserves_off_confirmation(
    manager, peripheral, waiting_for_io
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    started = asyncio.Event()
    resume = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            started.set()
            await resume.wait()
        await peripheral.write(characteristic, data, **kwargs)

    if waiting_for_io:
        await manager._io_lock.acquire()
    else:
        peripheral.write_gatt_char.side_effect = write
    disconnect = asyncio.create_task(manager.async_user_disconnect())
    if waiting_for_io:
        await drain()
        assert manager._off_waiters == 1
    else:
        await asyncio.wait_for(started.wait(), 1)
    shutdown = asyncio.create_task(manager.async_shutdown())
    await drain()
    assert not manager.connected
    assert peripheral.is_connected
    if waiting_for_io:
        manager._io_lock.release()
    else:
        resume.set()
    await asyncio.gather(disconnect, shutdown)
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert not peripheral.is_connected


@pytest.mark.parametrize("interrupt", ["cancel", "late_disconnect"])
async def test_unload_waits_for_accepted_stop(manager, peripheral, interrupt):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    async with manager._io_lock:
        stop = asyncio.create_task(manager.async_stop_outputs())
        await drain()
        assert manager._off_waiters == 1
        unload = asyncio.create_task(manager.async_shutdown())
        await drain()
        assert not manager.connected
        if interrupt == "cancel":
            unload.cancel()
        else:
            late_disconnect = asyncio.create_task(manager.async_user_disconnect())
        await drain()

    if interrupt == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await unload
    else:
        with pytest.raises(HomeAssistantError, match="unloaded"):
            await late_disconnect
        await unload
    await stop
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert not peripheral.is_connected


@pytest.mark.parametrize(
    ("service", "outputs", "expected_status"),
    [
        ("heat_off", [UUID_HEAT_OFF], "0020"),
        ("pump_off", [UUID_PUMP_OFF], "2000"),
        ("stop_all", [UUID_HEAT_OFF, UUID_PUMP_OFF], "0000"),
        ("disconnect", [UUID_HEAT_OFF, UUID_PUMP_OFF], "0000"),
    ],
)
@pytest.mark.parametrize("pause", ["off", "brightness", "rejected_brightness"])
async def test_reload_finishes_accepted_off_actions(
    hass, entry, integration, peripheral, monkeypatch, service, outputs, expected_status, pause
):
    """Reload while OFF is on the wire or queued behind an unrelated write."""
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(integration)
    started, resume = asyncio.Event(), asyncio.Event()
    unloading = asyncio.Event()
    shutdown = integration.async_shutdown
    reports = []

    async def track_shutdown():
        unloading.set()
        await shutdown()

    async def write(characteristic, data, **kwargs):
        if not started.is_set():
            started.set()
            await resume.wait()
            if pause == "rejected_brightness":
                raise BleakError("Brightness refused")
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        data = await peripheral.read(uuid)
        if uuid == UUID_PUMP_NOTIFICATIONS:
            reports.append(data.hex())
        return data

    def call(action):
        return asyncio.create_task(hass.services.async_call(DOMAIN, action, {}, blocking=True))

    monkeypatch.setattr(integration, "async_shutdown", track_shutdown)
    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    brightness = None
    try:
        if pause != "off":
            brightness = call("set_led_brightness")
            await asyncio.wait_for(started.wait(), 1)
        stop = call(service)
        await asyncio.wait_for(started.wait(), 1)
        if brightness:
            await drain()
            assert integration._off_waiters == 1
        reload_entry = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
        await asyncio.wait_for(unloading.wait(), 2)
        assert peripheral.is_connected
    finally:
        resume.set()

    if brightness:
        with pytest.raises(HomeAssistantError):
            await brightness
    await reload_entry
    await stop
    writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
    assert writes == ([UUID_LED_BRIGHTNESS] if brightness else []) + outputs
    assert reports[-1] == expected_status
    peripheral.disconnect.assert_awaited_once()


@pytest.mark.parametrize("control", ["action", "button"])
async def test_both_ha_disconnect_controls_stop_outputs(hass, integration, peripheral, control):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(integration)
    if control == "action":
        await hass.services.async_call(DOMAIN, "disconnect", {}, blocking=True)
    else:
        entity_id = er.async_get(hass).async_get_entity_id(
            "button", DOMAIN, "volcano_disconnect_button_AA:BB:CC:DD:EE:FF"
        )
        await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert not peripheral.is_connected
    assert not integration.connection_requested


@pytest.mark.parametrize("failed_uuid", [UUID_HEAT_OFF, UUID_PUMP_OFF])
async def test_failed_off_write_still_attempts_other_output_and_keeps_connection(
    manager, peripheral, failed_uuid
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)

    peripheral.refused_writes.add(failed_uuid)
    with pytest.raises(HomeAssistantError, match="Could not turn off.*still connected"):
        await manager.async_user_disconnect()
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    peripheral.disconnect.assert_not_awaited()
    assert manager.connected
    peripheral.refused_writes.remove(failed_uuid)
    await manager.async_user_disconnect()
    assert not manager.connected


@pytest.mark.parametrize("cancel_caller", [False, True])
async def test_connection_wait_resumes_after_failed_disconnect(manager, peripheral, cancel_caller):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_PUMP_OFF:
            # The last status arrives while Disconnect still owns the link.
            peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])
            started.set()
            await release.wait()
            raise BleakError("Pump command refused")
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    disconnect = asyncio.create_task(manager.async_user_disconnect())
    try:
        await asyncio.wait_for(started.wait(), 1)
        if cancel_caller:
            disconnect.cancel()
            with pytest.raises(asyncio.CancelledError):
                await disconnect
        waiter = asyncio.create_task(manager.wait_until_connected(0.5, wait_for_request=True))
        await drain()
        assert not waiter.done()
    finally:
        release.set()
    if not cancel_caller:
        with pytest.raises(HomeAssistantError, match="still connected"):
            await disconnect
    await waiter
    assert manager.connected and not manager.disconnecting
    assert manager.state.pump_state is True


@pytest.mark.parametrize("status", [bytes.fromhex("2020"), b"\x00"])
async def test_unconfirmed_outputs_leave_bluetooth_open(manager, peripheral, monkeypatch, status):
    await connect_manager(manager)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = status
    # Neither cached OFF states nor successful writes prove the device is now off.
    manager._publish(heat_state=False, pump_state=False)
    peripheral.write_gatt_char.side_effect = AsyncMock()
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.02
    )
    with pytest.raises(HomeAssistantError, match="did not confirm.*still connected"):
        await asyncio.wait_for(manager.async_user_disconnect(), 1)
    peripheral.disconnect.assert_not_awaited()
    assert manager.connected


async def test_missing_status_characteristic_does_not_silently_disconnect(manager, peripheral):
    await connect_manager(manager)
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = None
    with pytest.raises(HomeAssistantError, match="status is unavailable.*still connected"):
        await manager.async_user_disconnect()
    peripheral.disconnect.assert_not_awaited()
    assert manager.connected


async def test_new_on_notification_wins_over_stale_off_read(manager, peripheral):
    await connect_manager(manager)
    first_read, release = asyncio.Event(), asyncio.Event()

    async def read(uuid):
        if uuid != UUID_PUMP_NOTIFICATIONS:
            return await peripheral.read(uuid)
        if not first_read.is_set():
            peripheral.notification_callback(None, bytes.fromhex("2020"))
            first_read.set()
            return bytes(2)
        await release.wait()
        return bytes(2)

    peripheral.read_gatt_char.side_effect = read
    task = asyncio.create_task(manager.async_user_disconnect())
    try:
        await asyncio.wait_for(first_read.wait(), 1)
        await drain()
        assert not task.done()
        peripheral.disconnect.assert_not_awaited()
    finally:
        release.set()
        await asyncio.wait_for(task, 1)
    peripheral.disconnect.assert_awaited_once()


async def test_on_command_cannot_slip_between_off_commands_and_disconnect(manager, peripheral):
    await connect_manager(manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    disconnect = asyncio.create_task(manager.async_user_disconnect())
    try:
        await asyncio.wait_for(started.wait(), 1)
        pump_on = asyncio.create_task(manager.write_gatt_command(UUID_PUMP_ON, b"\x01"))
        await drain()
        assert not pump_on.done()
    finally:
        release.set()
    await asyncio.wait_for(disconnect, 1)
    with pytest.raises(HomeAssistantError, match="not connected"):
        await pump_on
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]


async def test_simultaneous_disconnects_only_stop_outputs_once(manager, peripheral):
    await connect_manager(manager)
    await asyncio.gather(manager.async_user_disconnect(), manager.async_user_disconnect())
    assert peripheral.write_gatt_char.await_count == 2
    peripheral.disconnect.assert_awaited_once()


@pytest.mark.parametrize("failure", ["drop", "refused"])
@pytest.mark.parametrize("cancelled", [0, 1, 2])
async def test_overlapping_disconnects_share_failure_and_allow_retry(
    manager, peripheral, failure, cancelled, caplog
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    started, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            started.set()
            await release.wait()
            if failure == "drop":
                peripheral.drop()
            raise BleakError("Write failed")
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    callers = [asyncio.create_task(manager.async_user_disconnect())]
    try:
        await asyncio.wait_for(started.wait(), 1)
        callers.append(asyncio.create_task(manager.async_user_disconnect()))
        await drain()
        for task in callers[:cancelled]:
            task.cancel()
        await drain()
    finally:
        release.set()
    results = await asyncio.gather(*callers, return_exceptions=True)
    await manager.hass.async_block_till_done()
    assert all(isinstance(result, asyncio.CancelledError) for result in results[:cancelled])
    for error in results[cancelled:]:
        assert isinstance(error, HomeAssistantError)
        expected = "Bluetooth was lost" if failure == "drop" else "still connected"
        assert expected in str(error)
    assert peripheral.write_gatt_char.await_count == 2
    reports = caplog.text.count("Volcano Disconnect failed after the caller left")
    assert reports == int(cancelled == 2)
    peripheral.write_gatt_char.side_effect = peripheral.write
    if failure == "drop":
        await connect_manager(manager)
    await manager.async_user_disconnect()
    assert peripheral.write_gatt_char.await_count == 4
    assert not manager.connected


async def test_link_loss_during_output_shutdown_reports_error_and_cancels_retries(
    manager, peripheral, ble
):
    await connect_manager(manager)

    async def write(*args, **kwargs):
        peripheral.drop()
        raise BleakError("Lost link")

    peripheral.write_gatt_char.side_effect = write
    with pytest.raises(HomeAssistantError, match="Bluetooth was lost"):
        await manager.async_user_disconnect()
    assert not manager.connection_requested
    assert manager._run_task is None
    assert manager.state.heat_state is None
    assert manager.state.pump_state is None
    await drain()
    assert ble.await_count == 1


async def test_disconnected_cancel_never_claims_to_have_turned_outputs_off(manager, peripheral):
    await manager.async_user_disconnect()
    peripheral.write_gatt_char.assert_not_awaited()
    assert manager.state.heat_state is None
    assert manager.state.pump_state is None
