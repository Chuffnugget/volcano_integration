"""Automatic screen updates must yield to shutdown, including on slow proxies."""

import asyncio

import pytest

from custom_components.volcano_integration.const import (
    DOMAIN,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEAT_OFF,
    UUID_LED_BRIGHTNESS,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
)

from .conftest import connect_manager
from .test_standby import expire_countdown


@pytest.mark.parametrize("action", ["stop_all", "disconnect"])
@pytest.mark.parametrize("accepted", [True, False])
async def test_stalled_display_wake_yields_to_off(hass, integration, peripheral, action, accepted):
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    await connect_manager(integration)
    integration.standby.configure(enabled=True)
    await expire_countdown(hass, integration.standby)
    assert integration.standby.status == "Standby"
    started = asyncio.Event()
    cancelled = asyncio.Event()
    off = []

    async def stall_first_led_write(characteristic, data, **kwargs):
        uuid = characteristic.uuid
        if uuid == UUID_LED_BRIGHTNESS and not started.is_set():
            if accepted:
                await peripheral.write(characteristic, data, **kwargs)
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        if uuid in (UUID_HEAT_OFF, UUID_PUMP_OFF):
            assert cancelled.is_set()
            off.append(uuid)
        await peripheral.write(characteristic, data, **kwargs)

    peripheral.write_gatt_char.side_effect = stall_first_led_write
    await hass.services.async_call(DOMAIN, "heat_on", {}, blocking=True)
    await asyncio.wait_for(started.wait(), 2)
    async with asyncio.timeout(2):
        await hass.services.async_call(DOMAIN, action, {}, blocking=True)
    assert off == [UUID_HEAT_OFF, UUID_PUMP_OFF]
    assert peripheral.values[UUID_PUMP_NOTIFICATIONS] == bytes(2)
    assert int.from_bytes(peripheral.values[UUID_AUTO_SHUT_OFF_SETTING], "little") == 1800
    assert integration.standby.active_brightness == 20
