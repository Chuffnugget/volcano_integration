"""Device conditions use the latest readings without starting a Bluetooth connection."""

from collections.abc import Callable

import voluptuous as vol
from homeassistant.components.device_automation import InvalidDeviceAutomationConfig
from homeassistant.const import CONF_CONDITION, CONF_DEVICE_ID, CONF_DOMAIN, CONF_TYPE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import condition
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType, TemplateVarsType

from .bluetooth_coordinator import VolcanoBTManager
from .const import BT_STATUS_DISCONNECTED, DOMAIN

type DeviceCheck = Callable[[VolcanoBTManager], bool]

# Connection state and HA's local setting remain meaningful with Bluetooth offline.
_LOCAL: dict[str, DeviceCheck] = {
    "is_connected": lambda m: m.connected,
    "is_disconnected": lambda m: m.state.bt_status == BT_STATUS_DISCONNECTED,
    "auto_standby_enabled": lambda m: m.standby.enabled,
    "auto_standby_disabled": lambda m: not m.standby.enabled,
}

# Unknown or corrupt readings must never count as confirmed OFF.
_LIVE: dict[str, DeviceCheck] = {
    "is_heating": lambda m: m.state.heat_state is True,
    "is_not_heating": lambda m: m.state.heat_state is False,
    "is_pumping_air": lambda m: m.state.pump_state is True,
    "is_not_pumping_air": lambda m: m.state.pump_state is False,
    "is_at_target_temperature": lambda m: (
        m.temperature_is_fresh
        and m.state.target_temperature is not None
        and m.state.current_temperature >= m.state.target_temperature
    ),
    "is_idle": lambda m: (
        m.state.heat_state is False
        and m.state.pump_state is False
        and not m.starting_output
        and m.standby.status != "Standby"
    ),
    "is_in_standby": lambda m: m.standby.status == "Standby",
    "is_active": lambda m: m.state.heat_state is True or m.state.pump_state is True,
    "uses_celsius": lambda m: m.state.temperature_unit == "C",
    "uses_fahrenheit": lambda m: m.state.temperature_unit == "F",
    "vibration_on": lambda m: m.state.vibration is True,
    "vibration_off": lambda m: m.state.vibration is False,
}

CONDITION_TYPES = (*_LOCAL, *_LIVE)
CONDITION_SCHEMA = cv.DEVICE_CONDITION_BASE_SCHEMA.extend(
    {vol.Required(CONF_DOMAIN): DOMAIN, vol.Required(CONF_TYPE): vol.In(CONDITION_TYPES)}
)


def _volcano(hass: HomeAssistant, device_id: str) -> dr.DeviceEntry | None:
    device = dr.async_get(hass).async_get(device_id)
    if device and any(domain == DOMAIN for domain, _ in device.identifiers):
        return device
    return None


async def async_get_conditions(hass: HomeAssistant, device_id: str) -> list[ConfigType]:
    """List available checks even when the device is disconnected."""
    if _volcano(hass, device_id) is None:
        return []
    return [
        {
            CONF_CONDITION: "device",
            CONF_DEVICE_ID: device_id,
            CONF_DOMAIN: DOMAIN,
            CONF_TYPE: name,
        }
        for name in CONDITION_TYPES
    ]


async def async_validate_condition_config(hass: HomeAssistant, config: ConfigType) -> ConfigType:
    """Validate the selected device and condition."""
    validated = CONDITION_SCHEMA(config)
    if _volcano(hass, validated[CONF_DEVICE_ID]) is None:
        raise InvalidDeviceAutomationConfig("Select a Volcano device")
    return validated


@callback
def async_condition_from_config(
    hass: HomeAssistant, config: ConfigType
) -> condition.ConditionCheckerType:
    """Resolve the current manager each time so automations survive an entry reload."""
    device_id = config[CONF_DEVICE_ID]
    name = config[CONF_TYPE]
    check = _LOCAL.get(name) or _LIVE[name]

    @callback
    def evaluate(hass: HomeAssistant, variables: TemplateVarsType) -> bool:
        device = _volcano(hass, device_id)
        if device is None:
            return False
        entry_ids = (
            (device.config_entry_id,)
            if hasattr(device, "config_entry_id")
            else device.config_entries
        )
        managers = hass.data.get(DOMAIN, {})
        for entry_id in entry_ids:
            manager = managers.get(entry_id)
            if manager and (DOMAIN, manager.bt_address) in device.identifiers:
                return (name in _LOCAL or manager.connected) and check(manager)
        return False

    return evaluate
