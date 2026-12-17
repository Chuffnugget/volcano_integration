"""Per-device display dimming. The delay lives entirely in Home Assistant."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .const import BT_STATUS_CONNECTED
from .models import VolcanoState

if TYPE_CHECKING:
    from .bluetooth_coordinator import VolcanoBTManager

_LOGGER = logging.getLogger(__name__)
MIN_STANDBY_DELAY = 10
MAX_STANDBY_DELAY = 300
DEFAULT_STANDBY_DELAY = 300
STANDBY_STATES = ["Disabled", "Active", "Idle", "Standby"]
_OPTION = "auto_standby"


class BrightnessCheckError(HomeAssistantError):
    """Reading the display failed before any automatic write was attempted."""


class AutoStandby:
    """Remember the active brightness before dimming, even across a restart."""

    def __init__(self, manager: VolcanoBTManager, entry_id: str) -> None:
        self.manager = manager
        self._entry = manager.hass.config_entries.async_get_entry(entry_id)
        options = self._entry.options.get(_OPTION, {}) if self._entry else {}
        self.enabled: bool = options.get("enabled", False)
        self._active: int | None = options.get("active_brightness")
        self.standby_brightness: int = options.get("standby_brightness", 10)
        self.dim_level: int | None = None
        # Older entries stored whole minutes, including 0 for immediate dimming.
        delay = options.get("standby_delay_seconds", DEFAULT_STANDBY_DELAY)
        if "standby_delay" in options and "standby_delay_seconds" not in options:
            delay = options["standby_delay"] * 60
        self.standby_delay = max(MIN_STANDBY_DELAY, min(delay, MAX_STANDBY_DELAY))
        self._restore_from: int | None = options.get("restore_from")
        self._prior_dim: int | None = options.get("prior_dim")
        self._last_panel: int | None = options.get("last_panel", self._restore_from)
        self._unconfirmed_write: tuple[int, int | None] | None = None
        self._resume_on_read = False
        self._mode: str | None = None if self.enabled else "Disabled"
        self.error: str | None = None
        self.standby_at: datetime | None = None
        self._cancel: Callable[[], None] | None = None
        self._writer: asyncio.Task[None] | None = None
        self.pending: int | None = None
        self._display_revision = 0
        if "standby_delay" in options:
            self._save()

    @property
    def status(self) -> str | None:
        """Don't report Standby to automations until the device confirms the dim."""
        if self._mode == "Standby" and self.pending is not None:
            return "Idle"
        return self._mode

    @property
    def active_brightness(self) -> int | None:
        """Follow the device until the user picks a level or enables dimming."""
        return self._active if self._active is not None else self.manager.state.led_brightness

    def _save(self) -> None:
        settings = {
            "enabled": self.enabled,
            "active_brightness": self._active,
            "standby_brightness": self.standby_brightness,
            "standby_delay_seconds": self.standby_delay,
        }
        if self._restore_from is not None:
            settings["restore_from"] = self._restore_from
        if self._prior_dim is not None:
            settings["prior_dim"] = self._prior_dim
        if self._last_panel is not None or self._restore_from is not None:
            settings["last_panel"] = self._last_panel
        if self._entry and self._entry.options.get(_OPTION) != settings:
            self.manager.hass.config_entries.async_update_entry(
                self._entry, options={**self._entry.options, _OPTION: settings}
            )

    def _remember_dim(self, level: int | None) -> None:
        """Retain ownership of a dim until the screen is restored or changed."""
        if self._restore_from != level or self._prior_dim is not None:
            self._restore_from = level
            self._prior_dim = None
            self._save()

    @callback
    def configure(
        self,
        *,
        enabled: bool | None = None,
        active_brightness: int | None = None,
        standby_brightness: int | None = None,
        standby_delay: int | None = None,
    ) -> None:
        """Changing a brightness preset leaves the current countdown intact."""
        self._display_revision += 1
        was_enabled = self.enabled
        previous_delay = self.standby_delay
        if active_brightness is not None:
            self._active = active_brightness
            # An explicit preset chosen offline takes priority at the next connection.
            self._last_panel = None
        if standby_brightness is not None:
            self.standby_brightness = standby_brightness
        if standby_delay is not None:
            self.standby_delay = standby_delay
        if enabled is not None:
            self.enabled = enabled
        if self.enabled:
            if active_brightness is not None:
                self.manager.normal_brightness_changed()
            self._active = self.active_brightness
        self._save()
        if was_enabled and not self.enabled:
            was_dimmed = self._mode == "Standby"
            self.reset()
            if (
                self.manager.connected
                and self.manager.supports_standby
                and (was_dimmed or self._restore_from is not None)
            ):
                self._request(self._active)
        elif self.enabled:
            if self._mode == "Standby":
                # A new delay applies to the next idle period. Keep the screen asleep.
                if active_brightness is not None or standby_brightness is not None:
                    self._dim(editing_preset=standby_brightness is not None)
            elif self._mode == "Idle" and self.standby_delay == previous_delay:
                if active_brightness is not None:
                    self._request(self._active)
            else:
                self._evaluate()
        self.manager.notify_listeners()

    @callback
    def observe(self, previous: VolcanoState, last: VolcanoState) -> None:
        """Ignore passive readings, including the temperature changing as it cools."""
        state = self.manager.state
        if not self.manager.connected:
            if (
                self.enabled
                and previous.bt_status == BT_STATUS_CONNECTED
                and last.led_brightness is not None
            ):
                # A low normal level can make the final dim a no-op. Still
                # remember the panel so a manual edit while offline survives.
                self._last_panel = last.led_brightness
                self._save()
            self.reset()
            self._unconfirmed_write = None
            return
        brightness = state.led_brightness
        if (
            self.enabled
            and (previous.bt_status != BT_STATUS_CONNECTED or last.led_brightness is None)
            and self._last_panel is not None
            and brightness is not None
            and brightness not in (self._last_panel, self._restore_from, self._prior_dim)
        ):
            self._active = brightness
            self._save()
        if (
            self._restore_from is not None
            and brightness is not None
            and (previous.bt_status != BT_STATUS_CONNECTED or previous.led_brightness != brightness)
        ):
            # A missing first reading is inconclusive. A different, valid reading
            # means the screen is already restored or has been changed elsewhere.
            if (
                brightness not in (self._restore_from, self._prior_dim)
                or brightness == self._active
            ):
                self._remember_dim(None)
            else:
                self._remember_dim(brightness)
                if not self.enabled and self.manager.supports_standby and not self.error:
                    self._request(self._active)
        if not self.enabled:
            # A write-only panel cannot report our saved dim. Try one acknowledged
            # restore on connection, never on a failed read or a later status update.
            if (
                previous.bt_status != BT_STATUS_CONNECTED
                and self._restore_from is not None
                and self.manager.supports_standby
                and not self.manager.can_read_brightness
            ):
                self._request(self._active)
            return
        if self._active is None and state.led_brightness is not None:
            self._active = state.led_brightness
            self._save()
            self._evaluate()
            return
        target_changed = (
            last.target_temperature is not None
            and state.target_temperature is not None
            and last.target_temperature != state.target_temperature
        )
        if target_changed:
            self._display_revision += 1
        if (
            target_changed
            or previous.bt_status != BT_STATUS_CONNECTED
            or previous.heat_state != state.heat_state
            or previous.pump_state != state.pump_state
        ):
            self._evaluate()

    def before_dim(self, brightness: int) -> None:
        """Remember a possible dim even if the connection drops before the reply."""
        if brightness != self._restore_from:
            # Editing a dimmed screen can fail, leaving the *previous* dim in place.
            self._prior_dim = self._restore_from
            self._restore_from = brightness
            self._save()

    @property
    def restoring_display(self) -> bool:
        """A previous automatic dim may still be on the panel."""
        return self.dim_level is None and (
            self._restore_from is not None or self._unconfirmed_write is not None
        )

    def reconcile_brightness(self, brightness: int, previous: int | None) -> None:
        """Reconcile one fresh reading with the last automatic change."""
        requested = None
        if self._unconfirmed_write is not None:
            # The immediate readback is already in the cache. Compare this
            # fresh sample with the panel level from *before* the write.
            requested, previous = self._unconfirmed_write
            self._unconfirmed_write = None
            if self._restore_from == requested and brightness != requested:
                self._remember_dim(self._prior_dim if brightness == self._prior_dim else None)
        if brightness != requested:
            if (
                self.pending is not None
                and self.dim_level is None
                and brightness not in (previous, self._restore_from)
            ):
                # An offline preset clears the saved panel level. Treat a late
                # first sample like one read during connect, before applying it.
                if self.enabled and previous is None and self._last_panel is None:
                    return
                # A wake has already started the countdown. Use the fresher
                # panel level without starting it twice or overwriting the edit.
                self.pending = None
                if self.enabled:
                    self._active = brightness
                    self._save()
                self.manager.notify_listeners()
            elif previous is not None and brightness not in (previous, self._restore_from):
                self.activity(brightness=brightness)
            elif self._resume_on_read:
                # A failed pre-check sent no write. Finish a sleeping screen's
                # preset edit in place, or restart the interrupted idle timer.
                if brightness == self._restore_from and self.dim_level is not None:
                    self._resume_on_read = False
                    self.error = None
                    self._mode = "Standby"
                    self._request(self.dim_level)
                else:
                    self._evaluate()
                self.manager.notify_listeners()
            return
        if self.error and self.pending is None:
            self.error = None
            if self.enabled:
                state = self.manager.state
                if (
                    brightness == self.dim_level
                    and state.heat_state is False
                    and state.pump_state is False
                    and not self.manager.starting_output
                ):
                    self._mode = "Standby"
                    if brightness != self._active:
                        self._remember_dim(brightness)
                else:
                    self._evaluate()
            self.manager.notify_listeners()

    @callback
    def activity(self, *, brightness: int | None = None) -> None:
        """A manual change takes precedence over a queued automatic adjustment."""
        self._display_revision += 1
        if brightness is not None:
            # Disabling can queue a restore behind an in-flight dim. A manual
            # brightness change made after that request must still win.
            self.pending = None
            self._unconfirmed_write = None
            self._remember_dim(None)
            if not self.enabled and self.error:
                self.error = None
                self.manager.notify_listeners()
        if not self.enabled or not self.manager.connected:
            return
        if brightness is not None:
            self._active = brightness
            self._save()
        self._evaluate()
        self.manager.notify_listeners()

    def _cancel_timer(self) -> None:
        if self._cancel:
            self._cancel()
            self._cancel = None
        self.standby_at = None

    @callback
    def reset(self) -> None:
        """Forget work from this connection, retaining only the preferences."""
        self._cancel_timer()
        self._mode = None if self.enabled else "Disabled"
        self.dim_level = None
        self.pending = None
        self._resume_on_read = False
        self.error = None

    async def async_display_action(self, action: str) -> None:
        """Run an explicit display request without changing the saved presets."""
        manager = self.manager
        if not self.enabled:
            raise HomeAssistantError("Enable Auto Standby first")
        if not manager.connected or manager.disconnecting:
            raise HomeAssistantError("Volcano is not connected")
        if not manager.supports_standby:
            raise HomeAssistantError("This Volcano cannot confirm brightness changes")
        if self._active is None:
            raise HomeAssistantError("Choose an active brightness first")
        generation = manager.connection_generation
        # A wake or preset edit can finish while an older dim is still
        # waiting for the Bluetooth lock to check heat and air.
        self._display_revision += 1
        revision = self._display_revision
        if action != "wake_display":
            await manager.wait_until_outputs_off(2, check_once=True)
            if revision != self._display_revision:
                raise HomeAssistantError("Volcano display request was superseded")

        if action == "enter_standby":
            self.reset()
            self._dim()
        else:
            self._evaluate()
        manager.notify_listeners()
        if self._writer and not self._writer.done():
            # Cancelling one script must not cancel another request on the shared writer.
            await asyncio.shield(self._writer)
        expected = self.dim_level if action == "enter_standby" else self._active
        if (
            not manager.connected
            or manager.disconnecting
            or manager.connection_generation != generation
            or revision != self._display_revision
            or not self.enabled
            or manager.state.led_brightness != expected
            or (action == "enter_standby") != (self.status == "Standby")
            or (action == "restart_standby_countdown" and self.standby_at is None)
        ):
            raise HomeAssistantError(self.error or "Volcano display request was interrupted")

    def _evaluate(self) -> None:
        self.reset()
        if not self.manager.connected:
            return
        state = self.manager.state
        if not self.manager.supports_standby:
            self.error = "This Volcano cannot confirm brightness changes."
            return
        if self._active is None:
            self.error = "Choose an active brightness before dimming."
            return
        if state.heat_state or state.pump_state or self.manager.starting_output:
            self._mode = "Active"
        elif state.heat_state is False and state.pump_state is False:
            self._mode = "Idle"
            self.standby_at = dt_util.utcnow() + timedelta(seconds=self.standby_delay)
            self._cancel = async_track_point_in_utc_time(
                self.manager.hass, self._expired, self.standby_at
            )
        else:
            # Never dim on a missing or corrupt heat/air report.
            self.error = "Waiting for heater and air status."
        if (
            self._last_panel is not None
            and self._restore_from is None
            and self.manager.last_readings.led_brightness is None
            and self.manager.can_read_brightness
        ):
            # Wait for a late read before overwriting an offline panel edit.
            # Write-only displays can only confirm the level by acknowledging a write.
            return
        self._request(self._active)

    @callback
    def _expired(self, now: datetime) -> None:
        if self.standby_at is None or now < self.standby_at:
            return
        self._cancel = None
        self.standby_at = None
        self._dim()
        self.manager.notify_listeners()

    def _dim(self, *, editing_preset: bool = False) -> None:
        """Keep the saved preset even when the display is already dimmer."""
        assert self._active is not None
        level = min(self._active, self.standby_brightness)
        current = self.manager.state.led_brightness
        # An explicit slider edit can brighten a sleeping display up to normal.
        if not editing_preset and current is not None:
            level = min(level, current)
        self._mode = "Standby"
        self.dim_level = level
        self._request(level)

    def _request(self, brightness: int | None) -> None:
        # If a write is in flight, keep the latest request even when it matches
        # the old reading. The pending write may change that reading.
        self.pending = brightness
        if self._writer is None or self._writer.done():
            # A dim must check the panel even if the cached value already matches.
            if brightness is None or (
                self._mode != "Standby"
                and self._unconfirmed_write is None
                and brightness == self.manager.state.led_brightness
            ):
                self.pending = None
                return
            self._writer = self.manager.hass.async_create_task(
                self._apply(), "Volcano display brightness", eager_start=False
            )

    async def _apply(self) -> None:
        while (brightness := self.pending) is not None:
            dimming = self._mode == "Standby"
            previous = self.manager.last_readings.led_brightness
            try:
                await self.manager.async_apply_standby(brightness)
            except HomeAssistantError as err:
                check_failed = isinstance(err, BrightnessCheckError)
                if not check_failed and self.manager.connected:
                    self._unconfirmed_write = brightness, previous
                if self.pending == brightness:
                    self._mode = None if self.enabled else "Disabled"
                    self._cancel_timer()
                    self._resume_on_read = check_failed
                    self.error = (
                        "Could not read display brightness before dimming."
                        if check_failed
                        else f"Could not set display brightness to {brightness}%."
                    )
                    _LOGGER.debug("Auto Standby brightness failed: %s", err)
            else:
                if self.manager.connected and self.manager.state.led_brightness == brightness:
                    self._unconfirmed_write = None
                    if dimming and self.dim_level == brightness and self._active != brightness:
                        # The display may already have been at the dim level when
                        # normal brightness was raised. Check it again on wake.
                        self._remember_dim(brightness)
                    elif not dimming:
                        self._remember_dim(None)
            if self.pending == brightness:
                self.pending = None
                self.manager.notify_listeners()
