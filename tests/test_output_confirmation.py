"""Confirm outputs after delayed or missing Bluetooth status reports."""

import asyncio

import pytest
from bleak import BleakError
from bleak.exc import BleakCharacteristicNotFoundError
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.volcano_integration import bluetooth_coordinator as bt
from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_HEAT_ON,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
    UUID_TEMP,
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain
from .test_standby import report as report_status
from .test_standby_entities import entity_id


def stall_first_status_read(peripheral, command, release=None):
    """Let the command reach the device, then stall its first status read."""
    started = asyncio.Event()
    release = release or asyncio.Event()

    async def read(uuid):
        if (
            uuid == UUID_PUMP_NOTIFICATIONS
            and command in peripheral.values
            and not started.is_set()
        ):
            started.set()
            await release.wait()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    return started


def assert_stopped_and_connected(integration, peripheral):
    writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
    assert writes[-2:] == [UUID_HEAT_OFF, UUID_PUMP_OFF]
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert integration.state.heat_state is integration.state.pump_state is False
    assert integration.connected
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("disconnect", [False, True])
@pytest.mark.parametrize("stall_write", [False, True])
async def test_shutdown_preempts_readback_and_pending_commands_but_never_a_write(
    manager, peripheral, monkeypatch, disconnect, stall_write
):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.05)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    await connect_manager(manager)
    started, release, read_cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_LED_BRIGHTNESS and stall_write:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            started.set()
            try:
                await asyncio.Future()
            finally:
                read_cancelled.set()
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    setting = asyncio.create_task(manager.set_led_brightness(50))
    await asyncio.wait_for(started.wait(), 1)
    queued = asyncio.create_task(manager.set_auto_shutoff_setting(90))
    start = asyncio.create_task(manager.write_gatt_command(UUID_PUMP_ON, b"\x01"))
    await drain()
    stop = asyncio.create_task(
        manager.async_user_disconnect() if disconnect else manager.async_stop_outputs()
    )
    try:
        if stall_write:
            # The read grace period must expire without preempting an in-flight write.
            done, _ = await asyncio.wait(
                (setting, stop), timeout=2 * bt.OFF_READ_GRACE, return_when=asyncio.FIRST_COMPLETED
            )
            assert not done
            peripheral.write_gatt_char.assert_awaited_once()
            release.set()
        await asyncio.wait_for(stop, 1)
        with pytest.raises(HomeAssistantError, match="could not confirm"):
            await setting
        for task in (queued, start):
            with pytest.raises(HomeAssistantError, match="superseded"):
                await task
        assert read_cancelled.is_set()
        assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
            UUID_LED_BRIGHTNESS,
            UUID_HEAT_OFF,
            UUID_PUMP_OFF,
        ]
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
        assert manager.connected != disconnect
        if not disconnect:
            assert manager.state.led_brightness is None
            await manager.set_auto_shutoff_setting(120)
            assert manager.state.auto_shut_off_setting == 120
    finally:
        release.set()
        for task in (setting, queued, start, stop):
            task.cancel()
        await asyncio.gather(setting, queued, start, stop, return_exceptions=True)


@pytest.mark.parametrize("notify_only", [False, True])
async def test_stop_all_preempts_an_unconfirmed_individual_off(
    manager, peripheral, monkeypatch, notify_only
):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.05)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    if notify_only:
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    stalled = asyncio.Event()

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS and not stalled.is_set():
            stalled.set()
            await asyncio.Future()
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if notify_only and characteristic.uuid == UUID_PUMP_OFF:
            if not stalled.is_set():
                stalled.set()
            else:
                peripheral.notification_callback(None, bytes(2))

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    off = asyncio.create_task(manager.write_gatt_command(UUID_PUMP_OFF, b"\x00"))
    try:
        await asyncio.wait_for(stalled.wait(), 1)
        await asyncio.wait_for(manager.async_stop_outputs(), 1)
        # Stop all's fresh report also confirms the earlier pump OFF.
        await asyncio.wait_for(off, 1)
        assert_stopped_and_connected(manager, peripheral)
    finally:
        off.cancel()
        await asyncio.gather(off, return_exceptions=True)


@pytest.mark.parametrize("second", [UUID_HEAT_OFF, UUID_PUMP_OFF])
async def test_overlapping_off_actions_share_fresh_status(manager, peripheral, monkeypatch, second):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.04)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    await connect_manager(manager)
    reading, second_read, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            if not reading.is_set():
                reading.set()
                await asyncio.Future()
            second_read.set()
            await release.wait()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    first = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_OFF))
    await asyncio.wait_for(reading.wait(), 1)
    other = asyncio.create_task(manager.write_gatt_command(second))
    try:
        await asyncio.wait_for(second_read.wait(), 1)
        assert not first.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(first, other), 1)
        assert manager.state.heat_state is False
        assert manager.state.pump_state == (second == UUID_HEAT_OFF)
        assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
            UUID_HEAT_OFF,
            second,
        ]
    finally:
        release.set()
        for task in (first, other):
            task.cancel()
        await asyncio.gather(first, other, return_exceptions=True)


@pytest.mark.parametrize("outcome", ["on", "restart", "drop", "cancel"])
async def test_preempted_off_requires_its_own_confirmation(
    manager, peripheral, monkeypatch, outcome
):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.03)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.35)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    notify = peripheral.notification_callback
    heat = HEATER_ENABLED_MASK.to_bytes(2, "little")
    notify(None, (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(2, "little"))
    first = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_OFF))
    try:
        await drain()
        assert UUID_HEAT_OFF in peripheral.values

        async def write(characteristic, data, **kwargs):
            await peripheral.write(characteristic, data, **kwargs)
            notify(None, heat)  # Only the pump is confirmed OFF.

        peripheral.write_gatt_char.side_effect = write
        await asyncio.wait_for(manager.write_gatt_command(UUID_PUMP_OFF), 1)
        assert not first.done()
        if outcome == "restart":
            await manager.write_gatt_command(UUID_HEAT_ON)
            notify(None, bytes(2))  # This later OFF cannot confirm the earlier command.
        elif outcome == "drop":
            peripheral.drop()
            notify(None, bytes(2))
        elif outcome == "cancel":
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            notify(None, bytes(2))
            return
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await asyncio.wait_for(first, 1)
    finally:
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)


@pytest.mark.parametrize(
    "action,expected",
    [
        ("stop_all", [UUID_HEAT_OFF, UUID_PUMP_OFF]),
        ("disconnect", [UUID_HEAT_OFF, UUID_PUMP_OFF]),
        ("heat_off", [UUID_HEAT_OFF]),
        ("pump_off", [UUID_PUMP_OFF]),
    ],
)
async def test_off_interrupts_stalled_settings_poll(
    hass, integration, peripheral, monkeypatch, action, expected
):
    """One blocked setting must not delay OFF for the entire refresh."""
    monkeypatch.setattr(bt, "SETTINGS_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.03)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    await connect_manager(integration)
    settings = {uuid for uuid, _, _ in bt.SETTINGS_READS}
    stalled = asyncio.Event()
    cancelled = asyncio.Event()
    resumed = asyncio.Event()
    reads = []

    async def read(uuid):
        if uuid in settings:
            if UUID_HEAT_OFF in peripheral.values or UUID_PUMP_OFF in peripheral.values:
                resumed.set()
            else:
                reads.append(uuid)
                stalled.set()
                try:
                    await asyncio.Future()
                finally:
                    cancelled.set()
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        assert cancelled.is_set()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    await asyncio.wait_for(stalled.wait(), 2)
    async with asyncio.timeout(2):
        await hass.services.async_call(DOMAIN, action, {}, blocking=True)
        assert reads == [bt.SETTINGS_READS[0][0]]
        writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
        assert writes == expected
        if action == "disconnect":
            assert not integration.connected
        else:
            await resumed.wait()
            assert integration.connected
            peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("via_button", [False, True])
@pytest.mark.parametrize("initial", [HEATER_ENABLED_MASK, PUMP_ENABLED_MASK])
@pytest.mark.parametrize(
    "service,mask", [("heat_on", HEATER_ENABLED_MASK), ("pump_on", PUMP_ENABLED_MASK)]
)
async def test_panel_off_supersedes_only_its_own_queued_start(
    hass, integration, peripheral, via_button, initial, service, mask
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = initial.to_bytes(2, "little")
    await connect_manager(integration)
    if via_button:
        button = entity_id(hass, integration, "button", f"{service}_button")
        call = hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    else:
        call = hass.services.async_call(DOMAIN, service, {}, blocking=True)

    # The panel notification arrives while another command holds the Bluetooth lock.
    async with integration._io_lock:
        start = asyncio.create_task(call)
        await drain()
        assert not start.done()
        report_status(peripheral, 0)

    if initial == mask:
        with pytest.raises(HomeAssistantError):
            await start
        peripheral.write_gatt_char.assert_not_awaited()
    else:
        # The same report repeats the idle bit for the other output.
        await start
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == mask.to_bytes(2, "little")


@pytest.mark.parametrize(
    "service,on,off,mask",
    [
        ("heat_on", UUID_HEAT_ON, UUID_HEAT_OFF, HEATER_ENABLED_MASK),
        ("pump_on", UUID_PUMP_ON, UUID_PUMP_OFF, PUMP_ENABLED_MASK),
    ],
)
async def test_panel_off_supersedes_repeat_during_first_start_confirmation(
    hass, integration, peripheral, monkeypatch, service, on, off, mask
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.25)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    release = asyncio.Event()
    reading = stall_first_status_read(peripheral, on, release)
    first = asyncio.create_task(hass.services.async_call(DOMAIN, service, {}, blocking=True))
    await asyncio.wait_for(reading.wait(), 1)
    report_status(peripheral, mask)
    repeat = asyncio.create_task(hass.services.async_call(DOMAIN, service, {}, blocking=True))
    await drain()
    assert not repeat.done()
    report_status(peripheral, 0)
    release.set()

    # The first start still needs its rollback, but the second must never reach BLE.
    async with asyncio.timeout(2):
        results = await asyncio.gather(first, repeat, return_exceptions=True)
    assert all(isinstance(result, HomeAssistantError) for result in results)
    assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [on, off]


@pytest.mark.parametrize(
    "on,off,mask",
    [
        (UUID_HEAT_ON, UUID_HEAT_OFF, HEATER_ENABLED_MASK),
        (UUID_PUMP_ON, UUID_PUMP_OFF, PUMP_ENABLED_MASK),
    ],
)
@pytest.mark.parametrize("report", ["old", "fresh", "contradicted", "cancel"])
async def test_start_confirmation_uses_only_current_evidence(
    manager, peripheral, monkeypatch, on, off, mask, report
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.18)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.properties[on] = ["write-without-response"]
    await connect_manager(manager)
    active = mask.to_bytes(2, "little")
    reported = asyncio.Event()
    if report == "old":
        # The physical panel turned the output off after this report.
        peripheral.notification_callback(None, active)

    async def write(characteristic, data, **kwargs):
        if report != "old" or characteristic.uuid != on:
            await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            if report == "old":
                raise BleakError("Status busy")
            peripheral.notification_callback(None, active)
            reported.set()
            if report == "contradicted":
                peripheral.notification_callback(None, bytes(2))
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    task = asyncio.create_task(manager.write_gatt_command(on, b"\x01"))
    async with asyncio.timeout(2):
        if report == "cancel":
            await reported.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif report == "fresh":
            await task
        else:
            with pytest.raises(HomeAssistantError, match="did not confirm"):
                await task
    writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
    assert writes == ([on] if report == "fresh" else [on, off])
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == (active if report == "fresh" else bytes(2))
    assert manager.connected


@pytest.mark.parametrize(
    "on,mask", [(UUID_HEAT_ON, HEATER_ENABLED_MASK), (UUID_PUMP_ON, PUMP_ENABLED_MASK)]
)
@pytest.mark.parametrize("lost_reply", [True, False])
async def test_unconfirmed_start_leaves_panel_restart_alone(
    manager, peripheral, on, mask, lost_reply
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == on:
            for status in (mask, 0, mask):
                report_status(peripheral, status)
            if lost_reply:
                raise BleakError("Reply lost")

    peripheral.write_gatt_char.side_effect = write
    with pytest.raises(HomeAssistantError, match="Could not confirm|stopped before confirmation"):
        await manager.write_gatt_command(on, b"\x01")
    peripheral.write_gatt_char.assert_awaited_once()
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == mask.to_bytes(2, "little")


@pytest.mark.parametrize("failure", ["busy", "lost_reply", "poll", "malformed", "missing", "eof"])
async def test_readme_session_stops_after_confirmed_heat(
    hass, integration, peripheral, monkeypatch, workflow, failure
):
    """Exercise the real script's cleanup after a failure later in the session."""
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.15)
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.03)
    assert await async_setup_component(hass, "trace", {})
    assert await async_setup_component(hass, "script", {"script": {"session": workflow}})
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    failed = False

    async def write(characteristic, data, **kwargs):
        nonlocal failed
        if characteristic.uuid == UUID_HEATER_SETPOINT and integration.state.heat_state:
            if failure == "busy":
                failed = True
                raise BleakError("GATT busy")
            if failure == "lost_reply":
                failed = True
                await peripheral.write(characteristic, data, **kwargs)
                await asyncio.Future()
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        nonlocal failed
        if uuid == UUID_TEMP and integration.state.heat_state and not failed:
            failed = True
            if failure == "malformed":
                return b""
            if failure == "missing":
                raise BleakCharacteristicNotFoundError(uuid)
            if failure == "eof":
                raise EOFError
            raise BleakError("Temperature read failed")
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    async with asyncio.timeout(3):
        await hass.services.async_call("script", "session", {}, blocking=True)
    assert failed and UUID_HEAT_ON in peripheral.values
    assert UUID_PUMP_ON not in peripheral.values
    assert_stopped_and_connected(integration, peripheral)
    async with asyncio.timeout(1):
        while integration.state.current_temperature is None:
            await integration._changed.wait()
    assert integration.state.current_temperature == 170


@pytest.mark.parametrize("service,off", [("heat_on", UUID_HEAT_OFF), ("pump_on", UUID_PUMP_OFF)])
@pytest.mark.parametrize("properties", [None, ["read"]])
async def test_service_requires_working_off_command(
    hass, integration, peripheral, service, off, properties
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.properties[off] = properties
    await connect_manager(integration)
    with pytest.raises(HomeAssistantError, match="off command"):
        await hass.services.async_call(DOMAIN, service, {}, blocking=True)
    peripheral.write_gatt_char.assert_not_awaited()
    assert integration.connected
    assert not integration._use_services_cache
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)


@pytest.mark.parametrize("failure", ["startup", "malformed", "off_reply", "off_read"])
async def test_subscribed_outputs_recover_without_another_notification(
    manager, peripheral, monkeypatch, failure
):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.12)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            if failure == "malformed":
                return b"\x00"
            if failure == "startup" or (
                failure == "off_read" and UUID_HEAT_OFF in peripheral.values
            ):
                raise BleakError("Status unavailable")
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if failure == "off_reply" and characteristic.uuid == UUID_HEAT_OFF:
            raise BleakError("No write response")

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    await connect_manager(manager)
    if failure.startswith("off"):
        with pytest.raises(HomeAssistantError):
            await manager.async_stop_outputs()
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert manager.state.heat_state is manager.state.pump_state is None
    peripheral.read_gatt_char.side_effect = peripheral.read
    async with asyncio.timeout(1):
        while manager.state.heat_state is None:
            await manager._changed.wait()
    assert manager.state.heat_state is manager.state.pump_state is (not failure.startswith("off"))
    assert not manager._refresh_status
    assert manager.connected
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("stalled", [True, False])
async def test_readable_status_does_not_reuse_off_from_before_panel_change(
    manager, peripheral, monkeypatch, stalled
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.1)
    await connect_manager(manager)
    peripheral.notification_callback(None, bytes(2))
    # A panel change was missed, and the device ignores both OFF commands.
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")

    async def ignore_write(*args, **kwargs):
        pass

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            if stalled:
                await asyncio.Future()
            raise BleakError("Busy")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = ignore_write
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await manager.async_user_disconnect()
    assert manager.connected and manager.state.heat_state is None
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize("disconnect", [False, True])
@pytest.mark.parametrize("fresh", [False, True])
async def test_each_off_write_needs_its_own_evidence(
    manager, peripheral, monkeypatch, disconnect, fresh
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.1)
    await connect_manager(manager)

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            await peripheral.write(characteristic, data, **kwargs)
            report_status(peripheral, 0)
            # The panel starts air silently between the two writes.
            peripheral.values[UUID_PUMP_NOTIFICATIONS] = PUMP_ENABLED_MASK.to_bytes(2, "little")
        elif fresh:
            await peripheral.write(characteristic, data, **kwargs)
            report_status(peripheral, 0)
        # Otherwise pump OFF is acknowledged but ignored.

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = BleakError("Read failed")
    stop = manager.async_user_disconnect if disconnect else manager.async_stop_outputs
    if fresh:
        await stop()
        assert manager.connected is not disconnect
    else:
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await stop()
        assert manager.connected
        assert manager.state.pump_state is None


@pytest.mark.parametrize("still_on", [True, False])
async def test_shutdown_preserves_notification_received_during_stalled_read(
    manager, peripheral, monkeypatch, still_on
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.1)
    await connect_manager(manager)
    status = HEATER_ENABLED_MASK if still_on else 0

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS:
            peripheral.notification_callback(None, status.to_bytes(2, "little"))
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    if still_on:
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await manager.async_stop_outputs()
    else:
        await manager.async_stop_outputs()
    assert manager.state.heat_state is still_on
    assert manager.state.pump_state is False
    assert manager.connected


@pytest.mark.parametrize("on,off", [(UUID_HEAT_ON, UUID_HEAT_OFF), (UUID_PUMP_ON, UUID_PUMP_OFF)])
async def test_poll_errors_cannot_prevent_rollback_of_pending_start(
    manager, peripheral, monkeypatch, on, off
):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.3)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    failures = 0

    async def read(uuid):
        nonlocal failures
        if uuid == UUID_TEMP and on in peripheral.values:
            failures += 1
            raise BleakError("Temperature unavailable")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await manager.write_gatt_command(on, b"\x01")
    assert failures >= bt.MAX_FAILED_POLLS
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [on, off]
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)


@pytest.mark.parametrize("status", ["readable", "notify_only", "busy"])
async def test_repeated_temperature_errors_keep_active_outputs_controllable(
    manager, peripheral, monkeypatch, status
):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    notify_only = status == "notify_only"
    if notify_only:
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    if notify_only:
        peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])
    assert manager.state.heat_state

    async def read(uuid):
        if uuid == UUID_TEMP or (status == "busy" and uuid == UUID_PUMP_NOTIFICATIONS):
            raise BleakError("Reading unavailable")
        return await peripheral.read(uuid)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if notify_only:
            peripheral.notification_callback(None, peripheral.values[UUID_PUMP_NOTIFICATIONS])

    peripheral.read_gatt_char.side_effect = read
    peripheral.write_gatt_char.side_effect = write
    start = manager._temperature_sequence
    async with asyncio.timeout(2):
        while manager._temperature_sequence - start <= bt.MAX_FAILED_POLLS:
            await manager._changed.wait()
        assert manager.state.current_temperature is None
        peripheral.read_gatt_char.side_effect = peripheral.read
        await manager.async_stop_outputs()
    assert manager.state.heat_state is manager.state.pump_state is False
    peripheral.disconnect.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "command", "rollback", "other_output"),
    [
        ("heat_on", UUID_HEAT_ON, UUID_HEAT_OFF, PUMP_ENABLED_MASK),
        ("pump_on", UUID_PUMP_ON, UUID_PUMP_OFF, HEATER_ENABLED_MASK),
    ],
)
@pytest.mark.parametrize("queue_stop", [False, True])
async def test_on_confirmation_timeout_preserves_connection_for_shutdown(
    hass, integration, peripheral, monkeypatch, service, command, rollback, other_output, queue_stop
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.12)
    initial = other_output.to_bytes(2, "little")
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = initial
    await connect_manager(integration)
    started = stall_first_status_read(peripheral, command)

    async def turn_on():
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(DOMAIN, service, {}, blocking=True)

    async def stop():
        await started.wait()
        await hass.services.async_call(DOMAIN, "stop_all", {}, blocking=True)

    async with asyncio.timeout(2):
        if queue_stop:
            await asyncio.gather(turn_on(), stop())
            assert_stopped_and_connected(integration, peripheral)
        else:
            await turn_on()
            assert started.is_set()
            assert integration.connected
            assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == initial
            assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
                command,
                rollback,
            ]


@pytest.mark.parametrize("command", [UUID_HEAT_ON, UUID_PUMP_ON])
@pytest.mark.parametrize("error", [None, BleakCharacteristicNotFoundError, EOFError])
async def test_readme_session_shuts_down_after_on_confirmation_timeout(
    hass, integration, peripheral, monkeypatch, command, workflow, error
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.12)
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    assert await async_setup_component(hass, "trace", {})
    assert await async_setup_component(hass, "script", {"script": {"session": workflow}})
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    if error is None:
        started = stall_first_status_read(peripheral, command)
    else:
        started = asyncio.Event()

        async def unavailable_status(uuid):
            if (
                uuid == UUID_PUMP_NOTIFICATIONS
                and command in peripheral.values
                and UUID_HEAT_OFF not in peripheral.values
            ):
                started.set()
                raise error(uuid)
            return await peripheral.read(uuid)

        peripheral.read_gatt_char.side_effect = unavailable_status
    async with asyncio.timeout(3):
        await hass.services.async_call("script", "session", {}, blocking=True)
    assert started.is_set()
    if command == UUID_HEAT_ON:
        assert UUID_PUMP_ON not in peripheral.values
    assert_stopped_and_connected(integration, peripheral)


@pytest.mark.parametrize(
    ("service", "on", "off", "other"),
    [
        ("heat_on", UUID_HEAT_ON, UUID_HEAT_OFF, PUMP_ENABLED_MASK),
        ("pump_on", UUID_PUMP_ON, UUID_PUMP_OFF, HEATER_ENABLED_MASK),
    ],
    ids=["heat", "air"],
)
@pytest.mark.parametrize("missing", ["reply", "read", "notification"])
async def test_reload_undoes_only_the_unconfirmed_start(
    hass, entry, integration, peripheral, monkeypatch, service, on, off, other, missing
):
    initial = other.to_bytes(2, "little")
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = initial
    if missing == "notification":
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    else:
        monkeypatch.setattr(bt, "IO_TIMEOUT", 0.3)
    await connect_manager(integration)
    applied = asyncio.Event()
    if missing == "read":
        applied = stall_first_status_read(peripheral, on)

    async def write(characteristic, data, **kwargs):
        assert peripheral.is_connected
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == on and missing != "read":
            applied.set()
            if missing == "reply":
                await asyncio.Future()

    peripheral.write_gatt_char.side_effect = write
    start = asyncio.create_task(hass.services.async_call(DOMAIN, service, {}, blocking=True))
    try:
        async with asyncio.timeout(3):
            await applied.wait()
            assert peripheral.values[UUID_PUMP_NOTIFICATIONS] != initial
            assert await hass.config_entries.async_reload(entry.entry_id)
            with pytest.raises(HomeAssistantError, match="confirm" if missing == "reply" else None):
                await start
        assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
            on,
            off,
        ]
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == initial
        peripheral.disconnect.assert_awaited_once()
    finally:
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


@pytest.mark.parametrize("failure", ["stale", "write_timeout", "cancel_read", "cancel_write"])
async def test_interrupted_start_undoes_only_the_requested_output(
    hass, integration, peripheral, monkeypatch, failure
):
    """Delivery can precede a stalled write response or stale first status."""
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.3)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = PUMP_ENABLED_MASK.to_bytes(2, "little")
    await connect_manager(integration)
    started = asyncio.Event()
    reads = 0

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_HEAT_ON and failure in ("write_timeout", "cancel_write"):
            started.set()
            await asyncio.Future()

    async def read(uuid):
        nonlocal reads
        if uuid == UUID_PUMP_NOTIFICATIONS:
            reads += 1
            if failure == "stale" and reads == 1:
                return PUMP_ENABLED_MASK.to_bytes(2, "little")
            started.set()
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    async with asyncio.timeout(3):
        if failure.startswith("cancel"):
            assert await async_setup_component(hass, "trace", {})
            script = {"sequence": [{"action": f"{DOMAIN}.heat_on"}]}
            assert await async_setup_component(hass, "script", {"script": {"heat": script}})
            target = {"entity_id": "script.heat"}
            await hass.services.async_call("script", "turn_on", target, blocking=True)
            await started.wait()
            await hass.services.async_call("script", "turn_off", target, blocking=True)
        else:
            with pytest.raises(HomeAssistantError, match="confirm"):
                await hass.services.async_call(DOMAIN, "heat_on", {}, blocking=True)
    assert started.is_set() and integration.connected
    assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_ON,
        UUID_HEAT_OFF,
    ]
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == PUMP_ENABLED_MASK.to_bytes(2, "little")
    assert integration.state.heat_state is None
    peripheral.read_gatt_char.side_effect = peripheral.read
    async with asyncio.timeout(3):
        while integration.state.heat_state is None:
            await integration._changed.wait()
    assert integration.state.heat_state is False
    assert integration.state.pump_state is True


@pytest.mark.parametrize("properties", [["read"], ["read", "notify"]])
@pytest.mark.parametrize("failure", [BleakError, OSError, TimeoutError])
@pytest.mark.parametrize(("command", "initial"), [(UUID_HEAT_ON, True), (UUID_HEAT_OFF, False)])
async def test_transient_error_retries_status_read_without_repeating_write(
    manager, peripheral, monkeypatch, properties, command, initial, failure
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.5)
    # Repeating an existing setting need not cause a notification.
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = properties
    status = HEATER_ENABLED_MASK if initial else 0
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = status.to_bytes(2, "little")
    await connect_manager(manager)
    reads = 0

    async def read(uuid):
        nonlocal reads
        if uuid == UUID_PUMP_NOTIFICATIONS:
            reads += 1
            if reads == 1:
                raise failure("GATT busy")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    await manager.write_gatt_command(command)
    assert reads >= 2
    peripheral.write_gatt_char.assert_awaited_once()
    assert manager.connected and manager.state.heat_state is initial


async def test_poll_failure_during_confirmation_preserves_shutdown_path(
    manager, peripheral, monkeypatch
):
    """A background status poll can run between two confirmation attempts."""
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.25)
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)

    async def busy(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS and UUID_HEAT_ON in peripheral.values:
            raise BleakError("GATT busy")
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = busy
    with pytest.raises(HomeAssistantError):
        await manager.write_gatt_command(UUID_HEAT_ON, b"\x01")
    assert manager.connected
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    peripheral.read_gatt_char.side_effect = peripheral.read
    await manager.async_stop_outputs()
    assert_stopped_and_connected(manager, peripheral)


@pytest.mark.parametrize("second_stop", [False, True])
async def test_stop_confirmation_survives_cancelled_start_and_repeated_stop(
    manager, peripheral, monkeypatch, second_stop
):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    notify = peripheral.notification_callback
    notify(None, bytes(2))
    heat_sent, pump_stopped = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_HEAT_ON:
            heat_sent.set()
        elif characteristic.uuid == UUID_PUMP_OFF:
            pump_stopped.set()

    peripheral.write_gatt_char.side_effect = write
    start = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_ON, b"\x01"))
    stops = []
    try:
        async with asyncio.timeout(2):
            await heat_sent.wait()
            stops.append(asyncio.create_task(manager.async_stop_outputs()))
            await pump_stopped.wait()
            start.cancel()
            if second_stop:
                stops.append(asyncio.create_task(manager.async_stop_outputs()))
            with pytest.raises(asyncio.CancelledError):
                await start
            # The first stop holds the connection until the panel reports both OFF.
            assert all(not task.done() for task in stops)
            notify(None, bytes(2))
            await asyncio.gather(*stops)
            assert_stopped_and_connected(manager, peripheral)
    finally:
        for task in (start, *stops):
            task.cancel()
        await asyncio.gather(start, *stops, return_exceptions=True)


async def test_cancelled_start_rollback_preempts_read_after_inflight_write(
    manager, peripheral, monkeypatch
):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.05)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    writing, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_LED_BRIGHTNESS:
            writing.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    async def read(uuid):
        if uuid == UUID_LED_BRIGHTNESS:
            await asyncio.Future()
        return await peripheral.read(uuid)

    peripheral.write_gatt_char.side_effect = write
    peripheral.read_gatt_char.side_effect = read
    start = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_ON, b"\x01"))
    await drain()
    setting = asyncio.create_task(manager.set_led_brightness(50))
    try:
        async with asyncio.timeout(2):
            await writing.wait()
            start.cancel()
            await drain()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await start
            with pytest.raises(HomeAssistantError, match="could not confirm"):
                await setting
        assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
            UUID_HEAT_ON,
            UUID_LED_BRIGHTNESS,
            UUID_HEAT_OFF,
        ]
        assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    finally:
        release.set()
        for task in (start, setting):
            task.cancel()
        await asyncio.gather(start, setting, return_exceptions=True)


async def test_expired_start_cannot_undo_a_newer_start(manager, peripheral, monkeypatch):
    """An ON issued while the first confirmation hangs must survive its cleanup."""
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.12)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    started = stall_first_status_read(peripheral, UUID_HEAT_ON)
    async with asyncio.timeout(2):
        first = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_ON, b"\x01"))
        await started.wait()
        await manager.write_gatt_command(UUID_HEAT_ON, b"\x01")
        with pytest.raises(HomeAssistantError):
            await first
    assert manager.state.heat_state is True
    assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_ON,
        UUID_HEAT_ON,
    ]


@pytest.mark.parametrize(
    ("action", "commands", "remaining"),
    [
        ("heat_off", [UUID_HEAT_OFF], PUMP_ENABLED_MASK),
        ("pump_off", [UUID_PUMP_OFF], HEATER_ENABLED_MASK),
        ("disconnect", [UUID_HEAT_OFF, UUID_PUMP_OFF], 0),
    ],
)
async def test_stopping_script_during_shutdown_finishes_off_writes(
    hass, integration, peripheral, action, commands, remaining
):
    assert await async_setup_component(hass, "trace", {})
    script = {"sequence": [{"action": f"{DOMAIN}.{action}"}]}
    assert await async_setup_component(hass, "script", {"script": {"finish": script}})
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    await connect_manager(integration)
    started = asyncio.Event()
    release = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == commands[0]:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    target = {"entity_id": "script.finish"}
    await hass.services.async_call("script", "turn_on", target, blocking=True)
    async with asyncio.timeout(3):
        await started.wait()
        cancelled = hass.async_create_task(
            hass.services.async_call("script", "turn_off", target, blocking=True)
        )
        try:
            await drain()
        finally:
            release.set()
        await cancelled
        await hass.async_block_till_done()
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == commands
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == remaining.to_bytes(2, "little")
    if action == "disconnect":
        peripheral.disconnect.assert_awaited_once()
        assert not integration.connected and not integration.connection_requested
    else:
        assert integration.connected
        assert integration.state.heat_state is bool(remaining & HEATER_ENABLED_MASK)
        assert integration.state.pump_state is bool(remaining & PUMP_ENABLED_MASK)


@pytest.mark.parametrize("notify_only", [False, True])
@pytest.mark.parametrize("applied", [False, True])
async def test_rollback_needs_a_fresh_off_report(
    hass, integration, peripheral, monkeypatch, notify_only, applied
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.15)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    if notify_only:
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
        peripheral.properties[UUID_HEAT_OFF] = ["write-without-response"]
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    peripheral.notification_callback(None, bytes(2))

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_ON:
            await peripheral.write(characteristic, data, **kwargs)
            raise BleakError("Start reply lost")
        if applied:
            await peripheral.write(characteristic, data, **kwargs)
            if notify_only:
                peripheral.notification_callback(None, bytes(2))

    peripheral.write_gatt_char.side_effect = write
    with pytest.raises(HomeAssistantError, match="confirm"):
        await integration.write_gatt_command(UUID_HEAT_ON, b"\x01")
    await drain()
    assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_ON,
        UUID_HEAT_OFF,
    ]
    assert (peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)) is applied
    failures = [event.data for event in events if event.data["type"] == "shutdown_failed"]
    if applied:
        assert not failures
        assert integration.state.heat_state is False
    else:
        assert len(failures) == 1
        assert failures[0]["action"] == "rollback"
        assert failures[0]["outputs"] == ["heat"]
        assert integration.state.heat_state is not False


async def test_stop_all_can_confirm_a_pending_rollback(hass, integration, peripheral, monkeypatch):
    monkeypatch.setattr(bt, "OFF_READ_GRACE", 0.03)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = PUMP_ENABLED_MASK.to_bytes(2, "little")
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    reading = stall_first_status_read(peripheral, UUID_HEAT_OFF)

    async def lose_start_reply(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_HEAT_ON:
            raise BleakError("Start reply lost")

    peripheral.write_gatt_char.side_effect = lose_start_reply
    start = asyncio.create_task(integration.write_gatt_command(UUID_HEAT_ON, b"\x01"))
    async with asyncio.timeout(2):
        await reading.wait()
        await integration.async_stop_outputs()
        with pytest.raises(HomeAssistantError, match="confirm"):
            await start
    await drain()
    assert_stopped_and_connected(integration, peripheral)
    assert not any(event.data["type"] == "shutdown_failed" for event in events)


@pytest.mark.parametrize("action", ["stop_all", "heat_off", "pump_off"])
async def test_off_while_opening_the_first_connection(hass, integration, ble, peripheral, action):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    opening, release = asyncio.Event(), asyncio.Event()
    connect = ble.side_effect

    async def delayed_connect(*args, **kwargs):
        opening.set()
        await release.wait()
        return await connect(*args, **kwargs)

    ble.side_effect = delayed_connect
    try:
        await hass.services.async_call(
            DOMAIN, "connect", {"wait_until_connected": False}, blocking=True
        )
        await asyncio.wait_for(opening.wait(), 1)
        stop = asyncio.create_task(hass.services.async_call(DOMAIN, action, {}, blocking=True))
        await drain()
        assert not stop.done()
    finally:
        release.set()
    await stop
    assert integration.connected
    assert integration.state.heat_state == (action == "pump_off")
    assert integration.state.pump_state == (action == "heat_off")


@pytest.mark.parametrize("action", ["stop_all", "heat_off", "pump_off"])
async def test_off_queued_during_disconnect_shares_confirmation(
    hass, integration, peripheral, action
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    started, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_HEAT_OFF:
            started.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    disconnect = asyncio.create_task(integration.async_user_disconnect())
    try:
        await asyncio.wait_for(started.wait(), 1)
        stop = asyncio.create_task(hass.services.async_call(DOMAIN, action, {}, blocking=True))
        await drain()
        assert integration._off_waiters == 1
    finally:
        release.set()
    await asyncio.gather(disconnect, stop)
    await drain()
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert peripheral.write_gatt_char.await_count == 2
    assert not integration.connected
    assert not any(event.data["type"] == "shutdown_failed" for event in events)
    # A new request after the link closed cannot reuse Disconnect's reading.
    with pytest.raises(HomeAssistantError, match="not connected"):
        await hass.services.async_call(DOMAIN, action, {}, blocking=True)


@pytest.mark.parametrize("report", ["fresh", "cached", "absent"])
async def test_queued_stop_requires_new_off_report(manager, peripheral, monkeypatch, report):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.1)
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    if report == "cached":
        peripheral.notification_callback(None, bytes(2))

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if report == "fresh" and characteristic.uuid == UUID_PUMP_OFF:
            peripheral.notification_callback(None, bytes(2))

    peripheral.write_gatt_char.side_effect = write
    async with manager._io_lock:
        disconnect = asyncio.create_task(manager.async_user_disconnect())
        await drain()
        stop = asyncio.create_task(manager.async_stop_outputs())
        await drain()
        assert manager._off_waiters == 2
    await disconnect
    if report == "fresh":
        await stop
    else:
        with pytest.raises(HomeAssistantError, match="not connected"):
            await stop


@pytest.mark.parametrize("action", ["heat_off", "stop_all"])
async def test_cancelled_off_reports_late_write_failure(hass, integration, peripheral, action):
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    started, release = asyncio.Event(), asyncio.Event()

    async def refuse(*args, **kwargs):
        started.set()
        await release.wait()
        raise BleakError("OFF rejected")

    peripheral.write_gatt_char.side_effect = refuse
    stop = asyncio.create_task(hass.services.async_call(DOMAIN, action, {}, blocking=True))
    await asyncio.wait_for(started.wait(), 1)
    stop.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await stop
    finally:
        release.set()
    await hass.async_block_till_done()
    failures = [event.data for event in events if event.data["type"] == "shutdown_failed"]
    assert [event["action"] for event in failures] == [action]
    assert integration.state.heat_state is not False


@pytest.mark.parametrize(
    ("on", "mask", "pending", "other"),
    [
        (UUID_HEAT_ON, HEATER_ENABLED_MASK, "heating", "air"),
        (UUID_PUMP_ON, PUMP_ENABLED_MASK, "air", "heating"),
    ],
)
async def test_lost_link_during_start_reports_unconfirmed_shutdown(
    hass, integration, peripheral, on, mask, pending, other
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)

    async def drop_after_write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        peripheral.drop()

    peripheral.write_gatt_char.side_effect = drop_after_write
    with pytest.raises(HomeAssistantError):
        await integration.write_gatt_command(on, b"\x01")
    await drain()
    (loss,) = [event.data for event in events if event.data["type"] == "connection_lost"]
    assert loss[pending] is None
    assert loss[other] is False
    failures = [event.data for event in events if event.data["type"] == "shutdown_failed"]
    assert [event["action"] for event in failures] == ["rollback"]
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == mask.to_bytes(2, "little")
    peripheral.write_gatt_char.assert_awaited_once()


@pytest.mark.parametrize("acknowledged", [False, True])
async def test_indicate_only_disconnect_without_status(
    hass, manager, peripheral, monkeypatch, acknowledged
):
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.05)
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["indicate"]
    if not acknowledged:
        peripheral.properties[UUID_PUMP_OFF] = ["write-without-response"]
    await connect_manager(manager)
    assert peripheral.notification_callback
    if acknowledged:
        await manager.async_user_disconnect()
        warning = hass.data["persistent_notification"][
            f"{DOMAIN}_{manager._config_entry_id}_shutdown_unconfirmed"
        ]
        assert "Check that heat and air are off" in warning["message"]
        assert not manager.connected
    else:
        with pytest.raises(HomeAssistantError, match="did not confirm"):
            await manager.async_user_disconnect()
        assert manager.connected
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
