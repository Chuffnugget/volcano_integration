"""Check Stop all across slow cancellation and entry reloads."""

import asyncio

import pytest
from homeassistant.core import CoreState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_HEAT_OFF,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
)
from custom_components.volcano_integration.events import EVENT_TYPE

from .conftest import connect_manager, drain


async def _start_workflow(hass, workflow, cleaning, release):
    """Start a real HA run whose cancellation cleanup waits for the test."""
    started = asyncio.Event()

    async def slow_action(call):
        started.set()
        try:
            await release.wait()
        finally:
            cleaning.set()
            await release.wait()

    hass.services.async_register("demo", "slow_action", slow_action)
    assert await async_setup_component(hass, "trace", {})
    entity_id = f"{workflow}.session"
    target = {"entity_id": entity_id}
    sequence = [{"action": "demo.slow_action"}]
    if workflow == "script":
        config = {"script": {"session": {"sequence": sequence}}}
        assert await async_setup_component(hass, "script", config)
        await hass.services.async_call("script", "turn_on", target, blocking=True)
    else:
        config = {
            "alias": "Session",
            "trigger": [{"platform": "event", "event_type": "volcano_start"}],
            "action": sequence,
        }
        assert await async_setup_component(hass, "automation", {"automation": [config]})
        await hass.async_block_till_done()
        hass.bus.async_fire("volcano_start")
    await asyncio.wait_for(started.wait(), 2)
    return entity_id


@pytest.mark.parametrize(
    ("workflow", "service"),
    [("script", "stop_all"), ("automation", "stop_all"), ("automation", "stop_automation_runs")],
)
async def test_slow_cleanup_does_not_block_shutdown(
    hass, integration, peripheral, monkeypatch, workflow, service
):
    """Keep the original cleanup running without issuing a delayed second stop."""
    monkeypatch.setattr(
        "custom_components.volcano_integration.stop_automation_runs.STOP_PHASE_TIMEOUT", 0.05
    )
    hass.set_state(CoreState.running)
    await connect_manager(integration)
    cleaning, release = asyncio.Event(), asyncio.Event()
    expected = [UUID_HEAT_OFF, UUID_PUMP_OFF] if service == "stop_all" else []
    try:
        entity_id = await _start_workflow(hass, workflow, cleaning, release)
        target = {"entity_id": entity_id}
        with pytest.raises(HomeAssistantError, match=f"{entity_id}: timed out"):
            await asyncio.wait_for(
                hass.services.async_call(DOMAIN, service, target, blocking=True), 2
            )
        assert cleaning.is_set()
        writes = [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list]
        assert writes == expected
    finally:
        release.set()
        await asyncio.wait_for(hass.async_block_till_done(), 2)
    assert hass.states.get(entity_id).state == ("off" if workflow == "script" else "on")
    assert hass.states.get(entity_id).attributes["current"] == 0
    assert peripheral.write_gatt_char.await_count == len(expected)


@pytest.mark.parametrize("workflow", ["script", "automation"])
@pytest.mark.parametrize("transition", ["disconnect", "new_session", "lost_link"])
async def test_stop_all_stays_with_the_session_that_requested_it(
    hass, integration, peripheral, workflow, transition
):
    hass.set_state(CoreState.running)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(integration)
    events = async_capture_events(hass, EVENT_TYPE)
    cleaning, release = asyncio.Event(), asyncio.Event()
    entity_id = await _start_workflow(hass, workflow, cleaning, release)
    stop = asyncio.create_task(
        hass.services.async_call(DOMAIN, "stop_all", {"entity_id": entity_id}, blocking=True)
    )
    try:
        await asyncio.wait_for(cleaning.wait(), 2)
        if transition == "lost_link":
            peripheral.drop()
            await drain()
        else:
            await integration.async_user_disconnect()
            assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
        if transition != "disconnect":
            await connect_manager(integration)
            await hass.services.async_call(DOMAIN, "heat_on", {}, blocking=True)
        peripheral.write_gatt_char.reset_mock()
    finally:
        release.set()

    # The old session can finish even while the new connection is busy.
    async with integration._io_lock, asyncio.timeout(2):
        if transition == "lost_link":
            with pytest.raises(HomeAssistantError, match="reconnected"):
                await stop
        else:
            await stop
    await drain()
    peripheral.write_gatt_char.assert_not_awaited()
    if transition != "disconnect":
        assert integration.state.heat_state is True
    failed = [e for e in events if e.data["type"] == "shutdown_failed"]
    assert len(failed) == (1 if transition == "lost_link" else 0)


async def _pause_connection(hass, ble):
    opening, resume = asyncio.Event(), asyncio.Event()
    connect = ble.side_effect

    async def delayed_connect(*args, **kwargs):
        opening.set()
        await resume.wait()
        return await connect(*args, **kwargs)

    ble.side_effect = delayed_connect
    await hass.services.async_call(
        DOMAIN, "connect", {"wait_until_connected": False}, blocking=True
    )
    await asyncio.wait_for(opening.wait(), 2)
    return resume


@pytest.mark.parametrize("workflow", ["script", "automation"])
@pytest.mark.parametrize("when", ["connecting", "connected"])
async def test_reload_during_workflow_cleanup_preserves_stop_all(
    hass, entry, integration, peripheral, monkeypatch, ble, workflow, when
):
    """Stop all owns the original connection before its first OFF write."""
    hass.set_state(CoreState.running)
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    resume = await _pause_connection(hass, ble)
    if when == "connected":
        resume.set()
        await integration.wait_until_connected(2)
    cleaning, release, unloading = asyncio.Event(), asyncio.Event(), asyncio.Event()
    shutdown = integration.async_shutdown
    reports = []

    async def track_shutdown():
        unloading.set()
        await shutdown()

    async def read(uuid):
        data = await peripheral.read(uuid)
        if uuid == UUID_PUMP_NOTIFICATIONS:
            reports.append((peripheral.is_connected, bytes(data)))
        return data

    monkeypatch.setattr(integration, "async_shutdown", track_shutdown)
    peripheral.read_gatt_char.side_effect = read
    try:
        entity_id = await _start_workflow(hass, workflow, cleaning, release)
        stop = asyncio.create_task(
            hass.services.async_call(DOMAIN, "stop_all", {"entity_id": entity_id}, blocking=True)
        )
        await asyncio.wait_for(cleaning.wait(), 2)
        # The link may become ready while the selected run is still cancelling.
        resume.set()
        await integration.wait_until_connected(2)
        peripheral.write_gatt_char.assert_not_awaited()
        reload_entry = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
        await asyncio.wait_for(unloading.wait(), 2)
    finally:
        resume.set()
        release.set()

    await asyncio.wait_for(reload_entry, 3)
    await asyncio.wait_for(stop, 3)
    assert hass.states.get(entity_id).attributes["current"] == 0
    assert [call.args[0].uuid for call in peripheral.write_gatt_char.await_args_list] == [
        UUID_HEAT_OFF,
        UUID_PUMP_OFF,
    ]
    assert reports[-1] == (True, bytes(2))
    peripheral.disconnect.assert_awaited_once()


async def test_reload_releases_stop_waiting_for_a_stalled_connection(
    hass, entry, integration, peripheral, ble
):
    events = async_capture_events(hass, EVENT_TYPE)
    resume = await _pause_connection(hass, ble)
    stop = asyncio.create_task(hass.services.async_call(DOMAIN, "stop_all", {}, blocking=True))
    try:
        await drain()
        assert integration._off_waiters == 1
        reload_entry = asyncio.create_task(hass.config_entries.async_reload(entry.entry_id))
        done, _ = await asyncio.wait({stop, reload_entry}, timeout=2)
    finally:
        resume.set()
    assert await reload_entry
    with pytest.raises(HomeAssistantError, match="not connected"):
        await stop
    assert done == {stop, reload_entry}
    peripheral.write_gatt_char.assert_not_awaited()
    failures = [e.data["action"] for e in events if e.data["type"] == "shutdown_failed"]
    assert failures == ["stop_all"]


async def test_reload_without_stop_all_leaves_outputs_alone(hass, entry, integration, peripheral):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes.fromhex("2020")
    await connect_manager(integration)
    await asyncio.wait_for(hass.config_entries.async_reload(entry.entry_id), 3)
    peripheral.write_gatt_char.assert_not_awaited()
    peripheral.disconnect.assert_awaited_once()
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes.fromhex("2020")


async def test_stalled_automation_does_not_skip_scripts_or_outputs(
    hass, integration, peripheral, monkeypatch, caplog
):
    monkeypatch.setattr(
        "custom_components.volcano_integration.stop_automation_runs.STOP_PHASE_TIMEOUT", 0.05
    )
    await connect_manager(integration)
    release = asyncio.Event()
    finished = asyncio.Event()
    stopped = []

    async def stalled(call):
        await release.wait()
        asyncio.current_task().add_done_callback(lambda _: finished.set())
        raise HomeAssistantError("late automation failure")

    async def stop_script(call):
        stopped.append(call.data["entity_id"])

    hass.services.async_register(DOMAIN, "stop_automation_runs", stalled)
    hass.services.async_register("script", "turn_off", stop_script)
    hass.states.async_set("script.session", "on")
    hass.states.async_set("script.unrelated", "on")
    try:
        with pytest.raises(HomeAssistantError, match="automation.slow: timed out"):
            await asyncio.wait_for(
                hass.services.async_call(
                    DOMAIN,
                    "stop_all",
                    {"entity_id": ["automation.slow", "script.session"]},
                    blocking=True,
                ),
                2,
            )
        assert stopped == ["script.session"]
        assert peripheral.write_gatt_char.await_count == 2
    finally:
        release.set()
    await asyncio.wait_for(finished.wait(), 2)
    assert "late automation failure" in caplog.text


@pytest.mark.parametrize("explicit_target", [False, True], ids=["implicit", "device_id"])
async def test_stop_all_cancels_waiting_script_during_reload(
    hass, entry, integration, peripheral, explicit_target
):
    hass.set_state(CoreState.running)
    assert await async_setup_component(hass, "trace", {})
    sequence = [
        {"wait_for_trigger": [{"platform": "event", "event_type": "volcano_resume"}]},
        {"action": f"{DOMAIN}.heat_on"},
    ]
    config = {"script": {"session": {"sequence": sequence}}}
    assert await async_setup_component(hass, "script", config)
    script = {"entity_id": "script.session"}
    target = script.copy()
    if explicit_target:
        device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
        target["device_id"] = device.id
    await hass.services.async_call("script", "turn_on", script, blocking=True)
    try:
        async with asyncio.timeout(2):
            while not hass.bus.async_listeners().get("volcano_resume"):
                await hass.async_block_till_done()
        assert await hass.config_entries.async_unload(entry.entry_id)
        if explicit_target:
            with pytest.raises(ServiceValidationError, match="Select a loaded"):
                await hass.services.async_call(
                    DOMAIN, "stop_all", {**script, "device_id": "unknown"}, blocking=True
                )
        assert hass.states.get("script.session").state == "on"
        with pytest.raises(HomeAssistantError, match="unloaded"):
            await hass.services.async_call(DOMAIN, "stop_all", target, blocking=True)
        assert hass.states.get("script.session").state == "off"
        assert not hass.bus.async_listeners().get("volcano_resume")
        assert await hass.config_entries.async_setup(entry.entry_id)
        await connect_manager(entry.runtime_data)
        hass.bus.async_fire("volcano_resume")
        await hass.async_block_till_done()
        peripheral.write_gatt_char.assert_not_awaited()
    finally:
        await hass.services.async_call("script", "turn_off", script, blocking=True)


async def test_implicit_target_reloads_during_stop(hass, entry, integration, peripheral):
    assert await hass.config_entries.async_unload(entry.entry_id)
    stopped = []

    async def stop_script(call):
        stopped.append(call.data["entity_id"])
        assert await hass.config_entries.async_setup(entry.entry_id)
        await connect_manager(entry.runtime_data)

    hass.services.async_register("script", "turn_off", stop_script)
    hass.states.async_set("script.session", "on")
    target = {"entity_id": "script.session"}
    await hass.services.async_call(DOMAIN, "stop_all", target, blocking=True)
    assert peripheral.write_gatt_char.await_count == 2
    assert stopped == ["script.session"]


async def test_implicit_stop_never_switches_to_another_volcano(
    hass, entry, integration, peripheral
):
    other = MockConfigEntry(
        domain=DOMAIN, title="Second Volcano", version=2, data={"bt_address": "11:22:33:44:55:66"}
    )
    other.add_to_hass(hass)
    stopped = []

    async def switch_loaded_entry(call):
        stopped.append(call.data["entity_id"])
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert await hass.config_entries.async_setup(other.entry_id)
        await connect_manager(other.runtime_data)

    hass.services.async_register("script", "turn_off", switch_loaded_entry)
    hass.states.async_set("script.session", "on")
    target = {"entity_id": "script.session"}
    try:
        with pytest.raises(HomeAssistantError, match="unloaded"):
            await hass.services.async_call(DOMAIN, "stop_all", target, blocking=True)
        peripheral.write_gatt_char.assert_not_awaited()
    finally:
        await hass.config_entries.async_unload(other.entry_id)

    # Neither is loaded. There is no unique target, so don't cancel any scripts.
    with pytest.raises(ServiceValidationError, match="Select a loaded"):
        await hass.services.async_call(DOMAIN, "stop_all", target, blocking=True)
    assert stopped == ["script.session"]
