"""Per-automation trigger settings, from HA validation to confirmed BLE readings."""

import logging

import pytest
import voluptuous as vol
from homeassistant.components.device_automation import (
    DeviceAutomationType,
    _async_get_device_automation_capabilities,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import trigger
from homeassistant.helpers.translation import async_get_translations
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.volcano_integration import device_trigger
from custom_components.volcano_integration.const import (
    DOMAIN,
    HEATER_ENABLED_MASK,
    PUMP_ENABLED_MASK,
    UUID_HEATER_SETPOINT,
    UUID_PUMP_NOTIFICATIONS,
    UUID_TEMP,
)

from .conftest import connect_manager, drain
from .test_standby import report

BELOW = "temperature_below_target"
STABLE = "temperature_stable"


@pytest.fixture
def config(hass, integration, entry):
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return {"platform": "device", "device_id": device.id, "domain": DOMAIN}


@pytest.fixture
def watch(hass, config):
    async def attach(kind, **options):
        calls = []

        async def record(variables, context):
            calls.append(variables["trigger"]["event"].data)

        validated = await trigger.async_validate_trigger_config(
            hass, [{**config, "type": kind, **options}]
        )
        remove = await trigger.async_initialize_triggers(
            hass, validated, record, "automation", "Temperature", logging.log
        )
        assert remove
        return calls, remove

    return attach


@pytest.fixture
async def sample(integration, peripheral):
    await connect_manager(integration)
    await drain()

    async def publish(value):
        peripheral.values[UUID_TEMP] = round(value * 10).to_bytes(2, "little")
        await integration._read_temperature()
        await drain()

    return publish


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (BELOW, {"gap": 5, "unit": "°C"}),
        (STABLE, {"duration": 30, "unit": "°C", "tolerance": 1}),
    ],
)
async def test_editor_schema(hass, config, kind, expected):
    rule = {**config, "type": kind}
    fields = await _async_get_device_automation_capabilities(
        hass, DeviceAutomationType.TRIGGER, rule
    )
    assert {f["name"] for f in fields["extra_fields"]} == expected.keys()
    labels = await async_get_translations(hass, "en", "device_automation", [DOMAIN])
    for field in expected:
        assert labels[f"component.{DOMAIN}.device_automation.extra_fields.{field}"]
    validated = await device_trigger.async_validate_trigger_config(hass, rule)
    assert expected.items() <= validated.items()


@pytest.mark.parametrize(
    ("kind", "options"),
    [
        (STABLE, {"duration": 0}),
        (STABLE, {"duration": 1.5}),
        (STABLE, {"tolerance": float("nan")}),
        (BELOW, {"gap": False}),
        (BELOW, {"gap": -1}),
        (BELOW, {"unit": "kelvin"}),
        ("connected", {"gap": 2}),
    ],
)
async def test_reject_invalid_limits(hass, config, kind, options):
    with pytest.raises(vol.Invalid):
        await device_trigger.async_validate_trigger_config(
            hass, {**config, "type": kind, **options}
        )


@pytest.mark.parametrize(
    ("kind", "before", "after"),
    [(BELOW, 170, 160), (STABLE, 170, 170), ("target_temperature_reached", 165, 170)],
)
async def test_sample_expires_while_verifying_target(
    watch, sample, integration, freezer, kind, before, after
):
    calls, remove = await watch(kind, **({"duration": 1} if kind == STABLE else {}))
    try:
        await sample(before)
        freezer.tick(1)
        async with integration._io_lock:
            await sample(after)
            assert not calls
            freezer.tick(7)
        await drain()
        assert not calls
    finally:
        remove()


@pytest.mark.parametrize("targets", [(171, 170), (172, 171), (172, 170, 171)])
async def test_lower_target_needs_a_new_baseline_after_intermediate_edits(
    hass, watch, sample, peripheral, targets
):
    await sample(169.9)
    calls, remove = await watch("target_temperature_reached")
    try:
        target = targets[-1]
        for index, value in enumerate(targets):
            if index == 1:
                # The device crosses the final target before HA lowers the setpoint.
                peripheral.values[UUID_TEMP] = (target * 10 + 1).to_bytes(2, "little")
            await hass.services.async_call(
                DOMAIN,
                "set_temperature",
                {"temperature": value, "wait_until_reached": False},
                blocking=True,
            )
        await sample(target + 0.1)
        assert not calls
        await sample(target - 0.1)
        await sample(target)
        assert [(e["target"], e["temperature"]) for e in calls] == [(target, target)]
    finally:
        remove()


@pytest.mark.parametrize("off_report", [0, PUMP_ENABLED_MASK])
async def test_panel_start_after_fresh_heat_off_cannot_claim_an_earlier_crossing(
    watch, integration, peripheral, off_report
):
    peripheral.notify_only(UUID_PUMP_NOTIFICATIONS)
    peripheral.values[UUID_TEMP] = (1699).to_bytes(2, "little")
    await connect_manager(integration)
    await drain()
    report(peripheral, 0)
    calls, remove = await watch("target_temperature_reached")

    async def start_during_verification(uuid):
        if uuid == UUID_HEATER_SETPOINT:
            assert integration.state.current_temperature == 170.1
            report(peripheral, off_report)
            report(peripheral, off_report | HEATER_ENABLED_MASK)
        return await peripheral.read(uuid)

    try:
        peripheral.read_gatt_char.side_effect = start_during_verification
        peripheral.values[UUID_TEMP] = (1701).to_bytes(2, "little")
        await integration._read_temperature()
        await drain()
        assert integration.state.heat_state is True
        assert not calls
        peripheral.read_gatt_char.side_effect = peripheral.read
        for temperature in (1701, 1699, 1700):
            peripheral.values[UUID_TEMP] = temperature.to_bytes(2, "little")
            await integration._read_temperature()
            await drain()
        assert [event["temperature"] for event in calls] == [170]
    finally:
        remove()


async def test_poll_only_panel_start_can_confirm_first_reading_from_cold(
    watch, integration, peripheral
):
    peripheral.properties[UUID_PUMP_NOTIFICATIONS] = ["read"]
    peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
    peripheral.values[UUID_TEMP] = bytes.fromhex("ffff")
    await connect_manager(integration)
    await drain()
    calls, remove = await watch("target_temperature_reached")
    try:
        await integration.set_heater_temperature(40)
        peripheral.values[UUID_TEMP] = (400).to_bytes(2, "little")
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = HEATER_ENABLED_MASK.to_bytes(2, "little")
        async with integration._io_lock:
            # Polling learns of the start just after sampling the temperature.
            await integration._poll_sensors()
        await drain()
        assert [(e["target"], e["temperature"]) for e in calls] == [(40, 40)]
    finally:
        remove()


async def test_crossing_is_per_rule_and_uses_temperature_differences(watch, sample):
    await sample(160)
    first, stop_first = await watch(BELOW, gap=9, unit="°F")
    second, stop_second = await watch(BELOW, gap=10)
    try:
        for temperature in [160, 159, 169, 165.1]:
            await sample(temperature)
        assert first == second == []
        for temperature in [165, 164, 160, 159, 170, 165]:
            await sample(temperature)
        assert [event["temperature"] for event in first] == [165, 165]
        assert [event["temperature"] for event in second] == [160]
        assert first[0]["target"] == 170
        assert first[0]["unit"] == "°F"
    finally:
        stop_first()
        stop_second()


async def test_first_sample_after_connect_and_attach(watch, integration, peripheral):
    before, stop_before = await watch(BELOW)
    await connect_manager(integration)
    await drain()
    after, stop_after = await watch(BELOW)
    try:
        peripheral.values[UUID_TEMP] = (1640).to_bytes(2, "little")
        await integration._read_temperature()
        await drain()
        assert len(before) == len(after) == 1
    finally:
        stop_before()
        stop_after()


async def test_temperature_rules_attach_before_entry_setup(hass, entry, watch, peripheral, freezer):
    assert await hass.config_entries.async_unload(entry.entry_id)
    below, stop_below = await watch(BELOW)
    stable, stop_stable = await watch(STABLE, duration="1")
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        manager = await connect_manager(entry.runtime_data)
        await drain()
        freezer.tick(1)
        await manager._read_temperature()
        await drain()
        assert [(e["tolerance"], e["duration"], e["unit"]) for e in stable] == [(1, 1, "°C")]

        peripheral.values[UUID_TEMP] = (1650).to_bytes(2, "little")
        await manager._read_temperature()
        await drain()
        assert [(e["gap"], e["unit"]) for e in below] == [(5, "°C")]
    finally:
        stop_below()
        stop_stable()


@pytest.mark.parametrize(
    ("target", "age", "expected"),
    [(169, 0, [168]), (169, 6, []), (171, 0, [])],
)
async def test_first_drop_after_target_change(
    watch, sample, integration, peripheral, freezer, target, age, expected
):
    calls, remove = await watch(BELOW, gap=1)
    try:
        await sample(170)
        # Keep the background poll from supplying a second baseline.
        async with integration._io_lock:
            freezer.tick(age)
            peripheral.values[UUID_HEATER_SETPOINT] = (target * 10).to_bytes(2, "little")
            await integration._read_setpoint()
            assert not calls
            await sample(168)
        await drain()
        await sample(167)
        assert [event["temperature"] for event in calls] == expected
    finally:
        remove()


async def test_recheck_target_and_cancel_pending_crossing(watch, sample, integration, peripheral):
    calls, remove = await watch(BELOW)
    await sample(170)
    peripheral.values[UUID_HEATER_SETPOINT] = (1600).to_bytes(2, "little")
    await sample(164)
    assert not calls
    async with integration._io_lock:
        await sample(166)
        await sample(154)
        remove()
    await drain()
    assert not calls


@pytest.mark.parametrize(
    ("kind", "before", "crossing"), [(BELOW, 170, 165), ("target_temperature_reached", 169, 170)]
)
@pytest.mark.parametrize("retry", ["same", "unknown", "retarget", "expired", "missing_sample"])
async def test_interrupted_crossing_needs_a_fresh_sample_and_the_same_target(
    watch, sample, integration, peripheral, freezer, monkeypatch, kind, before, crossing, retry
):
    calls, remove = await watch(kind)
    try:
        await sample(before)
        with monkeypatch.context() as patch:
            if retry == "unknown":
                # A malformed setpoint clears the reading until the next good read.
                patch.setitem(peripheral.values, UUID_HEATER_SETPOINT, b"")
            else:

                async def timeout():
                    raise TimeoutError

                patch.setattr(integration, "_read_setpoint", timeout)
            await sample(crossing)
            assert not calls

        await integration.set_led_brightness(55)
        await drain()
        assert not calls
        if retry == "retarget":
            # The new target would also match the last reading.
            target = 171 if kind == BELOW else 169
            peripheral.values[UUID_HEATER_SETPOINT] = (target * 10).to_bytes(2, "little")
        elif retry == "expired":
            freezer.tick(6)
        elif retry == "missing_sample":
            integration._publish(current_temperature=None)
        await sample(crossing)
        await sample(crossing)
        expected = [crossing] if retry in ("same", "unknown") else []
        assert [event["temperature"] for event in calls] == expected
    finally:
        remove()


async def test_stability_needs_continuous_fresh_samples(watch, sample, freezer, integration):
    calls, remove = await watch(STABLE, duration=3, tolerance=1.8, unit="°F")
    try:
        await sample(170)
        freezer.tick(7)
        await sample(170)
        freezer.tick(2)
        await sample(171.1)
        await sample(169)
        freezer.tick(2)
        await sample(170)
        integration._publish(current_temperature=None)
        await sample(170)
        freezer.tick(2)
        await sample(170)
        assert not calls
        freezer.tick(1)
        await sample(170)
        freezer.tick(3)
        await sample(170)
        assert [event["temperature"] for event in calls] == [170]
        await sample(172)
        await sample(170)
        freezer.tick(3)
        await sample(171)
        assert len(calls) == 2
    finally:
        remove()


async def test_stability_rechecks_heater_and_target(watch, sample, freezer, peripheral):
    calls, remove = await watch(STABLE, duration=1)
    try:
        await sample(170)
        freezer.tick(1)
        peripheral.values[UUID_HEATER_SETPOINT] = (1800).to_bytes(2, "little")
        await sample(170)
        await sample(180)
        peripheral.values[UUID_PUMP_NOTIFICATIONS] = bytes(2)
        freezer.tick(1)
        await sample(180)
        assert not calls
    finally:
        remove()


async def test_subscription_survives_reload_without_crossing_devices(
    hass, integration, entry, peripheral, watch
):
    second = MockConfigEntry(domain=DOMAIN, version=2, data={"bt_address": "AA:BB:CC:DD:EE:FD"})
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    (other,) = dr.async_entries_for_config_entry(dr.async_get(hass), second.entry_id)
    calls, remove = await watch(BELOW)
    other_calls, remove_other = await watch(BELOW, device_id=other.id)
    try:
        await connect_manager(integration)
        assert await hass.config_entries.async_reload(entry.entry_id)
        peripheral.values[UUID_TEMP] = (1600).to_bytes(2, "little")
        reloaded = await connect_manager(entry.runtime_data)
        await drain()
        assert not calls
        for value in [1700, 1600]:
            peripheral.values[UUID_TEMP] = value.to_bytes(2, "little")
            await reloaded._read_temperature()
        await drain()
        assert len(calls) == 1
        assert not other_calls
    finally:
        remove()
        remove_other()
        await hass.config_entries.async_unload(second.entry_id)
