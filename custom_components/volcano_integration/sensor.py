"""Volcano readings and connection status."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from homeassistant.components import bluetooth
from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import SIGNAL_STRENGTH_DECIBELS_MILLIWATT, UnitOfTemperature, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.event import async_track_point_in_utc_time, async_track_time_interval
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.util import dt as dt_util

from .const import BT_STATUS_CONNECTED, BT_STATUS_CONNECTING, BT_STATUS_DISCONNECTED
from .entity import VolcanoEntity
from .standby import STANDBY_STATES


@dataclass(frozen=True, kw_only=True)
class VolcanoSensorDescription(SensorEntityDescription):
    unique_key: str
    state_field: str


SENSORS = (
    VolcanoSensorDescription(
        key="current_temperature",
        unique_key="current_temperature",
        state_field="current_temperature",
        name="Volcano Current Temperature",
        icon="mdi:thermometer",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=0,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    VolcanoSensorDescription(
        key="heat_status",
        unique_key="heat_status",
        state_field="heat_state",
        name="Volcano Heat Status",
        icon="mdi:fire",
    ),
    VolcanoSensorDescription(
        key="pump_status",
        unique_key="pump_status",
        state_field="pump_state",
        name="Volcano Pump Status",
        icon="mdi:air-purifier",
    ),
    VolcanoSensorDescription(
        key="bt_status",
        unique_key="bt_status",
        state_field="bt_status",
        name="Volcano Bluetooth Status",
        device_class=SensorDeviceClass.ENUM,
        options=[BT_STATUS_DISCONNECTED, BT_STATUS_CONNECTING, BT_STATUS_CONNECTED],
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="ble_firmware_version",
        unique_key="ble_firmware_version",
        state_field="ble_firmware_version",
        name="Volcano BLE Firmware Version",
        icon="mdi:information",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="serial_number",
        unique_key="serial_number",
        state_field="serial_number",
        name="Volcano Serial Number",
        icon="mdi:card-account-details",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="firmware_version",
        unique_key="firmware_version",
        state_field="firmware_version",
        name="Volcano Firmware Version",
        icon="mdi:information-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="led_brightness",
        unique_key="led_brightness",
        state_field="led_brightness",
        name="Volcano LED Brightness",
        icon="mdi:brightness-5",
        native_unit_of_measurement="%",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="hours_of_operation",
        unique_key="hours_of_operation",
        state_field="hours_of_operation",
        name="Volcano Hours of Operation",
        icon="mdi:clock-outline",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    VolcanoSensorDescription(
        key="minutes_of_operation",
        unique_key="minutes_of_operation",
        state_field="minutes_of_operation",
        name="Volcano Minutes of Operation",
        icon="mdi:clock-outline",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


HISTORY = (
    ("last_connected", "Last connected"),
    ("last_connection_failure", "Last connection failure"),
    ("last_used", "Last used"),
)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    manager = entry.runtime_data
    sensors = [VolcanoSensor(manager, entry, description) for description in SENSORS]
    async_add_entities(
        [
            *sensors,
            StandbyStatusSensor(manager, entry),
            *(HistorySensor(manager, entry, key, name) for key, name in HISTORY),
            SessionDuration(manager, entry, "session_duration"),
            LastSessionDuration(manager, entry, "last_session_duration"),
            StandbyRemaining(manager, entry, "standby_remaining"),
            TemperatureDifference(manager, entry, "temperature_difference"),
            BluetoothSignal(manager, entry, "bluetooth_signal_strength"),
            BluetoothAdapter(manager, entry, "bluetooth_adapter"),
        ]
    )


class HistorySensor(VolcanoEntity, SensorEntity, RestoreEntity):
    """Keep the most recent observation when Bluetooth or HA restarts."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, manager, entry, key: str, name: str) -> None:
        super().__init__(manager, entry, key)
        self.key = key
        self._attr_name = name
        if key != "last_used":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def available(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        previous = await self.async_get_last_state()
        history = self.manager.activity
        if not previous or getattr(history, self.key) is not None:
            return
        when = dt_util.parse_datetime(previous.state)
        if when is not None and when.tzinfo is not None:
            setattr(history, self.key, when)
            if self.key == "last_connection_failure":
                history.failure_reason = previous.attributes.get("reason")
                # Bluetooth Status may already have published its initial state.
                self.manager.notify_listeners()

    @property
    def native_value(self) -> datetime | None:
        return getattr(self.manager.activity, self.key)

    @property
    def extra_state_attributes(self):
        if self.key == "last_connection_failure" and self.manager.activity.failure_reason:
            return {"reason": self.manager.activity.failure_reason}
        return None


class DurationSensor(VolcanoEntity, SensorEntity):
    """Report time in seconds without polling the Volcano."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS


class SessionDuration(DurationSensor):
    _attr_name = "Session duration"
    _attr_icon = "mdi:timer-outline"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_track_time_interval(self.hass, self._tick, timedelta(seconds=5)))

    @callback
    def _tick(self, now: datetime) -> None:
        if self.available and self.manager.activity.session_start:
            self.async_write_ha_state()

    @property
    def native_value(self) -> int | None:
        state = self.manager.state
        if not (state.heat_state or state.pump_state) and None in (
            state.heat_state,
            state.pump_state,
        ):
            return None
        return self.manager.activity.elapsed()


class LastSessionDuration(DurationSensor, RestoreSensor):
    """Keep the last complete session, even if HA displays durations in minutes."""

    _attr_name = "Last session duration"
    _attr_icon = "mdi:timer-check-outline"

    @property
    def available(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        previous = await self.async_get_last_sensor_data()
        if (duration := self.manager.activity.last_complete_duration) is not None:
            self._attr_native_value = duration
        elif (
            previous is not None
            and previous.native_unit_of_measurement == UnitOfTime.SECONDS
            and type(previous.native_value) is int
            and previous.native_value >= 0
        ):
            self._attr_native_value = previous.native_value

    @callback
    def _handle_update(self) -> None:
        duration = self.manager.activity.last_complete_duration
        if duration is not None and duration != self.native_value:
            self._attr_native_value = duration
            self.async_write_ha_state()


class StandbyRemaining(DurationSensor):
    _attr_name = "Standby remaining"
    _attr_icon = "mdi:timer-sand"
    _deadline: datetime | None = None
    _cancel: Callable[[], None] | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._cancel_tick)
        self._schedule_tick()

    @callback
    def _handle_update(self) -> None:
        if self.manager.standby.standby_at != self._deadline:
            self._cancel_tick()
            self._schedule_tick()
        super()._handle_update()

    @callback
    def _cancel_tick(self) -> None:
        if self._cancel:
            self._cancel()
            self._cancel = None

    def _schedule_tick(self) -> None:
        self._deadline = self.manager.standby.standby_at
        remaining = self.native_value
        if self._deadline is None or remaining is None or remaining <= 1:
            # The standby controller publishes expiry after checking the display.
            return
        # Align to the deadline so late callbacks never shift the final 30 seconds.
        following = max(30, remaining - 5) if remaining > 30 else remaining - 1
        self._cancel = async_track_point_in_utc_time(
            self.hass, self._tick, self._deadline - timedelta(seconds=following)
        )

    @callback
    def _tick(self, now: datetime) -> None:
        self._cancel = None
        self._schedule_tick()
        self.async_write_ha_state()

    @property
    def native_value(self) -> int | None:
        if deadline := self.manager.standby.standby_at:
            return max(0, ceil((deadline - dt_util.utcnow()).total_seconds()))
        return 0 if self.manager.standby.status == "Standby" else None


class TemperatureDifference(VolcanoEntity, SensorEntity):
    """Signed difference. Never apply an absolute temperature conversion to an interval."""

    _attr_has_entity_name = True
    _attr_name = "Temperature difference"
    _attr_icon = "mdi:thermometer-lines"
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = getattr(SensorDeviceClass, "TEMPERATURE_DELTA", None)
    _attr_suggested_display_precision = 1
    _attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | None:
        state = self.manager.state
        if state.target_temperature is None or state.current_temperature is None:
            return None
        return round(state.target_temperature - state.current_temperature, 1)


class BluetoothAdapter(VolcanoEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Bluetooth adapter"
    _attr_icon = "mdi:bluetooth-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str | None:
        return self.manager.activity.adapter


class BluetoothSignal(VolcanoEntity, SensorEntity):
    """HA's latest connectable advertisement, independent of the active BLE path."""

    _attr_has_entity_name = True
    _attr_name = "Bluetooth signal strength"
    _attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
    _attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = True

    @property
    def available(self) -> bool:
        return self.native_value is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self.async_update()

    async def async_update(self) -> None:
        try:
            info = bluetooth.async_last_service_info(
                self.hass, self.manager.bt_address.upper(), connectable=True
            )
        except (KeyError, RuntimeError):
            # Bluetooth can be unavailable during HA startup or shutdown.
            info = None
        self._attr_native_value = info.rssi if info and info.rssi != 127 else None
        self._attr_extra_state_attributes = {"source": info.source} if info else None


class StandbyStatusSensor(VolcanoEntity, SensorEntity):
    """Report a deadline so the card can count down without per-second HA updates."""

    _attr_has_entity_name = True
    _attr_name = "Standby status"
    _attr_icon = "mdi:brightness-auto"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STANDBY_STATES

    def __init__(self, manager, entry) -> None:
        super().__init__(manager, entry, "standby_status")

    @property
    def available(self) -> bool:
        # Unavailable entities lose their attributes. Keep the error visible
        # to the card even if the brightness change left the state unknown.
        standby = self.manager.standby
        return standby.status is not None or standby.error is not None

    @property
    def native_value(self) -> str | None:
        return self.manager.standby.status

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        standby = self.manager.standby
        attributes = {}
        if standby.standby_at is not None:
            attributes["standby_at"] = standby.standby_at.isoformat()
        if standby.error:
            attributes["error"] = standby.error
        return attributes


class VolcanoSensor(VolcanoEntity, SensorEntity):
    entity_description: VolcanoSensorDescription

    def __init__(self, manager, entry, description) -> None:
        super().__init__(manager, entry, description.unique_key)
        self.entity_description = description

    @property
    def native_value(self):
        value = getattr(self.manager.state, self.entity_description.state_field)
        if isinstance(value, bool):
            return "ON" if value else "OFF"
        return value

    @property
    def available(self) -> bool:
        return self.entity_description.key == "bt_status" or super().available

    @property
    def extra_state_attributes(self):
        if self.entity_description.key == "current_temperature":
            return {
                "device_temperature_unit": self.manager.state.temperature_unit,
                "temperature_unit_fallback": self.manager.state.temperature_unit_fallback,
            }
        if self.entity_description.key == "bt_status":
            activity = self.manager.activity
            attributes = {
                "connection_requested": self.manager.connection_requested,
                "retry_count": activity.retry_count,
            }
            if activity.next_retry_at is not None:
                attributes["next_retry_at"] = activity.next_retry_at.isoformat()
            if activity.failure_reason:
                attributes["last_failure_reason"] = activity.failure_reason
            return attributes
        if self.entity_description.key in {"heat_status", "pump_status"}:
            return {"raw_status": self.manager.state.raw_status}
        return None
