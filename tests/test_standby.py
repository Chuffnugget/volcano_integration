"""Auto Standby controls the display while the Volcano manages its own shutoff."""

import asyncio
from datetime import timedelta

import pytest
from bleak import BleakError
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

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
from custom_components.volcano_integration.events import EVENT_TYPE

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


async def expire_countdown(hass, standby):
    assert standby.standby_at is not None
    async_fire_time_changed(hass, standby.standby_at + timedelta(seconds=1))
    await drain()


async def dim_display(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=0)
    await expire_countdown(hass, manager.standby)
    assert manager.standby.status == "Standby"
    assert peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2)


def fail_brightness_reads(peripheral, *, count=None):
    async def read(uuid):
        nonlocal count
        if uuid == UUID_LED_BRIGHTNESS and count != 0:
            if count is not None:
                count -= 1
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

    await expire_countdown(hass, standby)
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
    standby.configure(enabled=True, standby_delay=10)
    await expire_countdown(hass, standby)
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


@pytest.mark.parametrize("source", ["write_only", "invalid_read", "first_poll", "refused"])
async def test_first_target_while_dimmed(hass, manager, peripheral, source):
    if source == "write_only":
        peripheral.properties[UUID_HEATER_SETPOINT] = ["write"]
    else:
        peripheral.values[UUID_HEATER_SETPOINT] = b""
    await dim_display(hass, manager, peripheral)
    assert manager.state.target_temperature is None

    if source == "first_poll":
        peripheral.values[UUID_HEATER_SETPOINT] = (1900).to_bytes(2, "little")
        await manager._read_setpoint()
    elif source == "refused":
        peripheral.refused_writes.add(UUID_HEATER_SETPOINT)
        with pytest.raises(HomeAssistantError):
            await manager.set_heater_temperature(190)
    else:
        await manager.set_heater_temperature(190)
    await drain()

    wake = source in ("write_only", "invalid_read")
    assert manager.state.target_temperature == (None if source == "refused" else 190)
    assert manager.standby.status == ("Idle" if wake else "Standby")
    assert (manager.standby.standby_at is not None) == wake
    assert manager.state.led_brightness == (20 if wake else 0)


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


@pytest.mark.parametrize("activity", ["heat", "target", "delay"])
@pytest.mark.parametrize("misses", [1, 2])
async def test_missed_poll_while_awake_preserves_panel_edit(manager, peripheral, activity, misses):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    fail_brightness_reads(peripheral, count=misses)
    peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    await manager._read_fields(SETTINGS_READS)
    assert manager.state.led_brightness is None

    if activity == "heat":
        report(peripheral, HEATER_ENABLED_MASK)
    elif activity == "target":
        await manager.set_heater_temperature(193)
    else:
        manager.standby.configure(standby_delay=11)
    await drain()
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert all(uuid != UUID_LED_BRIGHTNESS for uuid, _ in writes(peripheral))
    assert manager.state.led_brightness == manager.standby.active_brightness == 65
    assert manager.standby.status == ("Active" if activity == "heat" else "Idle")


@pytest.mark.parametrize("panel", [0, 55])
async def test_conflicting_manual_brightness_reply(hass, manager, peripheral, panel):
    await dim_display(hass, manager, peripheral)

    async def override(characteristic, data, **kwargs):
        peripheral.values[UUID_LED_BRIGHTNESS] = panel.to_bytes(2, "little")

    peripheral.write_gatt_char.side_effect = override
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await manager.set_led_brightness(70)
    peripheral.write_gatt_char.side_effect = peripheral.write
    await manager._read_fields(SETTINGS_READS)
    await drain()
    # A refused write that left our dim intact must not become the normal level.
    assert manager.standby.status == ("Idle" if panel else "Standby")
    assert manager.standby.active_brightness == (panel or 20)
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert manager.state.led_brightness == (panel or 20)


@pytest.mark.parametrize(
    ("normal", "panel", "preset"), [(20, 0, 10), (20, 5, 10), (5, 65, 10), (20, 5, 0)]
)
async def test_panel_change_between_polls_takes_priority(
    hass, integration, peripheral, normal, panel, preset
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_LED_BRIGHTNESS] = normal.to_bytes(2, "little")
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True, standby_brightness=preset)
    events = async_capture_events(hass, EVENT_TYPE)
    peripheral.values[UUID_LED_BRIGHTNESS] = panel.to_bytes(2, "little")
    await expire_countdown(hass, standby)
    assert not writes(peripheral)
    assert integration.state.led_brightness == panel
    assert standby.active_brightness == panel
    assert standby.standby_brightness == preset
    assert standby.status == "Idle"
    assert "idle_mode_triggered" not in [event.data["type"] for event in events]
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert not writes(peripheral)


@pytest.mark.parametrize("wake", ["heat", "target", "disable", "wake_display", "reconnect"])
async def test_wake_preserves_a_new_panel_level(hass, manager, peripheral, wake):
    await dim_display(hass, manager, peripheral)
    if wake == "reconnect":
        await manager.async_user_disconnect()
    peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    if wake == "heat":
        report(peripheral, HEATER_ENABLED_MASK)
    elif wake == "target":
        await manager.set_heater_temperature(187)
    elif wake == "disable":
        manager.standby.configure(enabled=False)
    elif wake == "reconnect":
        await connect_manager(manager)
    else:
        await manager.standby.async_display_action("wake_display")
    await drain()
    assert [level for uuid, level in writes(peripheral) if uuid == UUID_LED_BRIGHTNESS] == [0]
    assert manager.state.led_brightness == 65
    if wake != "disable":
        assert manager.standby.active_brightness == 65


async def test_wake_after_manual_write_loses_confirmation(hass, manager, peripheral):
    await dim_display(hass, manager, peripheral)
    fail_brightness_reads(peripheral)
    with pytest.raises(HomeAssistantError):
        await manager.set_led_brightness(65)
    peripheral.read_gatt_char.side_effect = peripheral.read
    report(peripheral, PUMP_ENABLED_MASK)
    await drain()
    assert manager.standby.active_brightness == 65
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 0), (UUID_LED_BRIGHTNESS, 65)]


async def test_failed_wake_check_still_restores_a_dark_display(hass, manager, peripheral):
    await dim_display(hass, manager, peripheral)
    fail_brightness_reads(peripheral, count=1)
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert manager.state.led_brightness == 20
    assert manager.standby.status == "Active"
    assert not manager.standby.error


async def test_standby_picks_up_brightness_before_full_poll(manager, peripheral, monkeypatch):
    module = "custom_components.volcano_integration.bluetooth_coordinator"
    monkeypatch.setattr(f"{module}.TEMP_POLL_INTERVAL", 0.01)
    monkeypatch.setattr(f"{module}.BRIGHTNESS_POLL_INTERVAL", 0.02)
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    peripheral.read_gatt_char.reset_mock()
    peripheral.values[UUID_LED_BRIGHTNESS] = (42).to_bytes(2, "little")
    async with asyncio.timeout(2):
        while manager.standby.active_brightness != 42:
            await manager._changed.wait()
    fields = {uuid for uuid, _, _ in SETTINGS_READS}
    reads = {call.args[0] for call in peripheral.read_gatt_char.await_args_list}
    assert fields & reads == {UUID_LED_BRIGHTNESS}
    assert not writes(peripheral)


async def test_late_first_read_protects_a_dark_display(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_LED_BRIGHTNESS] = bytes(2)
    fail_brightness_reads(peripheral)
    await connect_manager(manager)
    assert manager.state.led_brightness is None
    peripheral.read_gatt_char.side_effect = peripheral.read
    # The first good reading arrives after the idle deadline, before any write.
    async with manager._io_lock:
        manager.standby.configure(enabled=True, standby_delay=10, active_brightness=50)
        await expire_countdown(hass, manager.standby)
    await drain()
    assert not writes(peripheral)
    assert manager.state.led_brightness == 0


@pytest.mark.parametrize("recovered", [10, 20])
async def test_failed_check_resumes_on_the_next_valid_read(hass, manager, peripheral, recovered):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    fail_brightness_reads(peripheral)
    await expire_countdown(hass, standby)
    assert not writes(peripheral)
    assert standby.error
    assert standby.status != "Standby"
    peripheral.read_gatt_char.side_effect = peripheral.read
    peripheral.values[UUID_LED_BRIGHTNESS] = recovered.to_bytes(2, "little")
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert standby.active_brightness == recovered
    assert standby.error is None
    assert standby.status == "Idle"
    deadline = standby.standby_at
    assert deadline is not None
    await manager._read_fields(SETTINGS_READS)
    assert standby.standby_at == deadline
    assert not writes(peripheral)
    await expire_countdown(hass, standby)
    assert standby.status == "Standby"
    assert manager.state.led_brightness == 10


@pytest.mark.parametrize("accepted", [True, False])
async def test_brightness_poll_after_unconfirmed_dim(hass, manager, peripheral, accepted):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    if accepted:

        async def lose_readback(characteristic, data, **kwargs):
            await peripheral.write(characteristic, data, **kwargs)
            fail_brightness_reads(peripheral)

        peripheral.write_gatt_char.side_effect = lose_readback
    else:
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    await expire_countdown(hass, standby)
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


@pytest.mark.parametrize("change", ["dim", "edit", "wake", "early_heat"])
@pytest.mark.parametrize("panel_edit", [False, True])
async def test_standby_conflicting_readback(hass, integration, peripheral, change, panel_edit):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    if change in ("edit", "wake"):
        await expire_countdown(hass, standby)
    events = async_capture_events(hass, EVENT_TYPE)
    peripheral.write_gatt_char.reset_mock()

    previous = peripheral.values[UUID_LED_BRIGHTNESS]

    async def stale_read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            peripheral.read_gatt_char.side_effect = peripheral.read
            return previous
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        # The first reply either predates the write or includes a panel edit.
        if panel_edit:
            peripheral.values[UUID_LED_BRIGHTNESS] = (55).to_bytes(2, "little")
        else:
            peripheral.read_gatt_char.side_effect = stale_read

    peripheral.write_gatt_char.side_effect = write
    if change in ("dim", "early_heat"):
        await expire_countdown(hass, standby)
    elif change == "edit":
        standby.configure(standby_brightness=0)
    else:
        report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert standby.error
    peripheral.write_gatt_char.side_effect = peripheral.write
    if change == "early_heat":
        report(peripheral, HEATER_ENABLED_MASK)
        await drain()
    for _ in range(2):
        await integration._read_fields(SETTINGS_READS)
        await drain()
    assert standby.error is None
    expected = 55 if panel_edit else 20
    assert standby.active_brightness == expected
    if change in ("wake", "early_heat"):
        assert standby.status == "Active"
    else:
        assert standby.status == ("Idle" if panel_edit else "Standby")
    dimmed = [event for event in events if event.data["type"] == "idle_mode_triggered"]
    assert len(dimmed) == int(change == "dim" and not panel_edit)
    restored = change == "early_heat" and not panel_edit
    assert peripheral.write_gatt_char.await_count == (2 if restored else 1)
    report(peripheral, 0 if change == "wake" else HEATER_ENABLED_MASK)
    await drain()
    assert integration.state.led_brightness == expected
    assert peripheral.values[UUID_LED_BRIGHTNESS] == expected.to_bytes(2, "little")


async def test_manual_brightness_survives_dimming_and_reload(hass, integration, entry, peripheral):
    await connect_manager(integration)
    integration.standby.configure(enabled=True, standby_delay=10)
    await integration.set_led_brightness(83)
    report(peripheral, 0)
    await expire_countdown(hass, integration.standby)
    assert integration.state.led_brightness == 10

    assert await hass.config_entries.async_reload(entry.entry_id)
    manager = await connect_manager(entry.runtime_data)
    await drain()
    assert manager.standby.active_brightness == 83
    assert manager.standby.standby_delay == 10
    assert manager.standby.status == "Idle"
    assert manager.state.led_brightness == 83
    await expire_countdown(hass, manager.standby)
    assert manager.standby.status == "Standby"
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, n) for n in (83, 10, 83, 10, 83)]


@pytest.mark.parametrize("cause", ["disconnect", "drop", "reload"])
@pytest.mark.parametrize("missed_read", [False, True])
async def test_offline_panel_edit_survives_without_a_dim_write(
    hass, integration, entry, peripheral, cause, missed_read
):
    # The normal level is already below the dim preset, so no LED write is needed.
    peripheral.values[UUID_LED_BRIGHTNESS] = (5).to_bytes(2, "little")
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    if cause == "disconnect":
        await integration.async_user_disconnect()
    elif cause == "reload":
        assert await hass.config_entries.async_reload(entry.entry_id)
    else:
        peripheral.drop()
        await drain()

    peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    if missed_read:
        fail_brightness_reads(peripheral)
    manager = await connect_manager(entry.runtime_data)
    await drain()
    if missed_read:
        peripheral.read_gatt_char.side_effect = peripheral.read
        await manager._read_fields(SETTINGS_READS)
        await drain()
    assert manager.standby.active_brightness == manager.state.led_brightness == 65
    assert all(uuid != UUID_LED_BRIGHTNESS for uuid, _ in writes(peripheral))


@pytest.mark.parametrize("panel_recovers", [True, False])
async def test_idle_reconnect_checks_for_a_panel_edit_before_restoring(
    manager, peripheral, panel_recovers
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_brightness=0)
    await manager.async_user_disconnect()
    assert peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2)

    if panel_recovers:
        peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    # Both the initial read and the wake check fail. If the retry also fails,
    # restore the saved level rather than leaving the panel dark.
    fail_brightness_reads(peripheral, count=2 if panel_recovers else 3)
    peripheral.write_gatt_char.reset_mock()
    await connect_manager(manager)
    await drain()
    expected = 65 if panel_recovers else 20
    assert manager.state.led_brightness == manager.standby.active_brightness == expected
    assert writes(peripheral) == ([] if panel_recovers else [(UUID_LED_BRIGHTNESS, 20)])


@pytest.mark.parametrize(("cause", "normal"), [("drop", 60), ("disconnect", 5)])
async def test_write_only_display_recovers_without_a_prior_dim(manager, peripheral, cause, normal):
    peripheral.properties[UUID_LED_BRIGHTNESS] = ["write"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True, active_brightness=normal)
    await drain()
    if cause == "drop":
        peripheral.drop()
        await drain()
    else:
        # At 5% the panel is already below the default 10% dim preset.
        await manager.async_user_disconnect()

    peripheral.write_gatt_char.reset_mock()
    await connect_manager(manager)
    await drain()
    await manager.standby.async_display_action("wake_display")
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, normal)]
    assert manager.state.led_brightness == normal


@pytest.mark.parametrize("refused", [False, True])
async def test_disable_offline_restores_write_only_display_once(
    hass, integration, entry, peripheral, refused
):
    peripheral.properties[UUID_LED_BRIGHTNESS] = ["write"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True, active_brightness=70, standby_brightness=0)
    await drain()
    await integration.async_user_disconnect()
    assert peripheral.values[UUID_LED_BRIGHTNESS] == bytes(2)
    integration.standby.configure(enabled=False)
    assert await hass.config_entries.async_reload(entry.entry_id)

    peripheral.write_gatt_char.reset_mock()
    if refused:
        peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    manager = await connect_manager(entry.runtime_data)
    await drain()
    report(peripheral, HEATER_ENABLED_MASK)
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 70)]
    assert peripheral.write_gatt_char.await_args.kwargs["response"] is True
    assert bool(manager.standby.error) == refused
    assert ("restore_from" in entry.options["auto_standby"]) == refused
    assert manager.state.led_brightness == (None if refused else 70)


@pytest.mark.parametrize("missed_read", [False, True])
@pytest.mark.parametrize("initial", [5, 20])
async def test_normal_preset_edited_offline_survives_reload(
    hass, integration, entry, peripheral, initial, missed_read
):
    peripheral.values[UUID_LED_BRIGHTNESS] = initial.to_bytes(2, "little")
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    await integration.async_user_disconnect()
    peripheral.values[UUID_LED_BRIGHTNESS] = (65).to_bytes(2, "little")
    integration.standby.configure(active_brightness=80)
    assert await hass.config_entries.async_reload(entry.entry_id)
    if missed_read:
        fail_brightness_reads(peripheral, count=1)
    peripheral.write_gatt_char.reset_mock()
    manager = await connect_manager(entry.runtime_data)
    await drain()
    assert manager.standby.active_brightness == manager.state.led_brightness == 80
    peripheral.values[UUID_LED_BRIGHTNESS] = (45).to_bytes(2, "little")
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert manager.standby.active_brightness == manager.state.led_brightness == 45
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 80)]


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
    integration.standby.configure(enabled=True, standby_brightness=0)
    try:
        await expire_countdown(hass, integration.standby)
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


async def test_failed_preset_check_recovers_without_waking(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    await expire_countdown(hass, standby)
    fail_brightness_reads(peripheral)
    standby.configure(standby_brightness=5)
    await drain()
    assert standby.error
    peripheral.read_gatt_char.side_effect = peripheral.read
    await manager._read_fields(SETTINGS_READS)
    await drain()
    assert standby.status == "Standby"
    assert standby.error is None
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 10), (UUID_LED_BRIGHTNESS, 5)]


@pytest.mark.parametrize("manual", [False, True])
async def test_disable_after_no_change_needed(hass, manager, peripheral, manual):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_LED_BRIGHTNESS] = (10).to_bytes(2, "little")
    await connect_manager(manager)
    standby = manager.standby
    standby.configure(enabled=True)
    await expire_countdown(hass, standby)
    standby.configure(active_brightness=60)
    await drain()
    assert standby.status == "Standby"
    assert not writes(peripheral)
    if manual:
        peripheral.values[UUID_LED_BRIGHTNESS] = (37).to_bytes(2, "little")
    standby.configure(enabled=False)
    await drain()
    assert manager.state.led_brightness == (37 if manual else 60)
    assert writes(peripheral) == ([] if manual else [(UUID_LED_BRIGHTNESS, 60)])


async def test_refused_preset_edit_preserves_the_original_dim(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    await expire_countdown(hass, manager.standby)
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


async def test_failed_disconnect_does_not_report_an_unsent_dim(hass, manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True, standby_delay=10)

    async def lose_pump_reply(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_OFF:
            report(peripheral, 0)
            await expire_countdown(hass, manager.standby)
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
    manager.standby.configure(enabled=True, active_brightness=70)
    await drain()
    assert manager.standby.standby_at is None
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


async def test_countdown_expiring_before_wake_keeps_dark_screen(hass, manager, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_LED_BRIGHTNESS] = bytes(2)
    await connect_manager(manager)
    async with manager._io_lock:
        manager.standby.configure(enabled=True, active_brightness=70, standby_delay=10)
        await expire_countdown(hass, manager.standby)
    await drain()
    assert manager.standby.status == "Standby"
    assert manager.state.led_brightness == 0
    assert not writes(peripheral)
    report(peripheral, HEATER_ENABLED_MASK)
    await drain()
    assert writes(peripheral) == [(UUID_LED_BRIGHTNESS, 70)]


async def test_pending_dim_rechecks_activity_under_the_bluetooth_lock(hass, manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    async with manager._io_lock:
        report(peripheral, 0)
        await expire_countdown(hass, manager.standby)
        assert manager.standby.pending == 10
        report(peripheral, PUMP_ENABLED_MASK)
    await drain()
    assert not writes(peripheral)
    assert manager.standby.status == "Active"


async def test_queued_dim_yields_to_stop_all(hass, manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    async with manager._io_lock:
        report(peripheral, 0)
        await expire_countdown(hass, manager.standby)
        assert manager.standby.pending == 10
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
    hass, manager, peripheral, manual_override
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
    standby.configure(enabled=True)
    report(peripheral, 0)
    manual = None
    try:
        await expire_countdown(hass, standby)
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


async def test_failed_dim_does_not_loop_or_block_stop_all(hass, manager, peripheral):
    await connect_manager(manager)
    peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    manager.standby.configure(enabled=True)
    report(peripheral, 0)
    await expire_countdown(hass, manager.standby)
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
    before = writes(peripheral)
    assert [n for uuid, n in before if uuid == UUID_LED_BRIGHTNESS] == (
        [10] if cause == "disconnect" else []
    )
    async_fire_time_changed(hass, deadline + timedelta(seconds=1))
    await drain()
    assert manager.standby.standby_at is None
    assert writes(peripheral) == before
