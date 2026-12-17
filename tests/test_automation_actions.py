"""Automation waits observe the device, while display actions only change brightness."""

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest
import voluptuous as vol
import yaml
from homeassistant.auth.const import GROUP_ID_READ_ONLY
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_READ
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockUser

from custom_components.volcano_integration import DISPLAY_ACTIONS, SERVICE_SCHEMAS, WAIT_TIMEOUTS
from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_TEMP,
)

from .conftest import connect_manager, drain
from .test_standby import expire_countdown, report


@pytest.fixture
def call(hass, integration, entry):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)

    async def run(name, *, context=None, **data):
        await hass.services.async_call(
            DOMAIN, name, {"device_id": device.id, **data}, context=context, blocking=True
        )

    return run


def test_wait_action_schemas():
    root = Path(__file__).resolve().parents[1]
    services = yaml.safe_load(
        (root / "custom_components" / DOMAIN / "services.yaml").read_text("utf8")
    )
    for action in (*DISPLAY_ACTIONS, *WAIT_TIMEOUTS):
        assert (
            services[action]["fields"]["device_id"]["selector"]["device"]["integration"] == DOMAIN
        )
    for action, default in WAIT_TIMEOUTS.items():
        schema = SERVICE_SCHEMAS[action]
        timeout = services[action]["fields"]["timeout"]
        assert schema({})["timeout"] == timeout["default"] == default
        limits = timeout["selector"]["number"]
        assert (limits["min"], limits["max"]) == (1, 900)
        for invalid in (0, 901, True, False):
            with pytest.raises(vol.Invalid):
                schema({"timeout": invalid})


async def test_display_actions_leave_hardware_timer_and_outputs_alone(
    call, integration, peripheral, freezer
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True, standby_brightness=0)
    await call("enter_standby")
    assert standby.status == "Standby"
    assert standby.standby_at is None
    assert integration.state.led_brightness == 0
    await call("wake_display")
    assert integration.state.led_brightness == 20
    deadline = standby.standby_at
    freezer.tick(timedelta(seconds=30))
    await call("restart_standby_countdown")
    assert standby.standby_at == deadline + timedelta(seconds=30)
    assert peripheral.values[UUID_AUTO_SHUT_OFF_SETTING] == (1800).to_bytes(2, "little")
    assert [c.args[0].uuid for c in peripheral.write_gatt_char.await_args_list] == [
        UUID_LED_BRIGHTNESS,
        UUID_LED_BRIGHTNESS,
    ]


@pytest.mark.parametrize("newer", ["wake", "disable_enable", "preset", "manual"])
async def test_newer_display_change_wins_while_dim_waits_for_status(
    call, integration, peripheral, newer
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True)
    async with integration._io_lock:
        if newer == "manual":
            # The panel update gets the Bluetooth lock before the pending dim.
            manual = asyncio.create_task(integration.set_led_brightness(45))
            await drain()
        dim = asyncio.create_task(call("enter_standby"))
        await drain()
        assert not dim.done()
        if newer == "wake":
            await call("wake_display")
        elif newer == "disable_enable":
            standby.configure(enabled=False)
            standby.configure(enabled=True)
        elif newer == "preset":
            standby.configure(standby_brightness=2)
    if newer == "manual":
        await manual
    with pytest.raises(HomeAssistantError, match="superseded"):
        await dim
    await drain()
    assert standby.status == "Idle"
    assert integration.state.led_brightness == (45 if newer == "manual" else 20)


async def test_enter_standby_caps_the_level_without_overwriting_presets(
    call, integration, peripheral
):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True, active_brightness=5, standby_brightness=40)
    await drain()
    await call("enter_standby")
    assert standby.status == "Standby"
    assert integration.state.led_brightness == 5
    standby.configure(standby_brightness=60)
    await drain()
    assert integration.state.led_brightness == 5
    assert standby.standby_brightness == 60
    await call("wake_display")
    standby.configure(active_brightness=80)
    await drain()
    await call("enter_standby")
    assert integration.state.led_brightness == 60
    await call("wake_display")
    assert integration.state.led_brightness == 80


async def test_explicit_wake_restarts_short_countdown(hass, call, integration, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    standby = integration.standby
    standby.configure(enabled=True, standby_delay=10)
    await expire_countdown(hass, standby)
    assert integration.state.led_brightness == 10
    await call("wake_display")
    assert integration.state.led_brightness == 20
    assert standby.standby_at is not None
    assert standby.status == "Idle"
    report(peripheral, HEATER_ENABLED_MASK)
    assert standby.standby_at is None
    report(peripheral, 0)
    await expire_countdown(hass, standby)
    assert standby.status == "Standby"


@pytest.mark.parametrize("action", DISPLAY_ACTIONS)
async def test_standby_actions_require_opt_in_and_permissions(call, integration, hass, action):
    await connect_manager(integration)
    with pytest.raises(HomeAssistantError, match="Auto Standby"):
        await call(action)
    await hass.auth.async_create_user("Owner")
    user = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_READ_ONLY])
    with pytest.raises(Unauthorized):
        await call(action, context=Context(user_id=user.id))


async def test_enter_standby_requires_idle_and_confirmation(call, integration, peripheral):
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    for action in ("enter_standby", "restart_standby_countdown"):
        with pytest.raises(HomeAssistantError, match="both be off"):
            await call(action)
    peripheral.write_gatt_char.assert_not_awaited()
    report(peripheral, 0)
    peripheral.refused_writes.add(UUID_LED_BRIGHTNESS)
    with pytest.raises(HomeAssistantError, match="brightness"):
        await call("enter_standby")
    assert integration.standby.status != "Standby"


async def test_wait_until_connected_has_no_side_effects(call, integration, ble):
    waiter = asyncio.create_task(call("wait_until_connected"))
    await drain()
    assert not waiter.done()
    ble.assert_not_awaited()
    await connect_manager(integration)
    await waiter
    await call("wait_until_connected")
    ble.assert_awaited_once()


async def test_enter_standby_checks_for_recent_panel_activity(call, integration, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
    with pytest.raises(HomeAssistantError, match="both be off"):
        await call("enter_standby")
    peripheral.write_gatt_char.assert_not_awaited()
    assert integration.standby.status == "Active"


async def test_wait_timeouts_and_cancellation_leave_link_available(hass, integration, peripheral):
    with pytest.raises(HomeAssistantError, match="did not connect"):
        await integration.wait_until_connected(0.02, wait_for_request=True)
    await connect_manager(integration)
    peripheral.values[UUID_TEMP] = (1450).to_bytes(2, "little")
    for wait in (integration.wait_for_current_target, integration.wait_until_outputs_off):
        with pytest.raises(HomeAssistantError, match="Timed out"):
            await wait(0.02)
        task = asyncio.create_task(wait(30))
        await drain()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert integration.connected
        assert not integration._io_lock.locked()
    peripheral.write_gatt_char.assert_not_awaited()
    await hass.services.async_call(DOMAIN, "stop_all", {}, blocking=True)
    assert integration.state.heat_state is False


@pytest.mark.parametrize("action", WAIT_TIMEOUTS)
async def test_wait_exits_when_entry_unloads(call, integration, hass, entry, action, peripheral):
    if action != "wait_until_connected":
        peripheral.values[UUID_TEMP] = (1500).to_bytes(2, "little")
        await connect_manager(integration)
    waiter = asyncio.create_task(call(action))
    await drain()
    assert not waiter.done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(HomeAssistantError):
        await asyncio.wait_for(waiter, 2)


async def test_target_changes_while_initial_read_queued(call, integration, peripheral):
    await connect_manager(integration)
    async with integration._io_lock:
        waiter = asyncio.create_task(call("wait_for_temperature", timeout=1))
        await drain()
        peripheral.values[UUID_HEATER_SETPOINT] = (1750).to_bytes(2, "little")
    await drain()
    await integration._read_temperature()
    with pytest.raises(HomeAssistantError, match="target changed"):
        await waiter


@pytest.mark.parametrize("change", [False, True])
async def test_wait_for_current_target_checks_fresh_value(call, integration, peripheral, change):
    await connect_manager(integration)
    waiter = asyncio.create_task(call("wait_for_temperature"))
    await drain()
    assert not waiter.done()
    if change:
        peripheral.values[UUID_HEATER_SETPOINT] = (1810).to_bytes(2, "little")
    await integration._read_temperature()
    if change:
        with pytest.raises(HomeAssistantError, match="target changed"):
            await waiter
    else:
        await waiter
    peripheral.write_gatt_char.assert_not_awaited()


@pytest.mark.parametrize("notify_only", [False, True])
async def test_wait_for_off_rejects_stale_and_unknown_states(
    call, integration, peripheral, notify_only
):
    if notify_only:
        peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    # On readable firmware HA still shows OFF but the panel just started heat.
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
    tasks = [asyncio.create_task(call("wait_until_outputs_off")) for _ in range(2)]
    await drain()
    assert all(not task.done() for task in tasks)
    assert not integration._io_lock.locked()
    report(peripheral, 0)
    await asyncio.wait_for(asyncio.gather(*tasks), 2)
    await call("wait_until_outputs_off")
    peripheral.write_gatt_char.assert_not_awaited()


async def test_wait_permission_includes_both_outputs(hass, integration, call, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    user = MockUser().add_to_hass(hass)
    heat = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"volcano_heat_status_{integration.bt_address}"
    )
    user.mock_policy({CAT_ENTITIES: {"entity_ids": {heat: {POLICY_READ: True}}}})
    with pytest.raises(Unauthorized):
        await call("wait_until_outputs_off", context=Context(user_id=user.id))
    await hass.auth.async_create_user("Owner")
    viewer = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_READ_ONLY])
    await call("wait_until_outputs_off", context=Context(user_id=viewer.id))
