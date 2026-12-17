"""Volcano vibration and display standby switches."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import EntityCategory

from .entity import StandbySetting, VolcanoEntity


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    manager = entry.runtime_data
    async_add_entities([VolcanoVibrationSwitch(manager, entry), AutoStandbySwitch(manager, entry)])


class AutoStandbySwitch(StandbySetting, SwitchEntity):
    """Enable automatic display dimming for this Volcano."""

    _attr_name = "Automatically dim display"
    _attr_icon = "mdi:brightness-auto"

    def __init__(self, manager, entry) -> None:
        super().__init__(manager, entry, "auto_standby")

    @property
    def is_on(self) -> bool:
        return self.manager.standby.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.manager.standby.configure(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.manager.standby.configure(enabled=False)


class VolcanoVibrationSwitch(VolcanoEntity, SwitchEntity):
    """Confirm the vibration setting through the device's control register."""

    _attr_has_entity_name = True
    _attr_name = "Vibration"
    _attr_icon = "mdi:vibrate"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, manager, entry) -> None:
        super().__init__(manager, entry, "vibration")

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.manager.supports_vibration
            and self.manager.state.vibration is not None
        )

    @property
    def is_on(self) -> bool | None:
        return self.manager.state.vibration

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.manager.set_vibration(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.manager.set_vibration(False)
