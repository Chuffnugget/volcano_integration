"""Device controls and Home Assistant's display standby settings."""

from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory

from .const import (
    MAX_BRIGHTNESS,
    MAX_SHUTOFF_MINUTES,
    MAX_TEMP,
    MIN_BRIGHTNESS,
    MIN_SHUTOFF_MINUTES,
    MIN_TEMP,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_HEATER_SETPOINT,
    UUID_LED_BRIGHTNESS,
)
from .entity import StandbySetting, VolcanoEntity
from .standby import MAX_STANDBY_DELAY, MIN_STANDBY_DELAY


@dataclass(frozen=True, kw_only=True)
class VolcanoNumberDescription(NumberEntityDescription):
    unique_key: str
    uuid: str
    state_field: str
    setter: str


NUMBERS = (
    VolcanoNumberDescription(
        key="temperature",
        unique_key="heater_temperature_setpoint",
        uuid=UUID_HEATER_SETPOINT,
        state_field="target_temperature",
        setter="set_heater_temperature",
        name="Volcano Heater Temperature Setpoint",
        icon="mdi:thermometer",
        native_min_value=MIN_TEMP,
        native_max_value=MAX_TEMP,
        native_step=1,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=NumberDeviceClass.TEMPERATURE,
    ),
    VolcanoNumberDescription(
        key="brightness",
        unique_key="led_brightness_number",
        uuid=UUID_LED_BRIGHTNESS,
        state_field="led_brightness",
        setter="set_led_brightness",
        name="Current display brightness",
        has_entity_name=True,
        icon="mdi:brightness-5",
        native_min_value=MIN_BRIGHTNESS,
        native_max_value=MAX_BRIGHTNESS,
        native_step=1,
        native_unit_of_measurement="%",
        entity_category=EntityCategory.CONFIG,
    ),
    VolcanoNumberDescription(
        key="shutoff",
        unique_key="auto_shutoff_minutes",
        uuid=UUID_AUTO_SHUT_OFF_SETTING,
        state_field="auto_shut_off_setting",
        setter="set_auto_shutoff_setting",
        name="Volcano Auto Shutoff Setting",
        icon="mdi:timer-cog",
        native_min_value=MIN_SHUTOFF_MINUTES,
        native_max_value=MAX_SHUTOFF_MINUTES,
        native_step=1,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=NumberDeviceClass.DURATION,
        entity_category=EntityCategory.CONFIG,
    ),
)


STANDBY_NUMBERS = (
    NumberEntityDescription(
        key="standby_brightness",
        name="Dimmed display brightness",
        icon="mdi:brightness-4",
        native_min_value=MIN_BRIGHTNESS,
        native_max_value=MAX_BRIGHTNESS,
        native_unit_of_measurement="%",
    ),
    NumberEntityDescription(
        key="active_brightness",
        name="Normal display brightness",
        icon="mdi:brightness-7",
        native_min_value=MIN_BRIGHTNESS,
        native_max_value=MAX_BRIGHTNESS,
        native_unit_of_measurement="%",
    ),
    NumberEntityDescription(
        key="standby_delay",
        name="Dim display after inactivity",
        icon="mdi:timer-sand",
        native_min_value=MIN_STANDBY_DELAY,
        native_max_value=MAX_STANDBY_DELAY,
        # Keep one-second steps regardless of HA's duration preferences.
        native_unit_of_measurement=UnitOfTime.SECONDS,
    ),
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    manager = entry.runtime_data
    async_add_entities(
        [VolcanoNumber(manager, entry, desc) for desc in NUMBERS]
        + [StandbyNumber(manager, entry, desc) for desc in STANDBY_NUMBERS]
    )


class StandbyNumber(StandbySetting, NumberEntity):
    """Local display preferences never write to the Volcano's auto shutoff setting."""

    _attr_mode = NumberMode.SLIDER
    _attr_native_step = 1

    def __init__(self, manager, entry, description: NumberEntityDescription) -> None:
        super().__init__(manager, entry, description.key)
        self.entity_description = description

    @property
    def native_max_value(self) -> float:
        if self.entity_description.key == "standby_brightness":
            normal = self.manager.standby.active_brightness
            if normal is not None:
                return normal
        return super().native_max_value

    @property
    def native_value(self) -> int | None:
        if self.entity_description.key == "standby_brightness":
            # Lowering normal brightness temporarily caps the saved dimmed preset.
            return min(self.manager.standby.standby_brightness, int(self.native_max_value))
        return getattr(self.manager.standby, self.entity_description.key)

    async def async_set_native_value(self, value: float) -> None:
        if not self.native_min_value <= value <= self.native_max_value:
            raise ServiceValidationError(f"Invalid value for {self.entity_description.name}")
        self.manager.standby.configure(**{self.entity_description.key: round(value)})


class VolcanoNumber(VolcanoEntity, NumberEntity):
    entity_description: VolcanoNumberDescription

    def __init__(self, manager, entry, description) -> None:
        super().__init__(manager, entry, description.unique_key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.manager.supports_write(self.entity_description.uuid)

    @property
    def native_value(self):
        return getattr(self.manager.state, self.entity_description.state_field)

    async def async_set_native_value(self, value: float) -> None:
        if self.entity_description.key == "temperature":
            # The display unit can change while the command waits for Bluetooth.
            await self.manager.set_heater_temperature(value, use_device_unit=True)
        else:
            # HA unit conversion can leave a whole minute just below its integer.
            await getattr(self.manager, self.entity_description.setter)(round(value))

    @property
    def extra_state_attributes(self):
        if self.entity_description.key == "temperature":
            return {
                "device_temperature_unit": self.manager.state.temperature_unit,
                "temperature_unit_fallback": self.manager.state.temperature_unit_fallback,
            }
        if self.entity_description.key == "shutoff":
            # Keep the card precise when HA rounds converted hours and their limits.
            return {
                "native_value": self.native_value,
                "native_min_value": self.native_min_value,
                "native_max_value": self.native_max_value,
                "native_step": self.native_step,
                "native_unit_of_measurement": self.native_unit_of_measurement,
            }
        return None
