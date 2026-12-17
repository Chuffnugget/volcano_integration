"""A timed pump action owns one run of the air pump on one Bluetooth connection."""

import asyncio
from pathlib import Path

import pytest
import voluptuous as vol
import yaml
from bleak import BleakError
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.core import Context, CoreState
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockUser, async_capture_events

from custom_components.volcano_integration import SERVICE_SCHEMAS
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
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain
from .test_standby import report, writes
from .test_standby_entities import entity_id


def test_pump_duration_in_action_picker_and_yaml():
    path = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "services.yaml"
    field = yaml.safe_load(path.read_text("utf-8"))["run_pump"]["fields"]["seconds"]
    limits = field["selector"]["number"]
    assert (limits["min"], limits["max"], limits["step"]) == (1, 300, 1)
    schema = SERVICE_SCHEMAS["run_pump"]
    assert schema({})["seconds"] == field["default"] == 5
    for seconds in (1, 300):
        assert schema({"seconds": seconds})["seconds"] == seconds
    for invalid in (True, False, 0, 301, 1.5, "2.25", "invalid"):
        with pytest.raises(vol.Invalid):
            schema({"seconds": invalid})


@pytest.mark.parametrize("allowed", ["pump_on_button", "pump_off_button"])
async def test_timed_pump_requires_both_permissions(hass, integration, peripheral, allowed):
    await connect_manager(integration)
    button = entity_id(hass, integration, "button", allowed)
    user = MockUser().add_to_hass(hass)
    user.mock_policy({CAT_ENTITIES: {"entity_ids": {button: {POLICY_CONTROL: True}}}})
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN, "run_pump", {"seconds": 1}, blocking=True, context=Context(user_id=user.id)
        )
    peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize(
    ("service", "uuid", "stop"),
    [
        ("heat_on", UUID_HEAT_ON, "heat_off"),
        ("pump_on", UUID_PUMP_ON, "pump_off"),
        ("run_pump", UUID_PUMP_ON, "pump_off"),
    ],
)
@pytest.mark.parametrize("action", ["off", "stop_all", "reconnect"])
async def test_start_cannot_outlive_a_stop_during_permission_check(
    hass, integration, peripheral, monkeypatch, service, uuid, stop, action
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    user = MockUser().add_to_hass(hass)
    user.mock_policy({CAT_ENTITIES: True})
    checking, release = asyncio.Event(), asyncio.Event()
    get_user = type(hass.auth).async_get_user

    async def delayed_get_user(auth, user_id):
        if user_id == user.id:
            checking.set()
            await release.wait()
        return await get_user(auth, user_id)

    monkeypatch.setattr(type(hass.auth), "async_get_user", delayed_get_user)
    data = {"seconds": 1} if service == "run_pump" else {}
    start = asyncio.create_task(
        hass.services.async_call(
            DOMAIN, service, data, blocking=True, context=Context(user_id=user.id)
        )
    )
    try:
        await asyncio.wait_for(checking.wait(), 2)
        if action == "reconnect":
            peripheral.drop()
            await drain()
            await connect_manager(integration)
        else:
            await hass.services.async_call(
                DOMAIN, stop if action == "off" else action, {}, blocking=True
            )
        release.set()
        with pytest.raises(HomeAssistantError):
            await asyncio.wait_for(start, 3)
        assert (uuid, 1) not in writes(peripheral)
    finally:
        release.set()
        start.cancel()
        await asyncio.gather(start, return_exceptions=True)


async def test_timed_pump_waits_for_off_confirmation(hass, entry, integration, peripheral):
    await connect_manager(integration)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    reading, release = asyncio.Event(), asyncio.Event()

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS and UUID_PUMP_OFF in peripheral.values:
            reading.set()
            await release.wait()
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    start = hass.loop.time()
    run = asyncio.create_task(
        hass.services.async_call(
            DOMAIN, "run_pump", {"device_id": device.id, "seconds": 1}, blocking=True
        )
    )
    try:
        await asyncio.wait_for(reading.wait(), 3)
        assert hass.loop.time() - start >= 0.95
        assert not run.done()
        release.set()
        await asyncio.wait_for(run, 1)
        assert integration.state.heat_state is True
        assert integration.state.pump_state is False
        assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    finally:
        release.set()
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


@pytest.mark.parametrize("status", ["unknown", "on", "stale"])
async def test_timed_pump_requires_a_confirmed_stop_before_start(manager, peripheral, status):
    if status == "unknown":
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    if status == "on":
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = PUMP_ENABLED_MASK.to_bytes(2, "little")
    await connect_manager(manager)
    if status == "stale":
        # The Volcano started at the panel before HA received its notification.
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = PUMP_ENABLED_MASK.to_bytes(2, "little")
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(manager.async_run_pump(5), 1)
    peripheral.write_gatt_char.assert_not_awaited()


async def test_panel_stop_during_idle_check_cancels_timed_start(manager, peripheral):
    await connect_manager(manager)

    async def read(uuid):
        if uuid == UUID_PUMP_NOTIFICATIONS and UUID_PUMP_ON not in peripheral.values:
            # The panel completed a manual run while HA was checking for idle.
            report(peripheral, PUMP_ENABLED_MASK)
            report(peripheral, 0)
        return await peripheral.read(uuid)

    peripheral.read_gatt_char.side_effect = read
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(manager.async_run_pump(5), 1)
    peripheral.write_gatt_char.assert_not_awaited()


async def test_timed_pump_requires_writable_off(manager, peripheral):
    peripheral.properties[UUID_PUMP_OFF] = ["read"]
    await connect_manager(manager)
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(manager.async_run_pump(5), 1)
    peripheral.write_gatt_char.assert_not_awaited()


async def test_timed_pump_with_status_notifications_only(manager, peripheral):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    await connect_manager(manager)
    report(peripheral, 0)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_ON:
            # An old OFF before the first ON report must not cancel the new timer.
            peripheral.notification_callback(None, bytes(2))
        report(peripheral, PUMP_ENABLED_MASK if characteristic.uuid == UUID_PUMP_ON else 0)

    peripheral.write_gatt_char.side_effect = write
    await asyncio.wait_for(manager.async_run_pump(1), 3)
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    assert manager.state.pump_state is False


@pytest.fixture
async def running(hass, integration, peripheral):
    await connect_manager(integration)
    task = asyncio.create_task(
        hass.services.async_call(DOMAIN, "run_pump", {"seconds": 300}, blocking=True)
    )
    try:
        await drain()
        assert integration.state.pump_state is True
        assert not task.done()
        yield task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("confirm", [False, True])
async def test_timer_when_reads_fail(hass, integration, peripheral, monkeypatch, confirm):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.1)
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    closed = asyncio.Event()
    on_close = []

    async def close():
        on_close.extend(writes(peripheral))
        await peripheral.close()
        closed.set()

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if confirm and characteristic.uuid == UUID_PUMP_OFF:
            report(peripheral, HEATER_ENABLED_MASK)

    peripheral.disconnect.side_effect = close
    peripheral.write_gatt_char.side_effect = write
    timer = asyncio.create_task(integration.async_run_pump(5))
    await drain()
    assert integration.state.pump_state is True
    peripheral.read_gatt_char.side_effect = BleakError("Reads failed")
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(timer, 2)
    await asyncio.wait_for(closed.wait(), 2)
    assert on_close == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    failures = [
        event.data["outputs"] for event in events if event.data["type"] == "shutdown_failed"
    ]
    assert failures == ([] if confirm else [["air"]])


@pytest.mark.parametrize("command", ["run_pump", "pump_on", "heat_on"])
async def test_air_off_cannot_restart_outputs_on_a_failing_link(
    hass, integration, peripheral, monkeypatch, command
):
    monkeypatch.setattr(bt, "TEMP_POLL_INTERVAL", 0.02)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    restart = hass.loop.create_future()

    async def on_air_off(event):
        if event.data["type"] == "air_off" and not restart.done():
            try:
                await hass.services.async_call(DOMAIN, command, {}, blocking=True)
            except HomeAssistantError as err:
                restart.set_result(err)
            else:
                restart.set_result(None)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_OFF:
            # A reply can arrive after the worker has committed to reconnect.
            peripheral.read_gatt_char.side_effect = peripheral.read
            report(peripheral, 0)

    peripheral.write_gatt_char.side_effect = write
    remove = hass.bus.async_listen(EVENT_TYPE, on_air_off)
    try:
        timer = asyncio.create_task(integration.async_run_pump(5))
        await drain()
        assert integration.state.pump_state is True
        peripheral.read_gatt_char.side_effect = BleakError("Reads failed")
        with pytest.raises(HomeAssistantError, match="interrupted"):
            await asyncio.wait_for(timer, 2)
        assert await asyncio.wait_for(restart, 2) is not None
        assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    finally:
        remove()
    await drain()
    await connect_manager(integration)
    await integration.write_gatt_command(UUID_HEAT_ON, b"\x01")
    assert integration.state.heat_state is True


@pytest.mark.parametrize("stop", [False, True])
async def test_heat_start_near_pump_deadline(manager, peripheral, stop):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(manager)
    run = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    assert manager.state.pump_state is True
    heat = asyncio.create_task(manager.write_gatt_command(UUID_HEAT_ON, b"\x01"))
    try:
        await drain()
        assert writes(peripheral) == [(UUID_PUMP_ON, 1)]
        if stop:
            await asyncio.wait_for(manager.async_stop_outputs(), 0.5)
            with pytest.raises(HomeAssistantError):
                await heat
            assert (UUID_HEAT_ON, 1) not in writes(peripheral)
        else:
            await asyncio.wait_for(heat, 2)
            assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0), (UUID_HEAT_ON, 1)]
        await run
    finally:
        heat.cancel()
        run.cancel()
        await asyncio.gather(run, heat, return_exceptions=True)


async def test_short_timer_stops_air_before_a_slow_display_write(manager, peripheral):
    await connect_manager(manager)
    release = asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_LED_BRIGHTNESS:
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    run = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    assert manager.state.pump_state is True
    setting = asyncio.create_task(manager.set_led_brightness(60))
    try:
        await drain()
        assert not setting.done()
        assert writes(peripheral) == [(UUID_PUMP_ON, 1)]
        await asyncio.wait_for(asyncio.shield(run), 2)
        assert manager.state.pump_state is False
    finally:
        release.set()
        await asyncio.gather(run, setting, return_exceptions=True)
    await setting
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0), (UUID_LED_BRIGHTNESS, 60)]


async def test_script_target_after_pump_supersedes_older_edit(hass, integration, peripheral):
    hass.set_state(CoreState.running)
    assert await async_setup_component(hass, "trace", {})
    sequence = [
        {"action": f"{DOMAIN}.run_pump", "data": {"seconds": 1}},
        {
            "action": f"{DOMAIN}.set_temperature",
            "data": {"temperature": 180, "wait_until_reached": False},
        },
    ]
    assert await async_setup_component(hass, "script", {"script": {"fill": {"sequence": sequence}}})
    await connect_manager(integration)
    await hass.services.async_call("script", "turn_on", {"entity_id": "script.fill"}, blocking=True)
    async with asyncio.timeout(5):
        while not integration.state.pump_state:
            await integration._changed.wait()
        with pytest.raises(HomeAssistantError, match="superseded"):
            await integration.set_heater_temperature(210, use_device_unit=True)
        await hass.async_block_till_done()
    assert integration.state.target_temperature == 180
    assert [v for uuid, v in writes(peripheral) if uuid == UUID_HEATER_SETPOINT] == [1800]


@pytest.mark.parametrize("newer", ["panel", "panel_round_trip", "during_off"])
async def test_timer_discards_only_superseded_settings(manager, peripheral, newer):
    await connect_manager(manager)
    stopping, release = asyncio.Event(), asyncio.Event()

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_PUMP_OFF:
            stopping.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    timer = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    old = asyncio.create_task(manager.set_heater_temperature(210))
    brightness = asyncio.create_task(manager.set_led_brightness(60))
    tasks = [timer, old, brightness]
    try:
        await drain()
        assert not old.done()
        if newer == "during_off":
            await asyncio.wait_for(stopping.wait(), 2)
            tasks.append(asyncio.create_task(manager.set_heater_temperature(180)))
            await drain()
        else:
            for target in [180, 170] if newer == "panel_round_trip" else [180]:
                peripheral.values[UUID_HEATER_SETPOINT] = (target * 10).to_bytes(2, "little")
                await manager._poll_read(manager._read_setpoint)
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    await timer
    await brightness
    if newer == "during_off":
        await tasks[-1]
    with pytest.raises(HomeAssistantError, match="superseded"):
        await old
    assert manager.state.target_temperature == (170 if newer == "panel_round_trip" else 180)
    assert (UUID_HEATER_SETPOINT, 2100) not in writes(peripheral)
    assert manager.state.led_brightness == 60


@pytest.mark.parametrize("change", ["panel", "cancel", "finish"])
async def test_number_edits_queued_behind_the_same_timer(manager, peripheral, change):
    await connect_manager(manager)
    timer = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    # The first number command holds the unit lock until the timer finishes.
    edits = []
    for target in (190, 210):
        edits.append(
            asyncio.create_task(manager.set_heater_temperature(target, use_device_unit=True))
        )
        await drain()
    assert all(not edit.done() for edit in edits)
    if change == "panel":
        peripheral.values[UUID_HEATER_SETPOINT] = (1800).to_bytes(2, "little")
        await manager._poll_read(manager._read_setpoint)
    elif change == "cancel":
        await manager.async_stop_outputs()
    await timer
    first, second = await asyncio.gather(*edits, return_exceptions=True)
    assert isinstance(first, HomeAssistantError)
    targets = [value for uuid, value in writes(peripheral) if uuid == UUID_HEATER_SETPOINT]
    if change == "finish":
        assert second is None and targets == [2100]
    else:
        assert isinstance(second, HomeAssistantError)
        assert manager.state.target_temperature == (180 if change == "panel" else 170)
        assert not targets


@pytest.mark.parametrize("reply", ["read", "write_only", "panel", "unit"])
async def test_earlier_confirmation_does_not_cancel_newer_edit(
    manager, peripheral, monkeypatch, reply
):
    if reply == "write_only":
        peripheral.properties[UUID_HEATER_SETPOINT] = ["write"]
    await connect_manager(manager)
    started, release = asyncio.Event(), asyncio.Event()
    register = bt.REGISTER2_UUID if reply == "unit" else UUID_HEATER_SETPOINT

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == register and not started.is_set():
            started.set()
            await release.wait()
            if reply == "panel":
                peripheral.values[register] = (1750).to_bytes(2, "little")

    def change(first):
        if reply == "unit":
            return manager.set_temperature_unit("F" if first else "C")
        return manager.set_heater_temperature(210 if first else 180)

    peripheral.write_gatt_char.side_effect = write
    timer = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    # Cross the deferral threshold while the first reply is still outstanding.
    monkeypatch.setattr(bt, "IO_TIMEOUT", 0.5)
    older = asyncio.create_task(change(True))
    await asyncio.wait_for(started.wait(), 1)
    monkeypatch.setattr(bt, "IO_TIMEOUT", 10)
    newer = asyncio.create_task(change(False))
    await drain()
    release.set()
    first, second = await asyncio.gather(older, newer, return_exceptions=True)
    await timer
    if reply == "panel":
        assert isinstance(first, HomeAssistantError) and isinstance(second, HomeAssistantError)
        assert manager.state.target_temperature == 175
    else:
        assert first is None and second is None
        if reply == "unit":
            assert manager.state.temperature_unit == "C"
        else:
            assert manager.state.target_temperature == 180


@pytest.mark.parametrize("interrupt", ["stop", "panel", "cancel_setting", "disconnect"])
async def test_deferred_setting_does_not_outlive_the_run(manager, peripheral, interrupt):
    await connect_manager(manager)
    run = asyncio.create_task(manager.async_run_pump(5))
    await drain()
    setting = asyncio.create_task(manager.set_led_brightness(60))
    try:
        await drain()
        assert not setting.done()
        async with asyncio.timeout(1):
            if interrupt == "cancel_setting":
                setting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await setting
                assert manager.state.pump_state is True
            else:
                if interrupt == "stop":
                    await manager.async_stop_outputs()
                elif interrupt == "panel":
                    report(peripheral, HEATER_ENABLED_MASK)
                else:
                    await manager.async_user_disconnect()
                with pytest.raises(HomeAssistantError):
                    await setting
            assert (UUID_LED_BRIGHTNESS, 60) not in writes(peripheral)
    finally:
        run.cancel()
        await asyncio.gather(run, setting, return_exceptions=True)


async def test_manual_off_crossing_timer_deadline_discards_deferred_edit(
    manager, peripheral, monkeypatch
):
    await connect_manager(manager)
    timer_expired = asyncio.Event()
    stop = manager._stop_outputs

    async def observe_stop(*args, **kwargs):
        if kwargs.get("timed") is not None:
            timer_expired.set()
        return await stop(*args, **kwargs)

    monkeypatch.setattr(manager, "_stop_outputs", observe_stop)

    async def write(characteristic, data, **kwargs):
        if characteristic.uuid == UUID_PUMP_OFF:
            # The manual stop owns BLE when the timer queues its own stop.
            await asyncio.wait_for(timer_expired.wait(), 2)
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = write
    run = asyncio.create_task(manager.async_run_pump(1))
    await drain()
    setting = asyncio.create_task(manager.set_led_brightness(60))
    await drain()
    try:
        await manager.write_gatt_command(UUID_PUMP_OFF, b"\x00")
        await run
        with pytest.raises(HomeAssistantError):
            await setting
        assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    finally:
        run.cancel()
        await asyncio.gather(run, setting, return_exceptions=True)


async def test_long_timer_allows_an_immediate_display_change(integration, running, peripheral):
    await asyncio.wait_for(integration.set_led_brightness(60), 1)
    assert not running.done()
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_LED_BRIGHTNESS, 60)]


async def test_second_timer_cannot_replace_the_first(integration, running, peripheral):
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(integration.async_run_pump(1), 0.5)
    assert not running.done()
    assert writes(peripheral) == [(UUID_PUMP_ON, 1)]


async def test_cancelling_the_action_stops_only_air(integration, running, peripheral):
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, 1)
    await drain()
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    assert integration.state.heat_state is True
    assert integration.state.pump_state is False


@pytest.mark.parametrize("stop", ["pump_off", "stop_all", "disconnect"])
async def test_manual_stop_ends_timer_without_a_second_off(hass, running, peripheral, stop):
    async with asyncio.timeout(2):
        await hass.services.async_call(DOMAIN, stop, {}, blocking=True)
        await running
    expected = [(UUID_PUMP_ON, 1)]
    if stop != "pump_off":
        expected.append((UUID_HEAT_OFF, 0))
    assert writes(peripheral) == [*expected, (UUID_PUMP_OFF, 0)]


@pytest.mark.parametrize("during", ["write", "read"])
async def test_panel_restart_before_start_confirmation(manager, peripheral, during):
    await connect_manager(manager)

    def restart():
        report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
        report(peripheral, HEATER_ENABLED_MASK)
        report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_ON:
            restart()

    async def read(uuid):
        if (
            uuid == UUID_PUMP_NOTIFICATIONS
            and UUID_PUMP_ON in peripheral.values
            and UUID_PUMP_OFF not in peripheral.values
        ):
            restart()
        return await peripheral.read(uuid)

    if during == "write":
        peripheral.write_gatt_char.side_effect = write
    else:
        peripheral.read_gatt_char.side_effect = read

    # The panel ended our run. Neither the timer nor rollback owns the new one.
    await asyncio.wait_for(manager.async_run_pump(300), 1)
    assert manager.state.pump_state is True
    assert writes(peripheral) == [(UUID_PUMP_ON, 1)]


async def test_panel_stop_and_restart_in_one_tick(integration, running, peripheral):
    # Both reports arrive before the sleeping action gets to inspect the state.
    report(peripheral, HEATER_ENABLED_MASK)
    report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
    await asyncio.wait_for(running, 1)
    assert integration.state.pump_state is True
    assert writes(peripheral) == [(UUID_PUMP_ON, 1)]


async def test_cancelled_timer_does_not_stop_a_new_run_while_waiting_for_io(
    integration, running, peripheral
):
    async with integration._io_lock:
        running.cancel()
        await drain()
        assert not running.done()
        report(peripheral, HEATER_ENABLED_MASK)
        report(peripheral, HEATER_ENABLED_MASK | PUMP_ENABLED_MASK)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, 1)
    assert integration.state.pump_state is True
    assert writes(peripheral) == [(UUID_PUMP_ON, 1)]


async def test_lost_bluetooth_cannot_stop_a_later_run(integration, running, peripheral):
    peripheral.drop()
    await drain()
    await connect_manager(integration)
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(running, 1)
    assert integration.state.pump_state is True
    assert writes(peripheral) == [(UUID_PUMP_ON, 1)]


async def test_unload_stops_timed_air_before_closing_bluetooth(hass, entry, running, peripheral):
    async def close():
        assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
        status = int.from_bytes(peripheral.values[UUID_PUMP_NOTIFICATIONS], "little")
        assert not status & PUMP_ENABLED_MASK
        await peripheral.close()

    peripheral.disconnect.side_effect = close
    async with asyncio.timeout(2):
        assert await hass.config_entries.async_unload(entry.entry_id)
        result = (await asyncio.gather(running, return_exceptions=True))[0]
    assert result is None or isinstance(result, HomeAssistantError)
    peripheral.disconnect.assert_awaited_once()


async def test_timed_off_failure_reaches_the_caller_and_automations(hass, integration, peripheral):
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    peripheral.refused_writes.add(UUID_PUMP_OFF)
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(integration.async_run_pump(1), 3)
    await drain()
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    failed = [event for event in events if event.data["type"] == "shutdown_failed"]
    assert len(failed) == 1
    assert failed[0].data["outputs"] == ["air"]


@pytest.mark.parametrize("stall", ["write", "read"])
async def test_unconfirmed_start_cannot_extend_a_short_timer(manager, peripheral, stall):
    await connect_manager(manager)

    async def write(characteristic, data, **kwargs):
        await peripheral.write(characteristic, data, **kwargs)
        if characteristic.uuid == UUID_PUMP_ON:
            await asyncio.Future()

    async def read(uuid):
        if (
            uuid == UUID_PUMP_NOTIFICATIONS
            and UUID_PUMP_ON in peripheral.values
            and UUID_PUMP_OFF not in peripheral.values
        ):
            await asyncio.Future()
        return await peripheral.read(uuid)

    if stall == "write":
        peripheral.write_gatt_char.side_effect = write
    else:
        peripheral.read_gatt_char.side_effect = read
    # A normal start confirmation can take ten seconds. The requested run is one.
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(manager.async_run_pump(1), 3)
    assert writes(peripheral) == [(UUID_PUMP_ON, 1), (UUID_PUMP_OFF, 0)]
    assert manager.state.pump_state is False
