"""Auto Standby controls the display while the Volcano manages its own shutoff."""

import asyncio
from datetime import timedelta

import pytest
from bleak import BleakError
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.volcano_integration.bluetooth_coordinator import SETTINGS_READS
from custom_components.volcano_integration.const import (
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_TEMP,
)

from .conftest import connect_manager, drain


def report(peripheral, mask):
    data = mask.to_bytes(2, "little")
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = data
    peripheral.notification_callback(None, bytearray(data))


def writes(peripheral):
    return [
        (call.args[0].uuid, int.from_bytes(call.args[1], "little"))
        for call in peripheral.write_gatt_char.await_args_list
    ]


async def dim_display(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=0)
    async_fire_time_changed(hass, manager.standby.standby_at + timedelta(seconds=1))
    await drain()
    assert manager.standby.status == "Standby"
    assert peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2)


def fail_brightness_reads(peripheral):
    async def read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            raise BleakError("Brightness unavailable")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read


@pytest.mark.parametrize("output", [HEATER_ENABLED_MASK, PUMP_ENABLED_MASK])
async def test_idle_requires_both_off_and_ignores_cooling(hass, manager, peripheral, output):
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True, standby_brightness=0)
    report(peripheral, output)
    assert standby.status == "Active"
    assert standby.standby_at is None
    report(peripheral, 0)
    deadline = standby.standby_at
    assert standby.status == "Idle"
    peripheral.values[UUID_TEMP] = (1300).to_bytes(2, "little")
    await manager._read_temperature()
    report(peripheral, 0)
    assert standby.standby_at == deadline
    assert not writes(peripheral)

    async_fire_time_changed(hass, deadline + timedelta(seconds=1))
    await drain()
    assert standby.status == "Standby"
    report(peripheral, 0)
    await drain()
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 0)]
    report(peripheral, output)
    await drain()
    assert standby.status == "Active"
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 0), (UUID_LED_BRIGHTNESS, 20)]


@pytest.mark.parametrize("via_panel", [True, False])
async def test_target_change_wakes_display_and_restarts_delay(hass, manager, peripheral, via_panel):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True, standby_delay=1)
    async_fire_time_changed(hass, standby.standby_at + timedelta(seconds=1))
    await drain()
    assert standby.status == "Standby"
    if via_panel:
        peripheral.values[UUID_HEATER_SETPOINT] = (1810).to_bytes(2, "little")
        await manager._read_setpoint()
    else:
        await manager.set_heater_temperature(181)
    await drain()
    assert standby.status == "Idle"
    assert standby.standby_at is not None
    assert manager.state.led_brightness == 20
    assert manager.state.target_temperature == 181


@pytest.mark.parametrize("target", [170, 178])
async def test_panel_target_after_missed_poll(hass, manager, peripheral, target):
    await dim_display(hass, manager, peripheral)
    peripheral.values[UUID_HEATER_SETPOINT] = b""
    await manager._read_setpoint()
    assert manager.state.target_temperature is None

    peripheral.values[UUID_HEATER_SETPOINT] = (target * 10).to_bytes(2, "little")
    await manager._read_setpoint()
    await drain()
    assert manager.state.target_temperature == target
    changed = target != 170
    assert manager.standby.status == ("Idle" if changed else "Standby")
    assert manager.state.led_brightness == (20 if changed else 0)


@pytest.mark.parametrize("source", ["panel", "manual_write", "unchanged"])
async def test_brightness_after_missed_read(hass, manager, peripheral, source):
    await dim_display(hass, manager, peripheral)
    fail_brightness_reads(peripheral)
    if source == "manual_write":
        # The device accepts 77% but the readback fails.
        with pytest.raises(HomeAssistantError):
            await manager.set_led_brightness(77)
    else:
        await manager._read_fields(SETTINGS_READS)
        if source == "panel":
            peripheral.values[UUID_LED_BRIGHTNESS] = (77).to_bytes(2, "little")
    assert manager.state.led_brightness is None

    peripheral.read_gatt_char.side_effect = peripheral.read
    await manager._read_fields(SETTINGS_READS)
    await drain()
    changed = source != "unchanged"
    expected = 77 if changed else 20
    assert manager.standby.status == ("Idle" if changed else "Standby")
    assert manager.standby.active_brightness == expected
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == expected


@pytest.mark.parametrize("accepted", [True, False])
async def test_brightness_poll_after_unconfirmed_dim(hass, manager, peripheral, accepted):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    if accepted:
        fail_brightness_reads(peripheral)
    else:
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    async_fire_time_changed(hass, standby.standby_at + timedelta(seconds=1))
    await drain()
    assert standby.error

    peripheral.read_gatt_char.side_effect = peripheral.read
    peripheral.refused_writes.clear()
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert standby.active_brightness == 20
    if accepted:
        assert standby.status == "Standby"
        assert standby.error is None
    else:
        # The first poll still read 20%. A later change to 10% came from the panel.
        assert manager.state.led_brightness == 20
        peripheral.values[UUID_LED_BRIGHTNESS] = (10).to_bytes(2, "little")
        await manager._read_fields(SETTINGS_READS)
        await drain()
        assert standby.status == "Idle"
        assert standby.active_brightness == 10
        assert standby.error is None


async def test_manual_brightness_survives_dimming_and_reload(hass, integration, entry, peripheral):
    await connect_manager(integration)
    integration.standby.configure(enabled=True, standby_delay=0)
    await integration.set_led_brightness(83)
    report(peripheral, 0)
    await drain()
    assert integration.state.led_brightness == 10

    assert await hass.config_entries.async_reload(entry.entry_id)
    manager = await connect_manager(entry.runtime_data)
    await drain()
    assert manager.standby.active_brightness == 83
    assert manager.standby.status == "Standby"
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, n) for n in (83, 10, 83)]


@pytest.mark.parametrize("external_change", [False, True])
@pytest.mark.parametrize("reload_first", [False, True])
async def test_switching_off_while_disconnected_restores_only_our_dim(
    hass, integration, entry, peripheral, external_change, reload_first
):
    await dim_display(hass, integration, peripheral)
    if reload_first:
        assert await hass.config_entries.async_reload(entry.entry_id)
    else:
        await integration.async_user_disconnect()
    entry.runtime_data.standby.configure(enabled=False)
    if external_change:
        peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    if not reload_first:
        assert await hass.config_entries.async_reload(entry.entry_id)
    manager = await connect_manager(entry.runtime_data)
    await drain()
    assert manager.standby.status == "Disabled"
    expected = 65 if external_change else 20
    assert manager.state.led_brightness == expected
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == expected


@pytest.mark.parametrize("interruption", ["reload", "drop"])
async def test_restore_dim_applied_just_before_connection_loss(
    hass, integration, entry, peripheral, interruption
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    sent = asyncio.Event()
    reply = asyncio.Event()

    async def delay_dim_reply(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_LED_BRIGHTNESS and not sent.is_set():
            sent.set()
            await reply.wait()

    peripheral.write_gatt_char.side_effect = delay_dim_reply
    integration.standby.configure(enabled=True, standby_delay=0, standby_brightness=0)
    try:
        await asyncio.wait_for(sent.wait(), timeout=2)
        assert peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2)
        if interruption == "reload":
            reload_entry = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
            async with asyncio.timeout(2):
                while integration.connected:
                    await integration._changed.wait()
        else:
            peripheral.drop()
    finally:
        reply.set()
    if interruption == "reload":
        assert await reload_entry
    else:
        await integration.async_user_disconnect()

    manager = entry.runtime_data
    manager.standby.configure(enabled=False)
    await connect_manager(manager)
    await drain()
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 20


async def test_refused_preset_edit_preserves_the_original_dim(manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_delay=0)
    await drain()
    assert manager.state.led_brightness == 10

    peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    manager.standby.configure(standby_brightness=0)
    await drain()
    peripheral.refused_writes.clear()
    await manager._read_fields(SETTINGS_READS)
    assert manager.state.led_brightness == 10

    manager.standby.configure(enabled=False)
    await drain()
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 20


@pytest.mark.parametrize("override", [0, 65])
async def test_restore_waits_for_valid_brightness(hass, manager, peripheral, override):
    await dim_display(hass, manager, peripheral)
    await manager.async_user_disconnect()
    manager.standby.configure(enabled=False)
    peripheral.values[UUID_LED_BRIGHTNESS] = override.to_bytes(2, "little")
    fail_brightness_reads(peripheral)
    await connect_manager(manager)
    await drain()
    assert manager.state.led_brightness is None
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == override

    peripheral.read_gatt_char.side_effect = peripheral.read
    await manager._read_fields(SETTINGS_READS)
    await drain()
    expected = 20 if override == 0 else override
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == expected


async def test_disconnect_immediately_after_disabling_standby(hass, manager, peripheral):
    await dim_display(hass, manager, peripheral)
    manager.standby.configure(enabled=False)
    await manager.async_user_disconnect()
    await connect_manager(manager)
    await drain()
    assert manager.state.led_brightness == 20
    assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 20


async def test_failed_disconnect_does_not_report_an_unsent_dim(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_delay=0)

    async def lose_pump_reply(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_OFF:
            report(peripheral, 0)
            raise BleakError("Pump reply lost")

    peripheral.write_gatt_char.side_effect = lose_pump_reply
    with pytest.raises(HomeAssistantError):
        await manager.async_user_disconnect()
    await drain()
    assert manager.connected
    if manager.standby.status == "Standby":
        assert int.from_bytes(peripheral.values[UUID_LED_BRIGHTNESS], "little") == 10
    else:
        assert manager.standby.error


async def test_no_dimming_if_brightness_cannot_be_confirmed(manager, peripheral):
    peripheral.properties[UUID_LED_BRIGHTNESS] = ["write-without-response"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, active_brightness=70, standby_delay=0)
    await drain()
    assert "brightness" in manager.standby.error
    assert not writes(peripheral)
    manager.standby.configure(enabled=False)
    await drain()
    assert not writes(peripheral)


async def test_unknown_outputs_do_not_dim(hass, manager, peripheral):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    assert standby.standby_at is None
    report(peripheral, 0)
    deadline = standby.standby_at
    peripheral.notification_callback(None, bytearray(1))
    assert standby.standby_at is None
    async_fire_time_changed(hass, deadline + timedelta(seconds=1))
    await drain()
    assert not writes(peripheral)


async def test_pending_dim_rechecks_activity_under_the_bluetooth_lock(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_delay=0)
    async with manager._io_lock:
        report(peripheral, 0)
        await drain()
        report(peripheral, PUMP_ENABLED_MASK)
    await drain()
    assert not writes(peripheral)
    assert manager.standby.status == "Active"


async def test_queued_dim_yields_to_stop_all(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_delay=0)
    async with manager._io_lock:
        report(peripheral, 0)
        await drain()
        stop = asyncio.create_task(manager.async_stop_outputs())
        await drain()
    await stop
    await drain()
    assert writes(peripheral) == [
        (UUID_HEAT_OFF, 0),
        (UUID_PUMP_OFF, 0),
        (UUID_LED_BRIGHTNESS, 10),
    ]
    assert manager.standby.status == "Standby"


@pytest.mark.parametrize("manual_override", [False, True])
async def test_disabling_during_a_dim_respects_later_brightness_changes(
    manager, peripheral, manual_override
):
    await connect_manager(manager)
    sent = asyncio.Event()
    release = asyncio.Event()

    async def delayed_reply(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        sent.set()
        await release.wait()

    peripheral.write_gatt_char.side_effect = delayed_reply
    standby = manager.standby
    standby.configure(enabled=True, standby_delay=0)
    report(peripheral, 0)
    manual = None
    try:
        await asyncio.wait_for(sent.wait(), timeout=2)
        assert standby.status != "Standby"
        standby.configure(enabled=False)
        if manual_override:
            manual = asyncio.create_task(manager.set_led_brightness(88))
            await drain()
    finally:
        release.set()
        if manual:
            await manual
        await drain()
    assert standby.status == "Disabled"
    expected = 88 if manual_override else 20
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 10), (UUID_LED_BRIGHTNESS, expected)]


async def test_failed_dim_does_not_loop_or_block_stop_all(manager, peripheral):
    await connect_manager(manager)
    peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    manager.standby.configure(enabled=True, standby_delay=0)
    report(peripheral, 0)
    await drain()
    assert manager.standby.error
    assert manager.standby.status != "Standby"
    report(peripheral, 0)
    await manager._read_temperature()
    await drain()
    await manager.async_stop_outputs()
    assert writes(peripheral) == [
        (UUID_LED_BRIGHTNESS, 10),
        (UUID_HEAT_OFF, 0),
        (UUID_PUMP_OFF, 0),
    ]


@pytest.mark.parametrize("cause", ["disconnect", "drop", "unload"])
async def test_pending_timer_does_not_follow_a_closed_connection(
    hass, manager, peripheral, cause, monkeypatch
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    deadline = manager.standby.standby_at
    if cause == "disconnect":
        await manager.async_user_disconnect()
    elif cause == "drop":
        monkeypatch.setattr(
            "custom_components.volcano_integration.bluetooth_coordinator.async_ble_device_from_address",
            lambda *args, **kwargs: None,
        )
        peripheral.drop()
    else:
        await manager.async_shutdown()
    async_fire_time_changed(hass, deadline + timedelta(seconds=1))
    await drain()
    assert manager.standby.standby_at is None
    assert all(uuid != UUID_LED_BRIGHTNESS for uuid, _ in writes(peripheral))
