"""Only an intentional, confirmed shutdown may dim the screen before BLE closes."""

import asyncio

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.volcano_integration.const import (
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
)

from .conftest import connect_manager, drain
from .test_standby import expire_countdown, fail_brightness_reads, writes


@pytest.mark.parametrize("level", [0, 10])
async def test_disconnect_dims_after_off_confirmation_and_restores_on_connect(
    manager, peripheral, level
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=level)
    confirmed = False

    async def read(uuid):
        nonlocal confirmed
        data = await peripheral.read(uuid)
        if uuid == UUID_PUMP_NOTIFICATIONS and data == bytes(2):
            confirmed = True
        return data

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_LED_BRIGHTNESS:
            assert confirmed and peripheral.is_connected
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    await manager.async_user_disconnect()
    assert writes(peripheral) == [
        (UUID_HEAT_OFF, 0),
        (UUID_PUMP_OFF, 0),
        (UUID_LED_BRIGHTNESS, level),
    ]
    assert not peripheral.is_connected
    assert manager.standby.active_brightness == 20

    await connect_manager(manager)
    await drain()
    assert manager.state.led_brightness == 20
    assert manager.standby.standby_at is not None


async def test_disconnect_never_brightens_a_display_lowered_between_polls(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    peripheral.values[UUID_LED_BRIGHTNESS] = (5).to_bytes(2, "little")
    await manager.async_user_disconnect()
    assert writes(peripheral) == [(UUID_HEAT_OFF, 0), (UUID_PUMP_OFF, 0)]
    assert not peripheral.is_connected


async def test_acknowledged_off_without_a_status_report_skips_dimming(
    manager, peripheral, monkeypatch
):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.03
    )
    await manager.async_user_disconnect()
    assert writes(peripheral) == [(UUID_HEAT_OFF, 0), (UUID_PUMP_OFF, 0)]
    assert not peripheral.is_connected


@pytest.mark.parametrize("failure", ["unavailable", "read", "refused", "readback"])
async def test_display_failure_cannot_block_disconnect(manager, peripheral, failure):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    if failure == "unavailable":
        peripheral.properties[UUID_LED_BRIGHTNESS] = ["read"]
    elif failure == "read":
        fail_brightness_reads(peripheral)
    elif failure == "refused":
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    else:

        async def lose_readback(characteristic, data, **kwargs):
            await peripheral.write(characteristic, data, **kwargs)
            if characteristic.uuid == UUID_LED_BRIGHTNESS:
                fail_brightness_reads(peripheral)

        peripheral.write_gatt_char.side_effect = lose_readback

    await manager.async_user_disconnect()
    expected = [(UUID_HEAT_OFF, 0), (UUID_PUMP_OFF, 0)]
    if failure in ("refused", "readback"):
        expected.append((UUID_LED_BRIGHTNESS, 10))
    assert writes(peripheral) == expected
    assert not manager.connection_requested
    assert not peripheral.is_connected


async def test_stalled_display_read_cannot_hold_the_bluetooth_connection(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    stalled = asyncio.Event()

    async def read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            stalled.set()
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    await asyncio.wait_for(manager.async_user_disconnect(), 2)
    assert stalled.is_set()
    assert writes(peripheral) == [(UUID_HEAT_OFF, 0), (UUID_PUMP_OFF, 0)]
    assert not peripheral.is_connected


@pytest.mark.parametrize("status", [bytes.fromhex("2000"), b"\x00"], ids=["heater_on", "invalid"])
async def test_new_status_during_dim_readback_invalidates_shutdown(manager, peripheral, status):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)

    async def read(uuid):
        data = await peripheral.read(uuid)
        if uuid == UUID_LED_BRIGHTNESS and int.from_bytes(data, "little") == 10:
            # The cached register would still report OFF. Trust the new notification.
            peripheral.notification_callback(None, status)
        return data

    peripheral.read_gatt_char.side_effect = read
    with pytest.raises(HomeAssistantError, match="still connected"):
        await manager.async_user_disconnect()
    assert manager.connected
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("disconnect", [False, True])
@pytest.mark.parametrize("mask", [HEATER_ENABLED_MASK, PUMP_ENABLED_MASK])
@pytest.mark.parametrize("after_write", [False, True])
async def test_panel_start_while_dimming_without_notifications(
    hass, manager, peripheral, disconnect, mask, after_write
):
    # Poll-only before the write. After it, simulate a delayed notification
    # on firmware that also supports reading the status directly.
    if not after_write:
        peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=0)

    async def start_at_panel(uuid):
        data = await peripheral.read(uuid)
        if uuid == UUID_LED_BRIGHTNESS and (data == bytes(2)) == after_write:
            peripheral.values[UUID_PUMP_NOTIFICATIONS] = mask.to_bytes(2, "little")
        return data

    peripheral.read_gatt_char.side_effect = start_at_panel
    if disconnect:
        with pytest.raises(HomeAssistantError, match="still connected"):
            await manager.async_user_disconnect()
    else:
        await expire_countdown(hass, manager.standby)
    await drain()

    assert manager.connected
    assert manager.standby.status == "Active"
    assert manager.state.led_brightness == 20
    levels = [value for uuid, value in writes(peripheral) if uuid == UUID_LED_BRIGHTNESS]
    assert levels == ([0, 20] if after_write else [])


async def test_lost_final_status_keeps_bluetooth_open(manager, peripheral, monkeypatch):
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=0)
    monkeypatch.setattr(
        "custom_components.volcano_integration.bluetooth_coordinator.IO_TIMEOUT", 0.05
    )

    async def stall_after_dim(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS and peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2):
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = stall_after_dim
    with pytest.raises(HomeAssistantError, match="still connected"):
        await asyncio.wait_for(manager.async_user_disconnect(), timeout=1)
    await drain()
    assert manager.connected
    assert manager.state.heat_state is manager.state.pump_state is None
    assert manager.state.led_brightness == 20


@pytest.mark.parametrize("link_loss", [False, True])
async def test_shutdown_and_link_loss_leave_display_alone(manager, peripheral, link_loss):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    if link_loss:
        peripheral.drop()
        await drain()
    await manager.async_shutdown()
    peripheral.write_gatt_char.assert_not_awaited()


async def test_pump_cannot_restart_while_disconnect_is_dimming(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    started, release = asyncio.Event(), asyncio.Event()

    async def pause_dim(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_LED_BRIGHTNESS:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = pause_dim
    disconnect = asyncio.create_task(manager.async_user_disconnect())
    try:
        await asyncio.wait_for(started.wait(), 1)
        pump = asyncio.create_task(manager.write_gatt_command(UUID_PUMP_ON, b"\x01"))
        await drain()
    finally:
        release.set()
        await asyncio.wait_for(disconnect, 1)
    with pytest.raises(HomeAssistantError):
        await pump
    assert UUID_PUMP_ON not in [uuid for uuid, _ in writes(peripheral)]
    assert not peripheral.is_connected
