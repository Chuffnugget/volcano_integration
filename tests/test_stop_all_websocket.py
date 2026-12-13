"""A dashboard can leave after sending Stop all, including just after a script start."""

import asyncio

import pytest
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEAT_OFF,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
)

from .conftest import connect_manager, drain


@pytest.mark.parametrize("pause_at", ["script_stop", "heat_write"])
async def test_stop_all_finishes_after_websocket_closes_during_shutdown(
    hass, hass_ws_client, entry, integration, peripheral, monkeypatch, pause_at
):
    """Back-to-back websocket requests stop a nonblocking script and both outputs."""
    assert await async_setup_component(hass, "trace", {})
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "volcano_session": {
                    "alias": "Volcano websocket session",
                    "mode": "queued",
                    "sequence": [
                        {"event": "volcano_websocket_started"},
                        {
                            "wait_for_trigger": [
                                {"platform": "event", "event_type": "volcano_websocket_continue"}
                            ]
                        },
                        {"event": "volcano_websocket_finished"},
                    ],
                }
            }
        },
    )
    script = hass.data["script"].get_entity("script.volcano_session")
    events = []

    @callback
    def record(event):
        events.append(event.event_type)

    hass.bus.async_listen("volcano_websocket_started", record)
    hass.bus.async_listen("volcano_websocket_finished", record)

    peripheral.values[UUID_PUMP_NOTIFICATIONS] = (HEATER_ENABLED_MASK | PUMP_ENABLED_MASK).to_bytes(
        2, "little"
    )
    await connect_manager(integration)
    assert integration.state.heat_state is True
    assert integration.state.pump_state is True
    device = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)[0]
    paused = asyncio.Event()
    release = asyncio.Event()
    outputs_written = asyncio.Event()
    writes = []

    async def write(characteristic, data, **kwargs):
        if pause_at == "heat_write" and characteristic.uuid == UUID_HEAT_OFF:
            paused.set()
            await release.wait()
        await peripheral.write(characteristic, data, **kwargs)
        writes.append(characteristic.uuid)
        if characteristic.uuid == UUID_PUMP_OFF:
            outputs_written.set()

    peripheral.write_gatt_char.side_effect = write
    turn_off = script.async_turn_off

    async def stop_script(**kwargs):
        paused.set()
        await release.wait()
        await turn_off(**kwargs)

    if pause_at == "script_stop":
        monkeypatch.setattr(script, "async_turn_off", stop_script)

    # The shared integration fixture skips dependency setup, including HTTP.
    assert await asyncio.wait_for(async_setup_component(hass, "http", {}), 3)
    client = await asyncio.wait_for(hass_ws_client(hass), 3)
    try:
        # Do not receive the start response or wait for a state change between requests.
        await client.send_json(
            {
                "id": 1,
                "type": "call_service",
                "domain": "script",
                "service": "turn_on",
                "service_data": {"entity_id": script.entity_id},
            }
        )
        await client.send_json(
            {
                "id": 2,
                "type": "call_service",
                "domain": DOMAIN,
                "service": "stop_all",
                "service_data": {"device_id": device.id, "entity_id": [script.entity_id]},
            }
        )
        await asyncio.wait_for(paused.wait(), 3)
        start_response = await asyncio.wait_for(client.receive_json(), 3)
        assert start_response["id"] == 1
        assert start_response["success"]
        assert events == ["volcano_websocket_started"]
        assert not outputs_written.is_set()
        if pause_at == "script_stop":
            assert script.script.is_running

        # The stop request has reached HA, but its script cancellation or first OFF
        # write is still blocked when the dashboard websocket goes away.
        await asyncio.wait_for(client.close(), 3)
        release.set()
        await asyncio.wait_for(outputs_written.wait(), 3)
        await asyncio.wait_for(hass.async_block_till_done(), 3)

        assert writes == [UUID_HEAT_OFF, UUID_PUMP_OFF]
        assert not script.script.is_running
        assert hass.states.get(script.entity_id).state == "off"
        assert hass.states.get(script.entity_id).attributes["current"] == 0
        assert integration.state.heat_state is False
        assert integration.state.pump_state is False
        assert integration.connected
        peripheral.disconnect.assert_not_awaited()

        hass.bus.async_fire("volcano_websocket_continue")
        await drain()
        assert events == ["volcano_websocket_started"]
        assert writes == [UUID_HEAT_OFF, UUID_PUMP_OFF]
    finally:
        release.set()
        await asyncio.wait_for(client.close(), 3)
        await asyncio.wait_for(turn_off(), 3)
