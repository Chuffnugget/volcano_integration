"""Set up Volcano devices and route Home Assistant actions."""

import asyncio
import logging
from contextlib import ExitStack
from functools import partial

import voluptuous as vol
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryError,
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .bluetooth_coordinator import StopRequest, VolcanoBTManager, async_wait_for_stop
from .const import (
    BT_STATUS_CONNECTING,
    CONNECT_WAIT_TIMEOUT,
    DOMAIN,
    MAX_BRIGHTNESS,
    MAX_SHUTOFF_MINUTES,
    MIN_BRIGHTNESS,
    MIN_SHUTOFF_MINUTES,
    TEMPERATURE_TIMEOUT,
    UUID_HEAT_OFF,
    UUID_HEAT_ON,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
)
from .events import VolcanoEvents
from .protocol import normalize_setpoint
from .stop_automation_runs import (
    SERVICE_STOP_AUTOMATION_RUNS,
    STOP_AUTOMATION_RUNS_SCHEMA,
    async_stop_automation_runs,
    async_stop_selected_runs,
)
from .temperature_triggers import subscribe_samples

_LOGGER = logging.getLogger(__name__)
type VolcanoConfigEntry = ConfigEntry[VolcanoBTManager]


def _number(value: float | str) -> float:
    """Accept numeric template results without turning False into 0% brightness."""
    if isinstance(value, bool):
        raise vol.Invalid("Expected a number, got a boolean")
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError) as err:
        raise vol.Invalid("Expected a number") from err


def _whole_number(minimum: int, maximum: int) -> vol.All:
    """Check bounds before rounding settings and timeout seconds to the nearest integer."""
    return vol.All(_number, vol.Range(min=minimum, max=maximum), round)


def _pump_seconds(value: float | str) -> int:
    seconds = _number(value)
    if not seconds.is_integer() or not 1 <= seconds <= 300:
        raise vol.Invalid("Choose a whole number of seconds from 1 to 300")
    return int(seconds)


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.SWITCH, Platform.SELECT]
TARGET_SCHEMA = {vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string])}
DISPLAY_ACTIONS = ("wake_display", "enter_standby", "restart_standby_countdown")
WAIT_TIMEOUTS = {
    "wait_until_connected": CONNECT_WAIT_TIMEOUT,
    "wait_for_temperature": TEMPERATURE_TIMEOUT,
    "wait_until_outputs_off": 300,
}
SERVICE_SCHEMAS = {
    **{action: vol.Schema(TARGET_SCHEMA) for action in DISPLAY_ACTIONS},
    **{
        action: vol.Schema(
            {**TARGET_SCHEMA, vol.Optional("timeout", default=seconds): _whole_number(1, 900)}
        )
        for action, seconds in WAIT_TIMEOUTS.items()
    },
    SERVICE_STOP_AUTOMATION_RUNS: STOP_AUTOMATION_RUNS_SCHEMA,
    "stop_all": vol.Schema(
        {
            **TARGET_SCHEMA,
            vol.Optional("entity_id", default=list): vol.All(
                cv.entity_ids, [vol.Match(r"^(?:script|automation)\.")]
            ),
        }
    ),
    "connect": vol.Schema(
        {
            **TARGET_SCHEMA,
            vol.Optional("wait_until_connected", default=True): cv.boolean,
            vol.Optional("timeout", default=CONNECT_WAIT_TIMEOUT): _whole_number(1, 900),
        }
    ),
    "disconnect": vol.Schema(TARGET_SCHEMA),
    "run_pump": vol.Schema({**TARGET_SCHEMA, vol.Optional("seconds", default=5): _pump_seconds}),
    "set_temperature": vol.Schema(
        {
            **TARGET_SCHEMA,
            vol.Required("temperature"): vol.All(_number, normalize_setpoint),
            vol.Optional("wait_until_reached", default=True): cv.boolean,
        }
    ),
    "set_led_brightness": vol.Schema(
        {
            **TARGET_SCHEMA,
            vol.Required("brightness", default=20): _whole_number(MIN_BRIGHTNESS, MAX_BRIGHTNESS),
        }
    ),
    "set_auto_shutoff_setting": vol.Schema(
        {
            **TARGET_SCHEMA,
            vol.Required("minutes", default=30): _whole_number(
                MIN_SHUTOFF_MINUTES, MAX_SHUTOFF_MINUTES
            ),
        }
    ),
}
COMMANDS = {
    "pump_on": (UUID_PUMP_ON, b"\x01"),
    "pump_off": (UUID_PUMP_OFF, b"\x00"),
    "heat_on": (UUID_HEAT_ON, b"\x01"),
    "heat_off": (UUID_HEAT_OFF, b"\x00"),
}
SERVICE_ENTITIES = {
    "connect": ((Platform.BUTTON, "connect_button"),),
    "disconnect": ((Platform.BUTTON, "disconnect_button"),),
    "heat_on": ((Platform.BUTTON, "heat_on_button"),),
    "heat_off": ((Platform.BUTTON, "heat_off_button"),),
    "pump_on": ((Platform.BUTTON, "pump_on_button"),),
    "pump_off": ((Platform.BUTTON, "pump_off_button"),),
    "run_pump": ((Platform.BUTTON, "pump_on_button"), (Platform.BUTTON, "pump_off_button")),
    "set_temperature": ((Platform.NUMBER, "heater_temperature_setpoint"),),
    "set_led_brightness": ((Platform.NUMBER, "led_brightness_number"),),
    "set_auto_shutoff_setting": ((Platform.NUMBER, "auto_shutoff_minutes"),),
    **{
        action: ((Platform.NUMBER, "led_brightness_number"), (Platform.SWITCH, "auto_standby"))
        for action in DISPLAY_ACTIONS
    },
    "wait_until_connected": ((Platform.SENSOR, "bt_status"),),
    "wait_for_temperature": (
        (Platform.SENSOR, "current_temperature"),
        (Platform.NUMBER, "heater_temperature_setpoint"),
    ),
    "wait_until_outputs_off": ((Platform.SENSOR, "heat_status"), (Platform.SENSOR, "pump_status")),
}


def _resolve_entry_id(hass: HomeAssistant, call: ServiceCall) -> str:
    """Select once, including the sole configured Volcano during a Stop all reload."""
    managers = hass.data.get(DOMAIN, {})
    device_ids = call.data.get("device_id")
    entry_ids = None
    if device_ids is not None:
        if len(device_ids) != 1:
            raise ServiceValidationError("Select exactly one Volcano device")
        device = dr.async_get(hass).async_get(device_ids[0])
        entry_ids = ()
        if device is not None:
            # HA 2026.8 assigns each device to one entry; older HA exposes a set.
            entry_ids = (
                (device.config_entry_id,)
                if hasattr(device, "config_entry_id")
                else device.config_entries
            )
    elif call.service not in ("heat_off", "pump_off", "stop_all"):
        # A reload must never redirect an untargeted command to another device.
        # Keep emergency OFF available when only one Volcano is loaded.
        entry_ids = [entry.entry_id for entry in hass.config_entries.async_entries(DOMAIN)]
        if len(entry_ids) != 1:
            raise ServiceValidationError("Select a loaded Volcano device with device_id")
    matches = [key for key in managers if entry_ids is None or key in entry_ids]
    if not matches and call.service == "stop_all":
        # A registered Volcano can still have active HA workflows during reload.
        matches = [
            entry.entry_id
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry_ids is None or entry.entry_id in entry_ids
        ]
    if len(matches) != 1:
        raise ServiceValidationError("Select a loaded Volcano device with device_id")
    return matches[0]


async def _async_check_permission(
    hass: HomeAssistant, call: ServiceCall, manager: VolcanoBTManager, service: str
) -> None:
    """Apply the corresponding entity's permissions to this device's action."""
    if call.context.user_id is None:
        # Automations and other internal calls may not have a user context.
        return
    policy = POLICY_READ if service in WAIT_TIMEOUTS else POLICY_CONTROL
    user = await hass.auth.async_get_user(call.context.user_id)
    if user is None:
        raise UnknownUser(context=call.context, permission=policy)
    registry = er.async_get(hass)
    for platform, key in SERVICE_ENTITIES[service]:
        entity_id = registry.async_get_entity_id(
            platform, DOMAIN, f"volcano_{key}_{manager.bt_address}"
        )
        if (
            not user.is_active
            or entity_id is None
            or not user.permissions.check_entity(entity_id, policy)
        ):
            raise Unauthorized(
                context=call.context,
                entity_id=entity_id,
                perm_category=CAT_ENTITIES,
                permission=policy,
            )


async def _async_stop_all(
    hass: HomeAssistant,
    call: ServiceCall,
    entry_id: str,
    address: str | None,
    manager: VolcanoBTManager | None,
    request: StopRequest | None,
) -> None:
    """Cancel selected runs before the OFF writes, independently of the dashboard."""
    errors = await async_stop_selected_runs(hass, call)
    # A call made while the entry was offline can find it connected after cleanup.
    # A call accepted on a live connection must finish on that same manager.
    if manager is None:
        manager = hass.data[DOMAIN].get(entry_id)
    if manager is None or manager.bt_address != address:
        errors.append("Volcano is unloaded. Check heat and air on the device.")
        raise HomeAssistantError("; ".join(errors))
    allowed = []
    for service in ("heat_off", "pump_off"):
        try:
            await _async_check_permission(hass, call, manager, service)
            allowed.append(service)
        except (Unauthorized, UnknownUser):
            errors.append(f"{service}: no control permission")

    try:
        if len(allowed) == 2:
            await manager.async_stop_outputs(request=request)
        elif allowed:
            await manager.write_gatt_command(*COMMANDS[allowed[0]], stop_request=request)
    except HomeAssistantError as err:
        errors.append(str(err))
    if errors:
        raise HomeAssistantError("; ".join(errors))


async def _handle_service(hass: HomeAssistant, call: ServiceCall) -> None:
    if call.service == SERVICE_STOP_AUTOMATION_RUNS:
        await async_stop_automation_runs(hass, call)
        return
    entry_id = _resolve_entry_id(hass, call)
    if call.service == "stop_all":
        entry = hass.config_entries.async_get_entry(entry_id)
        address = entry.data.get("bt_address") if entry is not None else None
        manager = hass.data[DOMAIN].get(entry_id)
        if (
            manager is not None
            and not manager.connected
            and manager.state.bt_status != BT_STATUS_CONNECTING
        ):
            manager = None
        request = manager.capture_stop_request() if manager is not None else None
        # The caller can disappear mid-shutdown or be one of the scripts being stopped.
        operation = hass.async_create_task(
            _async_stop_all(hass, call, entry_id, address, manager, request), "Volcano stop all"
        )
        # Bluetooth can finish connecting while the selected runs are cancelling.
        if manager is not None:
            manager.async_track_stop(operation)
        await async_wait_for_stop(operation)
        return
    manager = hass.data[DOMAIN][entry_id]
    request = manager.capture_stop_request() if call.service in ("heat_off", "pump_off") else None
    # A stop or reconnect can finish while HA is checking the caller's permissions.
    start_revision = None
    if call.service == "run_pump":
        start_revision = manager.pump_revision
    elif call.service in ("heat_on", "pump_on"):
        start_revision = manager.start_revision(COMMANDS[call.service][0])
    await _async_check_permission(hass, call, manager, call.service)
    if call.service in DISPLAY_ACTIONS:
        await manager.standby.async_display_action(call.service)
    elif call.service == "wait_until_connected":
        await manager.wait_until_connected(call.data["timeout"], wait_for_request=True)
    elif call.service == "wait_for_temperature":
        await manager.wait_for_current_target(call.data["timeout"])
    elif call.service == "wait_until_outputs_off":
        await manager.wait_until_outputs_off(call.data["timeout"])
    elif call.service == "connect":
        await manager.async_user_connect()
        if call.data["wait_until_connected"]:
            await manager.wait_until_connected(timeout=call.data["timeout"])
    elif call.service == "disconnect":
        await manager.async_user_disconnect()
    elif call.service == "run_pump":
        await manager.async_run_pump(call.data["seconds"], revision=start_revision)
    elif call.service in COMMANDS:
        uuid, payload = COMMANDS[call.service]
        await manager.write_gatt_command(
            uuid, payload, stop_request=request, start_revision=start_revision
        )
    elif call.service == "set_temperature":
        await manager.set_heater_temperature(
            call.data["temperature"], wait=call.data["wait_until_reached"]
        )
    elif call.service == "set_led_brightness":
        await manager.set_led_brightness(call.data["brightness"])
    elif call.service == "set_auto_shutoff_setting":
        await manager.set_auto_shutoff_setting(call.data["minutes"])


async def async_setup_frontend(hass: HomeAssistant, config: dict | None = None) -> None:
    """Keep optional frontend imports and failures outside device setup."""
    if config is not None:
        from homeassistant.setup import async_setup_component

        # Frontend owns HTTP and Lovelace dependencies. A failed dashboard must
        # not prevent this integration's services and device entities loading.
        if not await async_setup_component(hass, "frontend", config):
            raise RuntimeError("Home Assistant frontend is unavailable")

    from .frontend import async_setup_frontend as setup_frontend

    await setup_frontend(hass)


async def _async_setup_optional_frontend(hass: HomeAssistant, config: dict | None = None) -> None:
    try:
        if config is None:
            await async_setup_frontend(hass)
        else:
            await async_setup_frontend(hass, config)
    except Exception:
        _LOGGER.warning(
            "Could not register the Volcano Hybrid card; Bluetooth controls remain available",
            exc_info=True,
        )


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register domain services once, independently of individual entries."""
    # Older releases persisted entry titles in repair placeholders. Scrub those
    # even for disabled legacy entries whose migration will not run this boot.
    for (domain, issue_id), issue in tuple(ir.async_get(hass).issues.items()):
        if (
            domain == DOMAIN
            and issue.translation_key == "legacy_configuration"
            and issue.translation_placeholders
        ):
            _async_create_legacy_issue(hass, issue_id)
    hass.data.setdefault(DOMAIN, {})
    for service in (*SERVICE_SCHEMAS, *COMMANDS):
        hass.services.async_register(
            DOMAIN,
            service,
            partial(_handle_service, hass),
            schema=SERVICE_SCHEMAS.get(service, vol.Schema(TARGET_SCHEMA)),
        )
    await _async_setup_optional_frontend(hass, config)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: VolcanoConfigEntry) -> bool:
    """Expose entities immediately; connection remains an explicit user action."""
    address = entry.data["bt_address"]
    managers = hass.data.setdefault(DOMAIN, {})
    if any(manager.bt_address.upper() == address.upper() for manager in managers.values()):
        raise ConfigEntryError(
            "This Volcano already has a loaded entry. Remove the duplicate integration entry."
        )
    if entry.unique_id is None:
        # Preserve the existing address and entity IDs while adding deduplication.
        hass.config_entries.async_update_entry(entry, unique_id=address.upper())
    manager = VolcanoBTManager(hass, address, config_entry_id=entry.entry_id)
    entry.runtime_data = manager
    with ExitStack() as listeners:
        try:
            # A Connect action can arrive as soon as the address is reserved during reload.
            events = VolcanoEvents(manager, entry.entry_id)
            listeners.callback(manager.async_add_listener(events.update))
            listeners.callback(subscribe_samples(hass, entry.entry_id, events.temperature_sample))
            managers[entry.entry_id] = manager
            await _async_setup_optional_frontend(hass)
            await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
            entry.async_on_unload(listeners.pop_all().close)
        except (Exception, asyncio.CancelledError):
            hass.data[DOMAIN].pop(entry.entry_id, None)
            await manager.async_shutdown()
            await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
            del entry.runtime_data
            raise

    async def shutdown(event) -> None:
        await manager.async_shutdown()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, shutdown))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: VolcanoConfigEntry) -> bool:
    """Only remove this entry after Home Assistant successfully unloads it."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    manager = hass.data[DOMAIN].pop(entry.entry_id)
    await manager.async_shutdown()
    del entry.runtime_data
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove automatic card resources only after the final configured device."""
    ir.async_delete_issue(hass, DOMAIN, f"legacy_entry_{entry.entry_id}")
    if any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
        return
    try:
        from .frontend import async_remove_frontend

        await async_remove_frontend(hass)
    except Exception:
        _LOGGER.warning("Could not remove the Volcano Hybrid card resource", exc_info=True)


def _async_create_legacy_issue(hass: HomeAssistant, issue_id: str) -> None:
    """Keep persistent repairs safe for HA's complete diagnostics download."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key="legacy_configuration",
    )


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Explain legacy entries without guessing which physical device they used."""
    if entry.version == 1:
        _async_create_legacy_issue(hass, f"legacy_entry_{entry.entry_id}")
        _LOGGER.error(
            "Volcano entry %s uses legacy configuration; see Repairs for setup instructions",
            entry.entry_id,
        )
        return False
    return entry.version == 2
