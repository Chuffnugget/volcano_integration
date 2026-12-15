"""Automation events for one Volcano. Device triggers filter by its HA device ID."""

from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .models import VolcanoState

if TYPE_CHECKING:
    from .bluetooth_coordinator import VolcanoBTManager

EVENT_TYPE = f"{DOMAIN}_event"
TRIGGER_TYPES = (
    "connected",
    "disconnected",
    "connection_lost",
    "connection_lost_while_heating",
    "reconnected",
    "connection_failed",
    "shutdown_failed",
    "session_started",
    "session_ended",
    "heat_on",
    "heat_off",
    "air_on",
    "air_off",
    "outputs_off",
    "target_temperature_changed",
    "target_temperature_reached",
    "temperature_below_target",
    "temperature_stable",
    "temperature_unit_changed",
    "brightness_changed",
    "auto_shutoff_changed",
    "vibration_on",
    "vibration_off",
    "auto_standby_enabled",
    "auto_standby_disabled",
    "idle_countdown_started",
    "idle_countdown_cancelled",
    "idle_mode_triggered",
    "display_woke",
    "standby_error",
)


def fire_device_event(
    manager: "VolcanoBTManager", entry_id: str, trigger: str, **data: object
) -> None:
    """Use the HA device ID so automations never need a Bluetooth address."""
    hass = manager.hass
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry_id):
        if (DOMAIN, manager.bt_address) in device.identifiers:
            hass.bus.async_fire(EVENT_TYPE, {"device_id": device.id, "type": trigger, **data})
            return


class VolcanoEvents:
    """Emit changes once, without replaying device settings on each reconnect."""

    def __init__(self, manager: "VolcanoBTManager", entry_id: str) -> None:
        self.manager = manager
        self._entry_id = entry_id
        self._previous: VolcanoState | None = None
        self._reached = False
        self._crossing: object | None = None
        self._checking = False
        self._enabled = manager.standby.enabled
        self._countdown_delay: int | None = None
        self._dimmed = False
        self._error: str | None = None
        self._recovering = False

    def _fire(self, trigger: str, **data: object) -> None:
        fire_device_event(self.manager, self._entry_id, trigger, **data)

    @callback
    def update(self) -> None:
        standby = self.manager.standby
        if standby.enabled != self._enabled:
            self._enabled = standby.enabled
            self._fire("auto_standby_enabled" if self._enabled else "auto_standby_disabled")

        previous = self._previous
        if not self.manager.connected:
            self._previous = None
            self._crossing = None
            self._countdown_delay = None
            self._dimmed = self._reached = False
            self._error = None
            if previous is not None:
                self._fire("disconnected")
                if self.manager.reconnecting:
                    self._recovering = True
                    outputs = {"heating": previous.heat_state, "air": previous.pump_state}
                    self._fire("connection_lost", **outputs)
                    if previous.heat_state:
                        self._fire("connection_lost_while_heating", **outputs)
            if not self.manager.connection_requested:
                self._recovering = False
            return

        self._previous = self.manager.last_readings
        if previous is None:
            self._fire("connected")
            if self._recovering:
                self._recovering = False
                self._fire("reconnected")
            # Reconnecting to an already dimmed screen is not a new idle period.
            self._dimmed = standby.status == "Standby"
        else:
            self._device_changes(previous, self._previous)

        if self.manager.disconnecting:
            return
        if standby.error and standby.error != self._error:
            self._fire("standby_error", message=standby.error)
        self._error = standby.error
        if standby.standby_at and self._countdown_delay != standby.standby_delay:
            self._fire("idle_countdown_started", standby_at=standby.standby_at.isoformat())
        elif self._countdown_delay is not None and standby.status in ("Active", "Disabled"):
            self._fire("idle_countdown_cancelled")
        self._countdown_delay = standby.standby_delay if standby.standby_at else None

        # A deadline, write request or link loss is not a confirmed display change.
        level = self.manager.state.led_brightness
        if level is None or standby.pending is not None or standby.error:
            return
        if standby.status == "Standby" and level == standby.standby_brightness:
            if not self._dimmed:
                self._dimmed = True
                self._fire("idle_mode_triggered", brightness=level)
        elif self._dimmed and standby.status in ("Idle", "Active", "Disabled"):
            self._dimmed = False
            self._fire("display_woke", brightness=level)

    def _device_changes(self, old: VolcanoState, new: VolcanoState) -> None:
        for name, before, after in (
            ("heat", old.heat_state, new.heat_state),
            ("air", old.pump_state, new.pump_state),
            ("vibration", old.vibration, new.vibration),
        ):
            if before is not None and after != before:
                self._fire(f"{name}_{'on' if after else 'off'}")

        state = self.manager.state
        if (
            old.heat_state is False
            and old.pump_state is False
            and (state.heat_state or state.pump_state)
        ):
            self._fire("session_started", heating=state.heat_state, air=state.pump_state)
        if (old.heat_state or old.pump_state) and (
            state.heat_state is False and state.pump_state is False
        ):
            self._fire("outputs_off")
            self._fire("session_ended", duration=self.manager.activity.last_duration)

        for trigger, before, after in (
            ("target_temperature_changed", old.target_temperature, new.target_temperature),
            ("temperature_unit_changed", old.temperature_unit, new.temperature_unit),
            ("brightness_changed", old.led_brightness, new.led_brightness),
            ("auto_shutoff_changed", old.auto_shut_off_setting, new.auto_shut_off_setting),
        ):
            if before is not None and after != before:
                self._fire(trigger, previous=before, value=after)

        # Fire once per heating cycle or new setpoint. Lowering the setpoint
        # beneath the current reading does not count as heating through it.
        target = new.target_temperature
        if old.target_temperature != target or old.heat_state != new.heat_state:
            self._reached = False
            # Poll-only devices can report heat starting just after the
            # temperature sample in the same poll. Verify both under the lock.
            if old.target_temperature != target or not new.heat_state:
                self._crossing = None
        elif (
            not self._reached
            and target is not None
            and old.current_temperature is not None
            and state.current_temperature is not None
            and old.current_temperature < target <= state.current_temperature
        ):
            self._crossing = object()
        if (
            self._crossing is not None
            and not self._checking
            and not self.manager.disconnecting
            and target is not None
            and state.current_temperature is not None
            and state.current_temperature >= target
        ):
            self._checking = True
            self.manager.hass.async_create_task(
                self._verify_crossing(self._crossing, target),
                "Verify Volcano target",
                eager_start=False,
            )

    async def _verify_crossing(self, crossing: object, target: float) -> None:
        try:
            confirmed = await self.manager.async_confirm_target(target)
        finally:
            self._checking = False
        if self._crossing is not crossing:
            return
        if self.manager.state.heat_state is False or not self.manager.temperature_is_fresh:
            self._crossing = None
        elif confirmed:
            self._crossing = None
            self._reached = True
            self._fire(
                "target_temperature_reached",
                temperature=self.manager.state.current_temperature,
                target=target,
            )
