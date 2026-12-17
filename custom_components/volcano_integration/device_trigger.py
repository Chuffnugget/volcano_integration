"""Expose Volcano events in Home Assistant's device trigger picker."""

from math import isfinite

import voluptuous as vol
from homeassistant.components.device_automation import (
    DEVICE_TRIGGER_BASE_SCHEMA,
    InvalidDeviceAutomationConfig,
)
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_PLATFORM, CONF_TYPE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import NumberSelector, SelectSelector
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .events import EVENT_TYPE, TRIGGER_TYPES
from .temperature_triggers import attach_temperature_trigger

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_DOMAIN): DOMAIN, vol.Required(CONF_TYPE): vol.In(TRIGGER_TYPES)}
)
_DEGREES = NumberSelector({"mode": "box", "min": 0.1, "max": 300, "step": 0.1})
_UNIT = SelectSelector({"options": ["°C", "°F"]})
_TEMPERATURE_FIELDS = {
    "temperature_below_target": {
        vol.Required("gap", default=5): _DEGREES,
        vol.Required("unit", default="°C"): _UNIT,
    },
    "temperature_stable": {
        vol.Required("tolerance", default=1): _DEGREES,
        vol.Required("unit", default="°C"): _UNIT,
        vol.Required("duration", default=30): NumberSelector(
            {"mode": "box", "min": 1, "max": 3600, "unit_of_measurement": "s"}
        ),
    },
}


def _temperature_fields(config: ConfigType) -> dict:
    # A YAML list or mapping must fail validation before the dictionary lookup.
    kind = config.get(CONF_TYPE)
    if not isinstance(kind, str):
        raise vol.Invalid("Expected one Volcano trigger type", path=[CONF_TYPE])
    return _TEMPERATURE_FIELDS.get(kind, {})


async def async_get_trigger_capabilities(hass: HomeAssistant, config: ConfigType) -> dict:
    """Offer per-automation thresholds, independent of either display unit."""
    if fields := _temperature_fields(config):
        return {"extra_fields": vol.Schema(fields)}
    return {}


def _is_volcano(hass: HomeAssistant, device_id: str) -> bool:
    device = dr.async_get(hass).async_get(device_id)
    return device is not None and any(domain == DOMAIN for domain, _ in device.identifiers)


async def async_get_triggers(hass: HomeAssistant, device_id: str) -> list[ConfigType]:
    """List triggers even when the Volcano is disconnected."""
    if not _is_volcano(hass, device_id):
        return []
    return [
        {
            CONF_PLATFORM: "device",
            CONF_DOMAIN: DOMAIN,
            CONF_DEVICE_ID: device_id,
            CONF_TYPE: trigger_type,
        }
        for trigger_type in TRIGGER_TYPES
    ]


def _check_limits(config: ConfigType, validated: ConfigType) -> None:
    for field in ("gap", "tolerance", "duration"):
        if field in validated and (
            isinstance(config.get(field), bool) or not isfinite(validated[field])
        ):
            raise vol.Invalid(f"Invalid {field}")
    if "duration" in validated and not float(validated["duration"]).is_integer():
        raise vol.Invalid("Duration must use whole seconds")


async def async_validate_trigger_config(hass: HomeAssistant, config: ConfigType) -> ConfigType:
    """Reject a trigger copied from another device."""
    validated = TRIGGER_SCHEMA.extend(_temperature_fields(config))(config)
    _check_limits(config, validated)
    if not _is_volcano(hass, validated[CONF_DEVICE_ID]):
        raise InvalidDeviceAutomationConfig("Select a Volcano device")
    return validated


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Match both the device and the event, keeping event data available to templates."""
    if fields := _temperature_fields(config):
        # HA skips dynamic validation if the entry hasn't loaded. Apply just the
        # temperature defaults and conversions, leaving HA's trigger metadata alone.
        options = vol.Schema(fields, extra=vol.ALLOW_EXTRA)(config)
        _check_limits(config, options)
        for entry in hass.config_entries.async_entries(DOMAIN):
            devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
            if any(device.id == config[CONF_DEVICE_ID] for device in devices):
                return attach_temperature_trigger(
                    hass, entry.entry_id, options, action, trigger_info
                )
        raise InvalidDeviceAutomationConfig("Select a Volcano device")
    event_config = event_trigger.TRIGGER_SCHEMA(
        {
            CONF_PLATFORM: "event",
            "event_type": EVENT_TYPE,
            "event_data": {
                CONF_DEVICE_ID: config[CONF_DEVICE_ID],
                CONF_TYPE: config[CONF_TYPE],
            },
        }
    )
    return await event_trigger.async_attach_trigger(
        hass, event_config, action, trigger_info, platform_type="device"
    )
