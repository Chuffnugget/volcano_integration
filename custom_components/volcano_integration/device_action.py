"""Volcano controls in Home Assistant's device action picker."""

import voluptuous as vol
from homeassistant.components.device_automation import InvalidDeviceAutomationConfig
from homeassistant.const import (
    CONF_ACTION,
    CONF_DEVICE_ID,
    CONF_DOMAIN,
    CONF_ENTITY_ID,
    CONF_SERVICE_DATA,
    CONF_TYPE,
)
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.selector import BooleanSelector, EntitySelector, NumberSelector
from homeassistant.helpers.typing import ConfigType, TemplateVarsType

from . import COMMANDS, SERVICE_SCHEMAS
from .const import (
    DOMAIN,
    MAX_BRIGHTNESS,
    MAX_SHUTOFF_MINUTES,
    MAX_TEMP,
    MIN_BRIGHTNESS,
    MIN_SHUTOFF_MINUTES,
    MIN_TEMP,
)


def _number(low: int, high: int, unit: str) -> NumberSelector:
    return NumberSelector(
        {"mode": "box", "min": low, "max": high, "step": 1, "unit_of_measurement": unit}
    )


_SELECTORS = {
    "wait_until_connected": BooleanSelector(),
    "wait_until_reached": BooleanSelector(),
    "seconds": _number(1, 300, "s"),
    "timeout": _number(1, 900, "s"),
    "temperature": _number(MIN_TEMP, MAX_TEMP, "°C"),
    "brightness": _number(MIN_BRIGHTNESS, MAX_BRIGHTNESS, "%"),
    "minutes": _number(MIN_SHUTOFF_MINUTES, MAX_SHUTOFF_MINUTES, "min"),
    "stop_entities": EntitySelector(
        {"multiple": True, "filter": [{"domain": ["script", "automation"]}]}
    ),
}

# Keep the service defaults and validators. HA supplies one device_id and reserves
# entity_id for a single registry entry, so Stop all needs a separate list field.
_FIELDS: dict[str, dict] = {name: {} for name in COMMANDS}
for _name, _schema in SERVICE_SCHEMAS.items():
    if CONF_DEVICE_ID in _schema.schema:
        _FIELDS[_name] = {
            vol.Optional("stop_entities", default=list) if key == CONF_ENTITY_ID else key: validator
            for key, validator in _schema.schema.items()
            if key != CONF_DEVICE_ID
        }


def _is_volcano(hass: HomeAssistant, device_id: str) -> bool:
    device = dr.async_get(hass).async_get(device_id)
    return device is not None and any(domain == DOMAIN for domain, _ in device.identifiers)


async def async_get_actions(hass: HomeAssistant, device_id: str) -> list[ConfigType]:
    """Offer actions even when Bluetooth is disconnected."""
    if not _is_volcano(hass, device_id):
        return []
    return [{CONF_DEVICE_ID: device_id, CONF_DOMAIN: DOMAIN, CONF_TYPE: name} for name in _FIELDS]


async def async_get_action_capabilities(hass: HomeAssistant, config: ConfigType) -> dict:
    """Show only the inputs used by this action."""
    name = config.get(CONF_TYPE)
    if not isinstance(name, str) or not (fields := _FIELDS.get(name)):
        return {}
    return {"extra_fields": vol.Schema({key: _SELECTORS[key] for key in fields})}


def _service_step(config: ConfigType) -> ConfigType:
    """Keep device actions editable, but run them as cancellable service steps."""
    name = config.get(CONF_TYPE)
    if not isinstance(name, str) or name not in _FIELDS:
        raise vol.Invalid("Unknown Volcano action")
    validated = cv.DEVICE_ACTION_BASE_SCHEMA.extend(
        {vol.Required(CONF_DOMAIN): DOMAIN, vol.Required(CONF_TYPE): name, **_FIELDS[name]}
    )(config)
    data = {CONF_DEVICE_ID: validated[CONF_DEVICE_ID]}
    for field in _FIELDS[name]:
        key = field.schema
        if key in validated:
            data[CONF_ENTITY_ID if key == "stop_entities" else key] = validated[key]

    # HA waits for a device step to finish when a script is stopped. A service
    # step gets cancelled immediately, so run_pump can send OFF in its cleanup.
    step = cv.SERVICE_SCHEMA({CONF_ACTION: f"{DOMAIN}.{name}", CONF_SERVICE_DATA: data})
    step.update({k: v for k, v in validated.items() if k in cv.SCRIPT_ACTION_BASE_SCHEMA})
    return step


# HA can skip an async validator when the entry isn't loaded at startup. A
# static schema keeps the same cancellation behaviour after the entry recovers.
ACTION_SCHEMA = vol.All(dict, _service_step)


async def async_call_action_from_config(
    hass: HomeAssistant,
    config: ConfigType,
    variables: TemplateVarsType,
    context: Context | None,
) -> None:
    """Run a device action called directly outside the script engine."""
    step = ACTION_SCHEMA(config)
    if not _is_volcano(hass, step[CONF_SERVICE_DATA][CONF_DEVICE_ID]):
        raise InvalidDeviceAutomationConfig("Select a Volcano device")
    await hass.services.async_call(
        DOMAIN, config[CONF_TYPE], step[CONF_SERVICE_DATA], blocking=True, context=context
    )
