"""Setting changes near the end of a timed pump run."""

import asyncio

import pytest
from bleak import BleakError
from homeassistant.exceptions import HomeAssistantError

from custom_components.volcano_integration import bluetooth_coordinator as bt
from custom_components.volcano_integration.const import (
    FAHRENHEIT_ENABLED_MASK,
    REGISTER2_UUID,
    REGISTER3_UUID,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    VIBRATION_BIT_MASK,
)

from .conftest import connect_manager, drain
from .test_standby import writes
from .test_standby_entities import set_number


@pytest.fixture(autouse=True)
def no_intervening_poll(monkeypatch):
    """Leave the device alone between the initial readings and pump OFF."""
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 30)


async def queue_during_run(manager, command):
    run = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    edit = asyncio.create_task(command)
    await drain()
    assert manager.state.pump_state is True and not edit.done()
    return run, edit


@pytest.mark.parametrize(
    ("uuid", "field", "setter", "requested", "panel", "expected"),
    [
        (UUID_HEATER_SETPOINT, "target_temperature", "set_heater_temperature", 210, 1800, 180),
        (UUID_LED_BRIGHTNESS, "led_brightness", "set_led_brightness", 50, 40, 40),
        (
            UUID_AUTO_SHUT_OFF_SETTING,
            "auto_shut_off_setting",
            "set_auto_shutoff_setting",
            90,
            45 * 60,
            45,
        ),
        (REGISTER3_UUID, "vibration", "set_vibration", True, VIBRATION_BIT_MASK, False),
        (
            REGISTER2_UUID,
            "temperature_unit",
            "set_temperature_unit",
            "C",
            FAHRENHEIT_ENABLED_MASK,
            "F",
        ),
    ],
)
async def test_deferred_edit_checks_panel_between_polls(
    manager, peripheral, uuid, field, setter, requested, panel, expected
):
    await connect_manager(manager)
    if uuid == UUID_LED_BRIGHTNESS:
        manager.standby.configure(enabled=True)
    run, edit = await queue_during_run(manager, getattr(manager, setter)(requested))
    peripheral.values[uuid] = panel.to_bytes(2, "little")
    await run
    with pytest.raises(HomeAssistantError, match="superseded"):
        await edit
    await drain()
    assert getattr(manager.state, field) == expected
    assert all(register != uuid for register, _ in writes(peripheral))
    if uuid == UUID_LED_BRIGHTNESS:
        assert manager.standby.active_brightness == expected


async def test_panel_poll_crosses_the_deferral_threshold(manager, peripheral, monkeypatch):
    await connect_manager(manager)
    run = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    async with manager._io_lock:
        # The edit was submitted before the final window but only gets
        # Bluetooth after this poll has observed a different panel target.
        monkeypatch.setattr(bt, "IO_TIMEOUT", 0.5)
        edit = asyncio.create_task(manager.set_heater_temperature(210))
        await drain()
        monkeypatch.setattr(bt, "IO_TIMEOUT", 10)
        peripheral.values[UUID_HEATER_SETPOINT] = (1800).to_bytes(2, "little")
        await manager._read_setpoint()
    await run
    with pytest.raises(HomeAssistantError, match="superseded"):
        await edit
    assert manager.state.target_temperature == 180
    assert (UUID_HEATER_SETPOINT, 2100) not in writes(peripheral)


@pytest.mark.parametrize("problem", ["invalid", "failed", "lost_read"])
async def test_deferred_edit_requires_a_valid_advertised_read(manager, peripheral, problem):
    await connect_manager(manager)
    run, edit = await queue_during_run(manager, manager.set_heater_temperature(210))

    async def read(uuid):
        if uuid == UUID_HEATER_SETPOINT:
            raise BleakError("Temporary read failure")
        return await peripheral.read(uuid)

    if problem == "failed":
        peripheral.read_gatt_char.side_effect = read
    elif problem == "invalid":
        peripheral.values[UUID_HEATER_SETPOINT] = b""
    else:
        peripheral.properties[UUID_HEATER_SETPOINT] = ["write"]
    await run
    with pytest.raises(HomeAssistantError):
        await edit
    assert manager.state.target_temperature is None
    assert (UUID_HEATER_SETPOINT, 2100) not in writes(peripheral)


@pytest.mark.parametrize("acknowledged", [True, False])
async def test_deferred_write_only_setting_still_needs_an_ack(manager, peripheral, acknowledged):
    peripheral.properties[UUID_LED_BRIGHTNESS] = [
        "write" if acknowledged else "write-without-response"
    ]
    await connect_manager(manager)
    run, edit = await queue_during_run(manager, manager.set_led_brightness(50))
    await run
    if acknowledged:
        await edit
        assert manager.state.led_brightness == 50
    else:
        with pytest.raises(HomeAssistantError, match="no readback or write acknowledgement"):
            await edit
        assert manager.state.led_brightness is None
    assert writes(peripheral)[-2:] == [(UUID_PUMP_OFF, 0), (UUID_LED_BRIGHTNESS, 50)]
    assert all(
        call.args[0] != UUID_LED_BRIGHTNESS for call in peripheral.read_gatt_char.await_args_list
    )


@pytest.mark.parametrize("interruption", ["cancel", "replace"])
async def test_deferred_edit_can_be_interrupted_during_refresh(manager, peripheral, interruption):
    await connect_manager(manager)
    reading, release = asyncio.Event(), asyncio.Event()
    run, edit = await queue_during_run(manager, manager.set_heater_temperature(210))

    async def read(uuid):
        if uuid == UUID_HEATER_SETPOINT:
            reading.set()
            await release.wait()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    await run
    try:
        await asyncio.wait_for(reading.wait(), 1)
        if interruption == "cancel":
            edit.cancel()
            with pytest.raises(asyncio.CancelledError):
                await edit
            assert manager.state.target_temperature == 170
        else:
            newer = asyncio.create_task(manager.set_heater_temperature(180))
            await drain()
            release.set()
            await newer
            with pytest.raises(HomeAssistantError, match="superseded"):
                await edit
            assert manager.state.target_temperature == 180
    finally:
        release.set()
        await asyncio.gather(edit, return_exceptions=True)
    assert (UUID_HEATER_SETPOINT, 2100) not in writes(peripheral)


@pytest.mark.parametrize("normal", [20, 45])
@pytest.mark.parametrize("readable", [True, False])
async def test_normal_brightness_supersedes_deferred_current_brightness(
    hass, integration, peripheral, normal, readable
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    if not readable:
        peripheral.properties[UUID_LED_BRIGHTNESS] = ["write"]
    await connect_manager(integration)
    integration.standby.configure(enabled=True, active_brightness=20)
    await drain()
    run, edit = await queue_during_run(integration, integration.set_led_brightness(80))
    await set_number(hass, integration, "active_brightness", normal)
    await drain()
    assert integration.state.led_brightness == normal
    await run
    with pytest.raises(HomeAssistantError, match="superseded"):
        await edit
    assert integration.standby.active_brightness == integration.state.led_brightness == normal
    assert (UUID_LED_BRIGHTNESS, 80) not in writes(peripheral)


async def test_standby_preferences_and_wake_leave_a_manual_edit_queued(manager, peripheral):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    run, edit = await queue_during_run(manager, manager.set_led_brightness(80))
    manager.standby.configure(standby_brightness=5, standby_delay=45)
    await manager.standby.async_display_action("wake_display")
    await run
    await edit
    assert manager.standby.active_brightness == manager.state.led_brightness == 80


async def test_disabled_standby_preset_is_independent_of_current_brightness(manager, peripheral):
    await connect_manager(manager)
    run, edit = await queue_during_run(manager, manager.set_led_brightness(80))
    manager.standby.configure(active_brightness=45)
    await run
    await edit
    assert manager.standby.active_brightness == 45
    assert manager.state.led_brightness == 80


@pytest.mark.parametrize("normal", [20, 45])
async def test_normal_brightness_set_during_a_manual_write(manager, peripheral, normal):
    await connect_manager(manager)
    manager.standby.configure(enabled=True)
    writing, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_LED_BRIGHTNESS:
            writing.set()
            await release.wait()

    peripheral.write_gatt_char.side_effect = write
    edit = asyncio.create_task(manager.set_led_brightness(80))
    try:
        await asyncio.wait_for(writing.wait(), 1)
        manager.standby.configure(active_brightness=normal)
    finally:
        release.set()
        await asyncio.gather(edit, return_exceptions=True)
    with pytest.raises(HomeAssistantError, match="superseded"):
        await edit
    await drain()
    assert manager.standby.active_brightness == manager.state.led_brightness == normal
    assert writes(peripheral)[-1] == (UUID_LED_BRIGHTNESS, normal)
