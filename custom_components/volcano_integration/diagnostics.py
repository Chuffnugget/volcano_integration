"""Diagnostics for a Volcano config entry."""

from dataclasses import asdict

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import VolcanoConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: VolcanoConfigEntry
) -> dict:
    """Redact the serial number and return only entry details when unloaded."""
    manager = getattr(entry, "runtime_data", None)
    if manager is None:
        return {"config_version": entry.version, "entry_state": entry.state.value}
    return {
        "config_version": entry.version,
        "connected": manager.connected,
        "connection_requested": manager.connection_requested,
        "state": async_redact_data(asdict(manager.state), {"serial_number"}),
    }
