"""Bluetooth connection, commands and polling for one Volcano."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext, suppress
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from bleak import BleakClient, BleakError
from bleak.exc import BleakCharacteristicNotFoundError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import persistent_notification
from homeassistant.components.bluetooth import async_ble_device_from_address
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util

from .activity import Activity
from .const import (
    BT_STATUS_CONNECTED,
    BT_STATUS_CONNECTING,
    BT_STATUS_DISCONNECTED,
    CONNECT_WAIT_TIMEOUT,
    DOMAIN,
    IO_TIMEOUT,
    MAX_BRIGHTNESS,
    MAX_READING_CELSIUS,
    MAX_RECONNECT_INTERVAL,
    MAX_SHUTOFF_MINUTES,
    MIN_BRIGHTNESS,
    MIN_SHUTOFF_MINUTES,
    RECONNECT_INTERVAL,
    REGISTER2_UUID,
    REGISTER3_UUID,
    SETTINGS_POLL_INTERVAL,
    TEMP_POLL_INTERVAL,
    TEMPERATURE_TIMEOUT,
    UUID_AUTO_SHUT_OFF_SETTING,
    UUID_BLE_FIRMWARE_VERSION,
    UUID_FIRMWARE_VERSION,
    UUID_HEAT_OFF,
    UUID_HEAT_ON,
    UUID_HEATER_SETPOINT,
    UUID_HOURS_OF_OPERATION,
    UUID_LED_BRIGHTNESS,
    UUID_MINUTES_OF_OPERATION,
    UUID_PUMP_NOTIFICATIONS,
    UUID_PUMP_OFF,
    UUID_PUMP_ON,
    UUID_SERIAL_NUMBER,
    UUID_TEMP,
)
from .events import fire_device_event
from .models import VolcanoState
from .protocol import (
    ProtocolError,
    decode_brightness,
    decode_reported_temperature,
    decode_shutoff_minutes,
    decode_status,
    decode_temperature,
    decode_temperature_unit,
    decode_text,
    decode_uint,
    decode_vibration,
    encode_temperature,
    encode_temperature_unit,
    encode_vibration,
)
from .standby import AutoStandby, BrightnessCheckError
from .temperature_triggers import publish_sample

_LOGGER = logging.getLogger(__name__)
CONNECTION_ERRORS = (BleakError, TimeoutError, OSError, EOFError, ProtocolError)
MAX_FAILED_POLLS = 3
OFF_READ_GRACE = 0.2
DISCONNECT_DIM_TIMEOUT = 1
BRIGHTNESS_POLL_INTERVAL = 5
WRITE_MODES = {"write", "write-without-response"}
SETTING_UUIDS = {UUID_HEATER_SETPOINT, UUID_LED_BRIGHTNESS, UUID_AUTO_SHUT_OFF_SETTING}
OFF_OUTPUTS = {UUID_HEAT_OFF: "heat", UUID_PUMP_OFF: "air"}
ON_TO_OFF = {UUID_HEAT_ON: UUID_HEAT_OFF, UUID_PUMP_ON: UUID_PUMP_OFF}
OPPOSITE_COMMAND = {**ON_TO_OFF, **{off: on for on, off in ON_TO_OFF.items()}}
METADATA_READS = (
    (UUID_BLE_FIRMWARE_VERSION, "ble_firmware_version", decode_text),
    (UUID_SERIAL_NUMBER, "serial_number", decode_text),
    (UUID_FIRMWARE_VERSION, "firmware_version", decode_text),
)
BRIGHTNESS_READING = (UUID_LED_BRIGHTNESS, "led_brightness", decode_brightness)
SETTINGS_READS = (
    BRIGHTNESS_READING,
    (UUID_AUTO_SHUT_OFF_SETTING, "auto_shut_off_setting", decode_shutoff_minutes),
    (UUID_HOURS_OF_OPERATION, "hours_of_operation", decode_uint),
    (UUID_MINUTES_OF_OPERATION, "minutes_of_operation", decode_uint),
    (REGISTER3_UUID, "vibration", decode_vibration),
)
DEFERRED_READS = {
    reading[1]: reading
    for reading in (
        *SETTINGS_READS,
        (UUID_HEATER_SETPOINT, "target_temperature", decode_temperature),
        (REGISTER2_UUID, "temperature_unit", decode_temperature_unit),
    )
}


class _OptionalReadError(HomeAssistantError):
    """An advertised read failed while the Bluetooth connection was still up."""


class _OffReadInterrupted(HomeAssistantError):
    """Another OFF needs the link before this confirmation has finished."""

    def __init__(self, deadline: float) -> None:
        super().__init__("Volcano status read interrupted by another OFF command")
        self.deadline = deadline


async def async_wait_for_stop(operation: asyncio.Task[None]) -> None:
    """A cancelled HA action leaves its OFF task running and reports any late failure."""

    def report_failure(task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.error("%s failed after the caller left: %s", task.get_name(), error)

    try:
        # Unlike shield, wait doesn't also report the abandoned result to HA.
        await asyncio.wait({operation})
    except asyncio.CancelledError:
        operation.add_done_callback(report_failure)
        raise
    operation.result()


async def _finish_cleanup(cleanup: asyncio.Task[None]) -> None:
    """Finish the BLE operation before passing cancellation back to the caller."""
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.wait({cleanup})
        except asyncio.CancelledError:
            cancelled = True
    cleanup.result()
    if cancelled:
        raise asyncio.CancelledError


@dataclass(slots=True)
class _OutputReports:
    """Status reports for one Bluetooth attempt, including its final shutdown."""

    sequence: int = 0
    confirmed_disconnect: int = 0
    closing_for_recovery: bool = False


type StopRequest = tuple[_OutputReports, int]
type StartRevision = tuple[int, int, int]


@dataclass(slots=True)
class _TimedPump:
    """One timed start, from the first write until the first confirmed OFF."""

    seconds: int
    finished: asyncio.Future[None]
    deadline: float | None = None
    stopped: bool = False
    completed: bool = False


@dataclass(slots=True)
class _SettingEdit:
    """One manual edit, reserved before waiting for Bluetooth or a unit change."""

    field: str
    generation: int
    deferred_by: _TimedPump | None
    readable: bool
    panel_changed: bool = False


class VolcanoBTManager:
    """A user-controlled persistent connection with one cancellable worker."""

    def __init__(self, hass: HomeAssistant, bt_address: str, *, config_entry_id: str) -> None:
        self.hass = hass
        self.bt_address = bt_address
        self._config_entry_id = config_entry_id
        self.state = VolcanoState()
        self.activity = Activity()
        self.last_readings = self.state
        self._client: BleakClientWithServiceCache | None = None
        self._use_services_cache = True
        self._run_task: asyncio.Task | None = None
        self._disconnect_task: asyncio.Task[None] | None = None
        self._disconnect_callers = 0
        self._off_completions: set[asyncio.Future[None]] = set()
        self._requested = False
        self._closed = False
        self._lifecycle_lock = asyncio.Lock()
        self._io_lock = asyncio.Lock()
        self._poll_deadline: asyncio.Timeout | None = None
        self._interruptible_deadline: asyncio.Timeout | None = None
        self._off_waiters = 0
        self._rollback_waiters = 0
        self._pending_off: dict[asyncio.Future[bool], str] = {}
        self._failed_polls = 0
        # Only display-unit commands need to wait for a unit change to settle.
        self._unit_lock = asyncio.Lock()
        self._latest_edits: dict[str, _SettingEdit] = {}
        self._normal_brightness_revision = 0
        self._disconnected = asyncio.Event()
        self._retry_now = asyncio.Event()
        self._changed = asyncio.Event()
        self._listeners: set[Callable[[], None]] = set()
        self._generation = 0
        self._reports = _OutputReports()
        self._poll_status = False
        self._refresh_status = False
        self._unit_subscribed = False
        self._status_received = False
        self._unit_write_acknowledged = False
        self._notified_outputs: set[str] = set()
        self._output_revisions = dict.fromkeys(OFF_OUTPUTS, 0)
        self._last_stop = dict.fromkeys(OFF_OUTPUTS, 0)
        self._timed_pump: _TimedPump | None = None
        self._heater_cycle_revision = 0
        # Each start only invalidates OFF for its own output, until superseded.
        self._pending_starts: dict[asyncio.Future[None], tuple[str, StartRevision]] = {}
        self._unit_write_uncertain = False
        self._confirming_unit: str | None = None
        self._target_revision = 0
        self._readable_settings: set[str] = set()
        self._last_unit_notification = 0
        self._unit_sequence = 0
        self._temperature_sequence = 0
        self._last_failed_sample = 0
        self._temperature_read_at: float | None = None
        self.standby = AutoStandby(self, config_entry_id)

    @property
    def reconnecting(self) -> bool:
        """A lost connection should be retried unless teardown was intentional."""
        return self._requested and not self._closed and not self.disconnecting

    @property
    def temperature_read_at(self) -> float | None:
        """Monotonic time of the latest temperature sample on this link."""
        return self._temperature_read_at

    @property
    def heater_cycle_revision(self) -> int:
        """Track heater commands and OFF reports that invalidate a crossing."""
        return self._heater_cycle_revision

    @property
    def temperature_is_fresh(self) -> bool:
        """A target check can queue behind other Bluetooth commands for seconds."""
        return (
            self.state.current_temperature is not None
            and self._temperature_read_at is not None
            and asyncio.get_running_loop().time() - self._temperature_read_at
            <= 5 * TEMP_POLL_INTERVAL
        )

    @property
    def connection_generation(self) -> int:
        """Bind outstanding automation requests to this Bluetooth connection."""
        return self._generation

    @property
    def disconnecting(self) -> bool:
        return self._disconnect_task is not None and not self._disconnect_task.done()

    @property
    def starting_output(self) -> bool:
        """A start waiting for confirmation must not be mistaken for idle."""
        return bool(self._pending_starts)

    @property
    def connected(self) -> bool:
        """Ready means initialization and subscriptions have completed."""
        return not self._closed and self._link_active

    @property
    def _link_active(self) -> bool:
        """An OFF or rollback can still use BLE while unload blocks new commands."""
        return (
            self._requested
            and self.state.bt_status == BT_STATUS_CONNECTED
            and self._client is not None
            and self._client.is_connected
            and not self._disconnected.is_set()
        )

    @property
    def connection_requested(self) -> bool:
        return self._requested

    def _properties(self, uuid: str) -> set[str]:
        if self._client is None:
            return set()
        characteristic = self._client.services.get_characteristic(uuid)
        return set(characteristic.properties) if characteristic is not None else set()

    def supports_write(self, uuid: str) -> bool:
        """Only offer an ON command when its matching OFF command is writable."""
        return bool(self._properties(uuid) & WRITE_MODES) and (
            uuid not in ON_TO_OFF or bool(self._properties(ON_TO_OFF[uuid]) & WRITE_MODES)
        )

    @property
    def supports_temperature_unit(self) -> bool:
        """Only offer changes when we can write and confirm the unit."""
        properties = self._properties(REGISTER2_UUID)
        return bool(properties & WRITE_MODES) and ("read" in properties or self._unit_subscribed)

    @property
    def supports_standby(self) -> bool:
        """Require either an acknowledged write or a brightness readback."""
        properties = self._properties(UUID_LED_BRIGHTNESS)
        return "write" in properties or {"read", "write-without-response"} <= properties

    @property
    def can_read_brightness(self) -> bool:
        return "read" in self._properties(UUID_LED_BRIGHTNESS)

    @property
    def supports_vibration(self) -> bool:
        """Vibration changes require readback of the same register."""
        properties = self._properties(REGISTER3_UUID)
        return bool(properties & WRITE_MODES) and "read" in properties

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Subscribe to state changes and return the unsubscribe callback."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _wake_waiters(self) -> None:
        previous_event, self._changed = self._changed, asyncio.Event()
        previous_event.set()

    @callback
    def _publish_settings(self, **changes: Any) -> None:
        """A fresh panel edit supersedes a delayed write, even if later changed back."""
        for field, value in changes.items():
            edit = self._latest_edits.get(field)
            if edit and value is not None and value != getattr(self.last_readings, field):
                # A command waiting for this poll can enter the deferral
                # window before it gets the lock. Remember changes from submission.
                edit.panel_changed = True
        self._publish(**changes)

    @callback
    def _publish(self, **changes: Any) -> None:
        # Cancelling a retry can change connection_requested while disconnected.
        changes["connection_requested"] = self._requested
        updated = replace(self.state, **changes)
        if updated.target_temperature != self.state.target_temperature:
            self._target_revision += 1
        previous = self.state
        self.state = updated
        # Remember OFF even if a fresh panel start arrives before the timer
        # task can run. Its eventual cleanup must never stop that new run.
        run = self._timed_pump
        if run and run.deadline is not None and updated.pump_state is False:
            run.stopped = True
            self._timed_pump = None
        # Wake waiters even when two consecutive temperature samples are equal.
        self._wake_waiters()
        if updated != previous:
            # Keep real entity values unknown after a failed read. Compare the next
            # good sample against the last valid one on this connection only.
            last = self.last_readings
            self.last_readings = (
                replace(last, **{key: value for key, value in changes.items() if value is not None})
                if self.connected
                else updated
            )
            # If the other output was already on, we joined an existing session.
            self.activity.observe(
                updated,
                self.connected,
                started_here=bool(self._pending_starts)
                and (updated.heat_state is False or self.start_pending(UUID_HEAT_ON))
                and (updated.pump_state is False or self.start_pending(UUID_PUMP_ON)),
            )
            self.standby.observe(previous, last)
            self.notify_listeners()
        # An unchanged temperature is still a fresh sample for a stability rule.
        publish_sample(self, self._config_entry_id, sampled="current_temperature" in changes)

    @callback
    def notify_listeners(self) -> None:
        """Push device readings or local settings without extra Bluetooth reads."""
        for listener in tuple(self._listeners):
            try:
                listener()
            except Exception:
                # One entity must not stop polling or other entity updates.
                _LOGGER.exception("Error updating a Volcano entity")

    @callback
    def _invalidate(self) -> None:
        """Clear readings and confirmation flags for the previous connection."""
        self.standby.reset()
        self._timed_pump = None
        for off in OFF_OUTPUTS:
            self._resolve_off(off, False)
        self._temperature_read_at = None
        self._poll_status = False
        self._refresh_status = False
        self._unit_subscribed = False
        self._status_received = False
        self._unit_write_acknowledged = False
        self._notified_outputs.clear()
        self._unit_write_uncertain = False
        self._last_unit_notification = 0
        self._readable_settings.clear()
        self._publish(
            bt_status=BT_STATUS_DISCONNECTED,
            current_temperature=None,
            temperature_below_range=False,
            target_temperature=None,
            temperature_unit=None,
            temperature_unit_fallback=None,
            heat_state=None,
            pump_state=None,
            raw_status=None,
            auto_shut_off_setting=None,
            led_brightness=None,
            hours_of_operation=None,
            minutes_of_operation=None,
            vibration=None,
        )

    async def async_user_connect(self) -> None:
        """Start one worker, or wake an existing worker from backoff."""
        async with self._lifecycle_lock:
            if self._closed:
                raise HomeAssistantError("Volcano integration is unloaded or shutting down")
            self._requested = True
            self._publish()
            if self._run_task is None or self._run_task.done():
                self._run_task = self.hass.async_create_background_task(
                    self._run(), f"volcano {self.bt_address}"
                )
            else:
                self._retry_now.set()

    async def async_user_disconnect(self) -> None:
        """Turn off both outputs before disconnecting, or cancel a pending connection."""
        # Join before checking the link. An earlier OFF may have just lost Bluetooth.
        operation = self._disconnect_task
        if (operation is None or operation.done()) and not self.connected:
            # Cancelling a pending connection waits until the worker releases BLE.
            async with self._lifecycle_lock:
                if self._closed:
                    raise HomeAssistantError("Volcano integration is unloaded or shutting down")
                if not self.connected:
                    await self._stop_locked()
                    return
            operation = self._disconnect_task
        if operation is None or operation.done():
            # Publish the task before an immediate OFF reply can start an idle
            # automation during a disconnect.
            operation = self.hass.async_create_task(
                self._disconnect_outputs(), "Volcano disconnect", eager_start=False
            )
            self._disconnect_task = operation
            self._disconnect_callers = 0
        else:
            operation.remove_done_callback(self._report_disconnect_failure)
        self._disconnect_callers += 1
        try:
            # wait() leaves the OFF writes running if a caller is cancelled, without
            # reporting a second exception for each abandoned shielded future.
            await asyncio.wait({operation})
        except asyncio.CancelledError:
            if self._disconnect_task is operation:
                self._disconnect_callers -= 1
                if not self._disconnect_callers:
                    operation.add_done_callback(self._report_disconnect_failure)
            raise
        self._finish_disconnect(operation)
        operation.result()

    def _finish_disconnect(self, task: asyncio.Task[None]) -> None:
        if self._disconnect_task is task:
            self._disconnect_task = None
            # A refused OFF leaves the link usable without a new BLE reading.
            if self.connected:
                self._wake_waiters()
                self.notify_listeners()

    def _report_disconnect_failure(self, task: asyncio.Task[None]) -> None:
        self._finish_disconnect(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOGGER.error("Volcano Disconnect failed after the caller left: %s", error)

    async def _disconnect_outputs(self) -> None:
        async with self._lifecycle_lock:
            try:
                async with self._off_lock():
                    if not self._link_active:
                        raise HomeAssistantError("Volcano is no longer connected")
                    shutdown_confirmed = await self._turn_off_outputs()
                    if shutdown_confirmed and self.standby.enabled and self.supports_standby:
                        await self._dim_for_disconnect()
                        if not await self._outputs_still_off():
                            self.standby.activity()
                            raise HomeAssistantError("Heat or air status changed during disconnect")
                    if shutdown_confirmed:
                        self._reports.confirmed_disconnect = self._reports.sequence
                    # Reject commands queued behind the OFF writes before releasing I/O.
                    self._requested = False
            except (HomeAssistantError, *CONNECTION_ERRORS) as err:
                if self.connected:
                    detail = "Bluetooth is still connected. Check the Volcano and retry."
                elif self._link_active:
                    detail = "The integration is unloading. Check heat and air on the Volcano."
                else:
                    await self._stop_locked()
                    detail = "Bluetooth was lost. Check heat and air on the Volcano itself."
                self._shutdown_failed("disconnect", (UUID_HEAT_OFF, UUID_PUMP_OFF))
                raise HomeAssistantError(f"{err}. {detail}") from err
            await self._stop_locked()
            if not shutdown_confirmed:
                self._shutdown_failed("disconnect", (UUID_HEAT_OFF, UUID_PUMP_OFF))
                message = (
                    "Both OFF commands were acknowledged, but this Volcano did not report "
                    "its heat or air status. Bluetooth has been disconnected. "
                    "Check that heat and air are off on the device."
                )
                _LOGGER.warning("Volcano %s: %s", self.bt_address, message)
                persistent_notification.async_create(
                    self.hass,
                    message,
                    title="Volcano: check heat and air",
                    notification_id=f"{DOMAIN}_{self._config_entry_id}_shutdown_unconfirmed",
                )

    async def _outputs_still_off(self) -> bool:
        """Check for a panel start while the Bluetooth lock was busy with brightness."""
        # Never overrule an ON or unknown notification with a later stale read.
        if not self._link_active or not OFF_OUTPUTS.keys() <= self._reported_outputs():
            return False
        if "read" in self._properties(UUID_PUMP_NOTIFICATIONS):
            sequence = self._reports.sequence
            try:
                async with self._interruptible_io(limit=1):
                    fresh = await self._read_status()
            except CONNECTION_ERRORS:
                fresh = False
            if not fresh and sequence == self._reports.sequence:
                # With no fresh notification either, even an interrupted
                # read must invalidate the earlier OFF and resume polling.
                if self._link_active:
                    self._refresh_status = True
                    self._notified_outputs.clear()
                    self._publish(heat_state=None, pump_state=None, raw_status=None)
                return False
        return self._link_active and OFF_OUTPUTS.keys() <= self._reported_outputs()

    async def _dim_for_disconnect(self) -> None:
        """Best effort while Disconnect still owns the Bluetooth lock."""
        if not self.connected:
            return
        try:
            async with asyncio.timeout(DISCONNECT_DIM_TIMEOUT):
                await self._read_fields((BRIGHTNESS_READING,))
                current = self.state.led_brightness
                if current is None or not await self._outputs_still_off():
                    return
                normal = self.standby.active_brightness
                if not self.connected or not self.standby.enabled or normal is None:
                    return
                level = min(normal, self.standby.standby_brightness)
                if level < current:
                    async with self._interruptible_io():
                        self.standby.before_dim(level)
                        await self._write_brightness(level)
        except (HomeAssistantError, *CONNECTION_ERRORS) as err:
            _LOGGER.debug("Could not dim the display before disconnecting: %s", err)

    @callback
    def async_track_stop(self, operation: asyncio.Task[None]) -> None:
        """Keep BLE open for shutdown without waiting on the calling script."""
        # Stop all can cancel its own caller. Track only the dedicated task.
        self._off_completions.add(operation)
        operation.add_done_callback(self._off_completions.discard)

    def _shutdown_failed(self, action: str, outputs: tuple[str, ...]) -> None:
        """Signal uncertainty. A lost acknowledgement does not prove an output is on."""
        fire_device_event(
            self,
            self._config_entry_id,
            "shutdown_failed",
            action=action,
            outputs=[OFF_OUTPUTS[uuid] for uuid in outputs],
        )

    def capture_stop_request(self) -> StopRequest:
        """Bind OFF to this connection before waiting for scripts or permissions."""
        return self._reports, self._reports.sequence

    def _stopped_by_disconnect(self, request: StopRequest) -> bool:
        """Only a fresh, final OFF report can satisfy a stop on the original link."""
        reports, sequence = request
        if sequence < reports.confirmed_disconnect == reports.sequence:
            return True
        if reports is not self._reports:
            raise HomeAssistantError("Volcano reconnected before the OFF command")
        return False

    async def async_stop_outputs(self, *, request: StopRequest | None = None) -> None:
        """Turn off heat and air and check the result while keeping Bluetooth connected."""
        await self._stop_outputs((UUID_HEAT_OFF, UUID_PUMP_OFF), b"\x00", request)

    async def _stop_outputs(
        self,
        outputs: tuple[str, ...],
        payload: bytes,
        request: StopRequest | None,
        *,
        timed: _TimedPump | None = None,
    ) -> bool:
        """Finish OFF even if cancelled. Return whether this request sent the stop."""
        if self._closed and timed is None and asyncio.current_task() not in self._off_completions:
            raise HomeAssistantError("Volcano integration is unloaded or shutting down")

        request = request or self.capture_stop_request()
        sent = False
        if len(outputs) == 2:
            action = "stop_all"
        else:
            action = "heat_off" if outputs[0] == UUID_HEAT_OFF else "pump_off"

        async def stop() -> None:
            nonlocal sent
            # The panel or another OFF may have ended the timed run while
            # we waited for the I/O lock.
            if timed is not None and timed.stopped:
                return
            sent = True
            if not await self._turn_off_outputs(outputs, payload):
                if len(outputs) == 1:
                    raise HomeAssistantError(
                        f"Volcano did not confirm that {OFF_OUTPUTS[outputs[0]]} is off"
                    )
                raise HomeAssistantError(
                    "Both OFF commands were acknowledged, but the Volcano did not report "
                    "its heat or air status. Check the device."
                )

        async def run() -> None:
            try:
                # Workflow cleanup can outlast a reconnect. Don't interrupt
                # the new session's I/O to finish a stop on the old one.
                if self._stopped_by_disconnect(request):
                    return
                try:
                    await self._command(stop, off=request)
                except _OffReadInterrupted as interrupted:
                    await self._wait_for_off_report(outputs[0], interrupted.deadline)
            except HomeAssistantError:
                self._shutdown_failed(action, outputs)
                raise

        # HA can cancel an action in the middle of a GATT write. Keep just the
        # OFF task alive through confirmation, without retaining the caller.
        operation = self.hass.async_create_task(run(), f"Volcano {action}", eager_start=True)
        self.async_track_stop(operation)
        await async_wait_for_stop(operation)
        return sent

    def _reported_outputs(self) -> set[str]:
        """Return the command UUID matching each known output state."""
        return {
            on if state else off
            for on, off, state in (
                (UUID_HEAT_ON, UUID_HEAT_OFF, self.state.heat_state),
                (UUID_PUMP_ON, UUID_PUMP_OFF, self.state.pump_state),
            )
            if state is not None
        }

    def start_revision(self, uuid: str) -> StartRevision:
        """Bind an ON request to this connection, output and last reported stop."""
        off = ON_TO_OFF[uuid]
        return self._generation, self._output_revisions[off], self._last_stop[off]

    def start_pending(self, uuid: str) -> bool:
        """Is this output awaiting confirmation of a start on the current link?"""
        return (ON_TO_OFF[uuid], self.start_revision(uuid)) in self._pending_starts.values()

    @property
    def pump_revision(self) -> StartRevision:
        return self.start_revision(UUID_PUMP_ON)

    async def async_run_pump(self, seconds: int, *, revision: StartRevision | None = None) -> None:
        """Keep the timer in HA. A cancelled caller stops only its own pump run."""
        if not self.connected or self.disconnecting:
            raise HomeAssistantError("Volcano is not connected")
        if self._timed_pump is not None or self.state.pump_state is not False:
            raise HomeAssistantError("The air pump must be off before starting a timed run")

        request = self.capture_stop_request()
        reports, _ = request
        # Unload wakes this wait and keeps BLE open for the final OFF. Track
        # only this action, never the rest of the calling automation.
        done = asyncio.get_running_loop().create_future()
        run = self._timed_pump = _TimedPump(seconds, done)
        self._off_completions.add(done)
        try:
            await self._turn_on_output(
                UUID_PUMP_ON, b"\x01", revision=revision or self.pump_revision, timed=run
            )
            try:
                async with asyncio.timeout_at(run.deadline) as timer:
                    while (
                        self._timed_pump is run
                        and self.connected
                        and not reports.closing_for_recovery
                    ):
                        await self._changed.wait()
            except TimeoutError:
                pass
            finally:
                if not run.stopped:
                    sent = await self._stop_outputs((UUID_PUMP_OFF,), b"\x00", request, timed=run)
                    # A manual stop can own the lock when the timer expires.
                    run.completed = (
                        timer.expired()
                        and sent
                        and run.stopped
                        and not reports.closing_for_recovery
                    )
            if reports.closing_for_recovery:
                raise HomeAssistantError("Air pump timer interrupted by Bluetooth read failures")
        finally:
            if self._timed_pump is run:
                self._timed_pump = None
            self._off_completions.discard(done)
            done.set_result(None)

    async def _turn_on_output(
        self,
        uuid: str,
        payload: bytes,
        *,
        revision: StartRevision | None = None,
        timed: _TimedPump | None = None,
    ) -> None:
        """Require status confirmation even if the transport accepted the write."""
        off = ON_TO_OFF[uuid]
        label = OFF_OUTPUTS[off]
        # Button presses reach us directly. Services capture this before checking
        # permissions, so both paths can reject a start queued before a panel OFF.
        if revision is None:
            revision = self.start_revision(uuid)
        attempt: StartRevision | None = None
        readable = False

        def check_command() -> None:
            if not self.connected or attempt is None or attempt[0] != self._generation:
                raise HomeAssistantError(f"Volcano disconnected before confirming {label}")
            if attempt[1] != self._output_revisions[off] or self._panel_restarted(off, attempt):
                raise HomeAssistantError(f"Volcano {label} was stopped before confirmation")

        async def refresh() -> None:
            nonlocal readable
            check_command()
            # A notification can arrive while the corresponding read is stalled.
            # Leave room for OFF between retries on a slow adapter.
            try:
                async with self._interruptible_io(limit=1):
                    readable = await self._read_status()
            except TimeoutError:
                readable = False

        async def send() -> None:
            nonlocal attempt
            if revision != self.start_revision(uuid) or (
                uuid == UUID_PUMP_ON and self._timed_pump is not timed
            ):
                raise HomeAssistantError(
                    f"Volcano {label} start superseded or Bluetooth reconnected"
                )
            if not self.supports_write(off):
                self._use_services_cache = False
                raise HomeAssistantError(
                    f"Cannot start {label}: the off command is unavailable or not writable"
                )
            can_read = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
            if timed is not None:
                # A physical start might not have reached HA yet. Do not
                # put someone else's pump run on our timer.
                if can_read:
                    async with self._interruptible_io():
                        if not await self._read_status():
                            raise HomeAssistantError("Could not check air pump status")
                if not self.connected or self.disconnecting or self._off_waiters:
                    raise HomeAssistantError("Timed air pump start was interrupted")
                if revision != self.pump_revision:
                    raise HomeAssistantError("Air pump was stopped before the timer started")
                if self.state.pump_state is not False:
                    raise HomeAssistantError("The air pump must be off before a timed run")
            if can_read:
                # A prior ON notification can predate a change at the panel.
                self._notified_outputs.discard(uuid)
            before = self._output_revisions[off]
            # Only a start that reached the write can need an OFF during unload.
            # Track the operation through rollback, never its enclosing HA script.
            generation = self._generation
            pending = generation, before + 1, self._last_stop[off]
            self._pending_starts[done] = (off, pending)
            try:
                await self._write(uuid, payload, timed=timed)
            except CONNECTION_ERRORS as err:
                if not self._link_active:
                    raise
                # The Volcano can apply ON even if the response never arrives.
                raise HomeAssistantError(f"Could not confirm the {label} command") from err
            finally:
                if self._output_revisions[off] != before:
                    attempt = pending
            if timed is not None and timed.stopped:
                return
            # A status timeout must leave the connection available for OFF.
            confirm_by = asyncio.get_running_loop().time() + IO_TIMEOUT
            if timed is not None and timed.deadline is not None:
                confirm_by = min(confirm_by, timed.deadline)
            deadline.reschedule(confirm_by)
            await refresh()

        done = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(None) as deadline:
                await self._command(send, start_heat=uuid == UUID_HEAT_ON)
                while True:
                    if timed is not None and timed.stopped:
                        return
                    check_command()
                    if uuid in (self._reported_outputs() if readable else self._notified_outputs):
                        return
                    # A refused read can succeed on the next attempt. Release
                    # the lock between attempts so Stop all can interrupt.
                    if "read" in self._properties(UUID_PUMP_NOTIFICATIONS):
                        await asyncio.sleep(0.1)
                        await self._command(refresh)
                    else:
                        await self._changed.wait()
        except (TimeoutError, HomeAssistantError, asyncio.CancelledError) as err:
            if timed is not None and timed.stopped:
                if isinstance(err, asyncio.CancelledError):
                    raise
                return
            if isinstance(err, TimeoutError) and deadline.expired() and self.connected:
                check_command()
                if uuid in self._notified_outputs:
                    return
            if attempt is not None:
                cleanup = self.hass.async_create_task(
                    self._undo_unconfirmed_start(off, attempt, timed),
                    f"Volcano stop unconfirmed {label}",
                )
                await _finish_cleanup(cleanup)
            if not isinstance(err, TimeoutError):
                raise
            raise HomeAssistantError(
                f"Volcano did not confirm that {label} is on. Check the device."
            ) from err
        finally:
            self._pending_starts.pop(done, None)
            done.set_result(None)
            self.standby.activity()

    def _panel_restarted(self, off: str, attempt: StartRevision) -> bool:
        # Only a confirmed ON after an observed stop belongs to a replacement
        # run. A lone OFF or an ambiguous report still needs fail-safe cleanup.
        return (
            self._last_stop[off] != attempt[2] and OPPOSITE_COMMAND[off] in self._reported_outputs()
        )

    async def _undo_unconfirmed_start(
        self, off: str, attempt: StartRevision, timed: _TimedPump | None
    ) -> None:
        """Undo only this command, never a later command or a new connection."""

        def still_current() -> bool:
            return (
                not (timed and timed.stopped)
                and attempt[0] == self._generation
                and attempt[1] == self._output_revisions[off]
                and not self._panel_restarted(off, attempt)
            )

        # A rollback belongs to the expired start. It cannot supersede a new
        # start queued by the user while the previous confirmation was pending.
        if not still_current():
            return
        try:
            try:
                async with self._off_lock(rollback=True):
                    if not still_current():
                        return
                    if not self._link_active:
                        raise HomeAssistantError("Bluetooth disconnected before shutdown")
                    # A notification from before the start cannot prove it was undone.
                    self._notified_outputs.discard(off)
                    self._clear_unconfirmed_outputs((off,))
                    self._refresh_status = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
                    acknowledged = await self._write(off, b"\x00")
                    # Leave time for the calling script to stop the other output.
                    if not await self._confirm_off((off,), acknowledged, limit=1):
                        raise HomeAssistantError("No shutdown status received")
            except _OffReadInterrupted as interrupted:
                # The next stop needs the lock to obtain a fresh status for both.
                await self._wait_for_off_report(off, interrupted.deadline)
        except (HomeAssistantError, *CONNECTION_ERRORS) as err:
            self._shutdown_failed("rollback", (off,))
            _LOGGER.warning(
                "Could not confirm Volcano %s stopped. Check the device. %s", OFF_OUTPUTS[off], err
            )

    async def _turn_off_outputs(
        self, outputs: tuple[str, ...] = (UUID_HEAT_OFF, UUID_PUMP_OFF), payload: bytes = b"\x00"
    ) -> bool:
        """Send the requested OFF commands and wait for their status on this connection."""
        errors = []
        acknowledgements = []
        readable = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
        sequence = self._reports.sequence
        try:
            for uuid in outputs:
                # A report during heat OFF predates the pump command. Only
                # change-only firmware may need to reuse such a report.
                if readable:
                    self._notified_outputs.discard(uuid)
                sequence = self._reports.sequence
                try:
                    acknowledgements.append(await self._write(uuid, payload))
                except (HomeAssistantError, *CONNECTION_ERRORS) as err:
                    errors.append(f"{OFF_OUTPUTS[uuid]}: {err}")
            if errors:
                raise HomeAssistantError(f"Could not turn off {'; '.join(errors)}")
            return await self._confirm_off(outputs, all(acknowledgements))
        except (HomeAssistantError, asyncio.CancelledError, *CONNECTION_ERRORS):
            if self.connected:
                # A write may have taken effect before its response was lost.
                self._refresh_status = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
                if sequence == self._reports.sequence:
                    self._clear_unconfirmed_outputs(outputs)
            raise

    def _clear_unconfirmed_outputs(self, outputs: tuple[str, ...]) -> None:
        changes = {}
        for off in outputs:
            if off not in self._notified_outputs:
                changes["heat_state" if off == UUID_HEAT_OFF else "pump_state"] = None
        if changes:
            self._publish(**changes, raw_status=None)

    async def _confirm_off(
        self, outputs: tuple[str, ...], acknowledged: bool, *, limit: float | None = None
    ) -> bool:
        wanted = set(outputs)
        timeout = IO_TIMEOUT if limit is None else min(limit, IO_TIMEOUT)
        deadline = asyncio.get_running_loop().time() + timeout
        # After both OFF writes a second stop has nothing left to preempt.
        window = (
            self._interruptible_io(limit=timeout) if len(outputs) == 1 else asyncio.timeout(timeout)
        )
        try:
            async with window:
                while True:
                    changed = self._changed
                    readable = await self._read_status()
                    if not self._link_active:
                        raise HomeAssistantError("Volcano disconnected before confirming shutdown")
                    if readable and wanted <= self._reported_outputs():
                        return True
                    if not readable:
                        properties = self._properties(UUID_PUMP_NOTIFICATIONS)
                        if not properties & {"notify", "indicate", "read"}:
                            raise HomeAssistantError("Heat and air status is unavailable")
                        # Notify-only firmware may send nothing when already off.
                        # Only trust an off notification from this connection, with no
                        # intervening ON command or contradictory status.
                        if wanted <= self._notified_outputs:
                            return True
                        # Notifications run without the I/O lock. Keep queued commands
                        # blocked until a fresh status confirms both outputs are off.
                        if "read" not in properties:
                            await changed.wait()
                            continue
                    await asyncio.sleep(0.1)
        except TimeoutError as err:
            # A notification can confirm shutdown while a concurrent read stalls.
            if self._link_active and wanted <= self._notified_outputs:
                return True
            if (
                self._link_active
                and len(outputs) == 1
                and (self._off_waiters or self._rollback_waiters)
            ):
                raise _OffReadInterrupted(deadline) from err
            if self._link_active and not self._status_received and acknowledged:
                properties = self._properties(UUID_PUMP_NOTIFICATIONS)
                if properties & {"notify", "indicate"} and "read" not in properties:
                    # An idle notify-only device may never send its first status.
                    # Only Disconnect accepts this after both writes were acknowledged.
                    # Individual OFF and Stop all still require a status report.
                    return False
            detail = (
                "heat and air are off" if len(outputs) == 2 else f"{OFF_OUTPUTS[outputs[0]]} is off"
            )
            raise HomeAssistantError(f"Volcano did not confirm that {detail}") from err

    def _resolve_off(self, off: str, confirmed: bool) -> None:
        """Complete only interrupted requests for this output on this connection."""
        for waiter, output in self._pending_off.items():
            if output == off and not waiter.done():
                waiter.set_result(confirmed)

    async def _wait_for_off_report(self, off: str, deadline: float) -> None:
        """Let the next command supply a fresh status without holding the I/O lock."""
        waiter = asyncio.get_running_loop().create_future()
        self._pending_off[waiter] = off
        try:
            async with asyncio.timeout_at(deadline):
                if await waiter:
                    return
        except TimeoutError:
            pass
        finally:
            del self._pending_off[waiter]
        raise HomeAssistantError(f"Volcano did not confirm that {OFF_OUTPUTS[off]} is off")

    async def async_shutdown(self) -> None:
        """Permanently close this entry's manager before waiting for its worker."""
        self._closed = True
        self.standby.reset()
        # A notify-only start may otherwise wait the full timeout for a report
        # that never arrives. Wake it while the original link can still send OFF.
        self._publish()
        # Wait outside both locks. Disconnect needs the lifecycle lock and
        # individual OFF commands must be able to interrupt each other's reads.
        pending = self._off_completions | self._pending_starts.keys()
        if (operation := self._disconnect_task) is not None:
            pending.add(operation)
        # A pending connection holds the I/O lock needed by queued OFF commands.
        # Release it on unload, but keep an established link open for those writes.
        if pending and not self._link_active and self._run_task is not None:
            self._run_task.cancel()
        cancelled = False
        while pending:
            try:
                _, pending = await asyncio.wait(pending)
            except asyncio.CancelledError:
                # Cancelling a reload must not cut BLE before the OFF writes finish.
                cancelled = True
        await self.stop()
        if cancelled:
            raise asyncio.CancelledError

    async def stop(self) -> None:
        """Cancel in-flight connects, polling and backoff, then release BLE."""
        async with self._lifecycle_lock:
            await self._stop_locked()

    async def _stop_locked(self) -> None:
        """Release the worker while the caller holds the lifecycle lock."""
        self._requested = False
        self._publish()
        try:
            if self._run_task is not None:
                self._run_task.cancel()
                # The worker's cancellation is expected. If the caller is also
                # cancelled, propagate it after the worker has finished closing.
                await asyncio.gather(self._run_task, return_exceptions=True)
        finally:
            self._run_task = None
            self._invalidate()

    def _connection_failed(self, reason: str) -> None:
        if not self.reconnecting:
            return
        self.activity.last_connection_failure = dt_util.utcnow()
        self.activity.failure_reason = reason
        self.activity.retry_count += 1
        # Do not run an automation on every retry while a Volcano is unplugged.
        if self.activity.retry_count == 1:
            fire_device_event(self, self._config_entry_id, "connection_failed", reason=reason)
        self.notify_listeners()

    async def _run(self) -> None:
        delay = RECONNECT_INTERVAL
        try:
            while self._requested and not self._closed:
                self._disconnected.clear()
                self._retry_now.clear()
                self.activity.next_retry_at = None
                established = False
                try:
                    await self._connect()
                    established = True
                    delay = RECONNECT_INTERVAL
                    await self._poll_connected()
                except BleakCharacteristicNotFoundError as err:
                    if not established:
                        self._connection_failed("Bluetooth services incomplete")
                    _LOGGER.debug(
                        "Volcano %s has incomplete Bluetooth services: %s", self.bt_address, err
                    )
                    async with self._io_lock:
                        await self._clear_service_cache()
                except CONNECTION_ERRORS as err:
                    if not established:
                        if isinstance(err, TimeoutError):
                            reason = "Connection timed out"
                        elif self._client is not None:
                            reason = "Initial device readings failed"
                        else:
                            reason = "Device unavailable"
                        self._connection_failed(reason)
                    _LOGGER.debug("Volcano %s unavailable: %s", self.bt_address, err)
                finally:
                    await _finish_cleanup(asyncio.create_task(self._disconnect()))
                if self._requested:
                    _LOGGER.debug("Retrying Volcano connection in %s seconds", delay)
                    # The wait starts after BLE cleanup. A manual Connect during
                    # cleanup skips this delay, so don't advertise a deadline.
                    if not self._retry_now.is_set():
                        self.activity.next_retry_at = dt_util.utcnow() + timedelta(seconds=delay)
                        self.notify_listeners()
                    await self._wait_retry(delay)
                    delay = min(delay * 2, MAX_RECONNECT_INTERVAL)
        except Exception:
            _LOGGER.exception("Unexpected Volcano Bluetooth error; connection stopped")
        finally:
            self._requested = False
            self._invalidate()

    def _prioritise_off(self) -> None:
        """Shorten a poll, confirmation read or automatic display change for OFF."""
        end = asyncio.get_running_loop().time() + OFF_READ_GRACE
        for deadline in (self._poll_deadline, self._interruptible_deadline):
            if deadline is not None and not deadline.expired():
                when = deadline.when()
                if when is None or end < when:
                    deadline.reschedule(end)

    @asynccontextmanager
    async def _off_lock(self, *, rollback: bool = False) -> AsyncIterator[None]:
        """Keep output writes serial and allow an interrupted display task to unwind."""
        self._prioritise_off()
        if rollback:
            self._rollback_waiters += 1
        else:
            self._off_waiters += 1
        try:
            await self._io_lock.acquire()
        finally:
            if rollback:
                self._rollback_waiters -= 1
            else:
                self._off_waiters -= 1
        try:
            yield
        finally:
            self._io_lock.release()

    @asynccontextmanager
    async def _interruptible_io(self, *, limit: float | None = None) -> AsyncIterator[None]:
        """Only bound nonessential work more tightly when an OFF is waiting."""
        timeout = min(limit, IO_TIMEOUT) if limit is not None else IO_TIMEOUT
        if self._off_waiters or self._rollback_waiters:
            timeout = min(OFF_READ_GRACE, timeout)
        async with asyncio.timeout(timeout) as deadline:
            self._interruptible_deadline = deadline
            try:
                yield
            finally:
                self._interruptible_deadline = None

    async def _poll_read(self, read: Callable, *args: Any) -> Any:
        """Let queued commands run between reads, including between settings."""
        async with self._io_lock:
            if self._closed:
                # Reserve the remaining connection time for shutdown commands.
                return None
            if not self._link_active:
                raise BleakError("Disconnected during polling")
            return await read(*args)

    async def _poll_connected(self) -> None:
        loop = asyncio.get_running_loop()
        next_settings_read = loop.time() + SETTINGS_POLL_INTERVAL
        next_brightness_read = loop.time() + BRIGHTNESS_POLL_INTERVAL
        polls = 0
        while self._link_active:
            try:
                async with asyncio.timeout(None) as deadline:
                    self._poll_deadline = deadline
                    if interrupted := await self._poll_read(self._poll_sensors):
                        # The timer owns OFF. Release the I/O lock and let its
                        # bounded shutdown finish before the worker drops BLE.
                        self._poll_deadline = None
                        await asyncio.shield(interrupted.finished)
                        return
                    if polls % 5 == 0:
                        await self._poll_read(self._read_setpoint)
                        await self._poll_read(self._read_temperature_unit)
                    if loop.time() >= next_settings_read:
                        # Publish each field before unlocking so a newer write always wins.
                        for field in SETTINGS_READS:
                            await self._poll_read(self._read_fields, (field,))
                        next_settings_read = loop.time() + SETTINGS_POLL_INTERVAL
                        next_brightness_read = loop.time() + BRIGHTNESS_POLL_INTERVAL
                    elif self.standby.enabled and loop.time() >= next_brightness_read:
                        await self._poll_read(self._read_fields, (BRIGHTNESS_READING,))
                        next_brightness_read = loop.time() + BRIGHTNESS_POLL_INTERVAL
            except TimeoutError:
                if not deadline.expired():
                    raise
                # An OFF command interrupted this cycle. Keep the connection open.
            finally:
                self._poll_deadline = None
            polls += 1
            with suppress(TimeoutError):
                await asyncio.wait_for(self._disconnected.wait(), TEMP_POLL_INTERVAL)

    async def _wait_retry(self, delay: float) -> None:
        with suppress(TimeoutError):
            await asyncio.wait_for(self._retry_now.wait(), delay)

    async def _connect(self) -> None:
        """Resolve through HA so local adapters and Bluetooth proxies work."""
        # An OFF queued during establish_connection belongs to this attempt.
        self._reports = _OutputReports()
        self._publish(bt_status=BT_STATUS_CONNECTING)
        # Preserve the address spelling in existing unique IDs.
        device = async_ble_device_from_address(self.hass, self.bt_address.upper(), connectable=True)
        if device is None:
            raise BleakError("No connectable advertisement is available")
        async with self._io_lock:
            # The connector times each attempt. An outer timeout would cut retries short.
            self._client = await establish_connection(
                BleakClientWithServiceCache,
                device,
                self.bt_address,
                disconnected_callback=self._on_disconnect,
                use_services_cache=self._use_services_cache,
            )
            # Missing services force fresh discovery on the next attempt.
            for uuid in (UUID_TEMP, UUID_PUMP_NOTIFICATIONS):
                if self._client.services.get_characteristic(uuid) is None:
                    raise BleakCharacteristicNotFoundError(uuid)
            self._generation += 1
            await self._read_temperature()
            await self._read_setpoint()
            await self._read_fields((*METADATA_READS, *SETTINGS_READS))
            client = self._client
            self._poll_status = not await self._subscribe_status(client)
            await self._read_status()
            if self._properties(REGISTER2_UUID) & {"notify", "indicate"}:
                try:
                    async with asyncio.timeout(IO_TIMEOUT):
                        await client.start_notify(
                            REGISTER2_UUID,
                            lambda sender, data: self._unit_notification(client, data),
                        )
                        self._unit_subscribed = True
                except (BleakError, TimeoutError, OSError, EOFError) as err:
                    _LOGGER.debug("Temperature unit notifications unavailable; polling: %s", err)
            await self._read_temperature_unit()
            if not client.is_connected or self._disconnected.is_set():
                raise BleakError("Disconnected during initialization")
            # Rediscover a partial service table on the next connection.
            self._use_services_cache = all(self.supports_write(off) for off in OFF_OUTPUTS)
            self.activity.connected(client)
            self._publish(bt_status=BT_STATUS_CONNECTED)

    async def _subscribe_status(self, client: BleakClient) -> bool:
        """Fall back to polling only when the status register is readable."""
        properties = self._properties(UUID_PUMP_NOTIFICATIONS)
        if properties & {"notify", "indicate"}:
            try:
                async with asyncio.timeout(IO_TIMEOUT):
                    await client.start_notify(
                        UUID_PUMP_NOTIFICATIONS,
                        lambda sender, data: self._notification(client, data),
                    )
                return True
            except BleakCharacteristicNotFoundError:
                raise
            except (BleakError, TimeoutError, OSError, EOFError) as err:
                if (
                    "read" not in properties
                    or not client.is_connected
                    or self._disconnected.is_set()
                ):
                    raise
                _LOGGER.debug("Heat and air notifications unavailable; polling: %s", err)
        if "read" not in properties:
            raise BleakError("Heat and air status is unavailable")
        return False

    async def _read_status(self) -> bool:
        """Prefer a notification that arrived during the read over a stale response."""
        sequence = self._reports.sequence
        try:
            data = await self._read_optional(UUID_PUMP_NOTIFICATIONS)
        except _OptionalReadError as err:
            if not self._link_active and self._poll_status:
                raise BleakError("Heat and air status is unavailable") from err
            if sequence == self._reports.sequence:
                self._refresh_status = True
                if not self._notified_outputs:
                    self._publish(heat_state=None, pump_state=None, raw_status=None)
            return False
        if data is None:
            return False
        if sequence == self._reports.sequence and not self._disconnected.is_set():
            self._update_status(data)
        return True

    async def _clear_service_cache(self) -> None:
        """Discard incomplete services before the worker disconnects and retries."""
        self._use_services_cache = False
        self._disconnected.set()
        self._invalidate()
        if self._client is None:
            return
        try:
            async with asyncio.timeout(IO_TIMEOUT):
                await self._client.clear_cache()
        except (BleakError, TimeoutError, OSError, EOFError) as err:
            _LOGGER.debug("Volcano Bluetooth service cache could not be cleared: %s", err)

    @callback
    def _on_disconnect(self, client: BleakClient) -> None:
        """Bleak requires a synchronous disconnect callback."""
        if client is self._client:
            self._disconnected.set()
            self._invalidate()

    @callback
    def _notification(self, client: BleakClient, data: bytearray) -> None:
        if client is self._client and not self._disconnected.is_set():
            self._failed_polls = 0
            self._update_status(data)
            self._notified_outputs = self._reported_outputs()

    @callback
    def _unit_notification(self, client: BleakClient, data: bytearray) -> None:
        if client is self._client and not self._disconnected.is_set():
            self._failed_polls = 0
            self._update_temperature_unit(data)
            self._last_unit_notification = self._unit_sequence

    @callback
    def _update_temperature_unit(self, data: bytes | bytearray | None) -> None:
        self._unit_sequence += 1
        self._unit_write_uncertain = False
        self._unit_write_acknowledged = False
        try:
            unit = decode_temperature_unit(data) if data is not None else None
        except ProtocolError:
            unit = None
        publish = self._publish if unit == self._confirming_unit else self._publish_settings
        publish(temperature_unit=unit, temperature_unit_fallback=None)

    async def _read_temperature_unit(self, *, confirming: bool = False) -> None:
        """Use Celsius as a fallback only when the device has no readable unit."""
        sequence = self._unit_sequence
        # Both polling and confirmation share the connection with shutdown commands.
        # Bound each read and leave time to retry within the confirmation deadline.
        timeout = min(1.0, IO_TIMEOUT / 2) if self.connected else None
        try:
            async with asyncio.timeout(timeout):
                data = await self._read_optional(REGISTER2_UUID)
        except (_OptionalReadError, TimeoutError, asyncio.CancelledError) as err:
            cancelled = isinstance(err, asyncio.CancelledError)
            if sequence == self._unit_sequence and (
                confirming or (not cancelled and not self._last_unit_notification)
            ):
                self._publish(temperature_unit=None, temperature_unit_fallback=None)
            if cancelled:
                raise
            return
        if sequence == self._unit_sequence and not self._disconnected.is_set():
            if data is not None:
                self._update_temperature_unit(data)
            elif not (
                self._last_unit_notification
                or self._unit_write_acknowledged
                or self._unit_write_uncertain
            ):
                # The wire format is always Celsius. Use it until notify-only
                # firmware reports a unit, without claiming its display uses C.
                self._publish(temperature_unit=None, temperature_unit_fallback="C")

    @callback
    def _update_status(self, data: bytes | bytearray) -> None:
        self._reports.sequence += 1
        self._status_received = True
        try:
            status = decode_status(data)
        except ProtocolError:
            self._refresh_status = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
            self._publish(heat_state=None, pump_state=None, raw_status=data.hex())
        else:
            self._refresh_status = False
            # During a start the first read (or a notification for the other
            # output) can still contain the OFF bit from before the write.
            heat = self._output_state(UUID_HEAT_OFF, status.heat, self.last_readings.heat_state)
            pump = self._output_state(UUID_PUMP_OFF, status.pump, self.last_readings.pump_state)
            self._publish(heat_state=heat, pump_state=pump, raw_status=status.raw)
            if heat is False:
                # Even unchanged OFF proves a preceding temperature sample
                # cannot count toward a later panel start.
                self._heater_cycle_revision += 1
                self._resolve_off(UUID_HEAT_OFF, True)
            if pump is False:
                self._resolve_off(UUID_PUMP_OFF, True)
        self._notified_outputs.intersection_update(self._reported_outputs())

    def _output_state(self, off: str, reported: bool, was_on: bool | None) -> bool | None:
        if reported:
            return True
        if was_on:
            # A panel stop cancels queued starts, even during an earlier start's
            # confirmation. Keep its write revision intact for fail-safe rollback.
            self._last_stop[off] += 1
        elif self.start_pending(OPPOSITE_COMMAND[off]):
            return None
        return False

    async def _disconnect(self) -> None:
        async with self._io_lock:
            client, self._client = self._client, None
            self._invalidate()
            if client is not None:
                try:
                    async with asyncio.timeout(IO_TIMEOUT):
                        await client.disconnect()
                except (BleakError, TimeoutError, OSError, EOFError) as err:
                    _LOGGER.debug("Volcano disconnect: %s", err)

    async def _read(self, uuid: str) -> bytearray:
        if self._client is None or not self._client.is_connected:
            raise BleakError("Volcano is disconnected")
        # Don't replace the deadline of an interruptible write during its readback.
        outer = (
            asyncio.current_task() is self._run_task
            or uuid == UUID_PUMP_NOTIFICATIONS
            or self._interruptible_deadline is not None
        )
        async with asyncio.timeout(IO_TIMEOUT) if outer else self._interruptible_io():
            data = await self._client.read_gatt_char(uuid)
        self._failed_polls = 0
        return data

    async def _read_optional(self, uuid: str, *, confirming: bool = False) -> bytearray | None:
        characteristic = self._client.services.get_characteristic(uuid)
        if characteristic is None or "read" not in characteristic.properties:
            # A disappearing register is not evidence of write-only firmware.
            if uuid in self._readable_settings or (
                characteristic is None and (confirming or uuid == UUID_HEATER_SETPOINT)
            ):
                self._use_services_cache = False
                raise _OptionalReadError(f"Volcano setting {uuid} is unavailable")
            return None
        if uuid in SETTING_UUIDS:
            self._readable_settings.add(uuid)
        try:
            return await self._read(uuid)
        except (BleakError, OSError, EOFError) as err:
            if not self._client.is_connected or self._disconnected.is_set():
                raise
            if isinstance(err, (BleakCharacteristicNotFoundError, EOFError)):
                if not self.connected:
                    raise
                if isinstance(err, BleakCharacteristicNotFoundError):
                    self._use_services_cache = False
            # A failed read is distinct from a write-only characteristic. Callers must
            # never substitute an acknowledgement for a failed readback.
            _LOGGER.debug("Could not read optional Volcano characteristic %s: %s", uuid, err)
            raise _OptionalReadError(f"Could not read Volcano characteristic {uuid}") from err

    async def _read_fields(self, fields: tuple[tuple[str, str, Callable], ...]) -> None:
        """Refresh optional values under the I/O lock and publish one snapshot."""
        updates = {}
        for uuid, field, decoder in fields:
            try:
                data = await self._read_optional(uuid)
                # A write-only setting keeps its acknowledged value until disconnect.
                if data is None and uuid in (UUID_LED_BRIGHTNESS, UUID_AUTO_SHUT_OFF_SETTING):
                    continue
                updates[field] = decoder(data) if data is not None else None
            except _OptionalReadError:
                updates[field] = None
            except ProtocolError:
                updates[field] = None
                _LOGGER.debug("Invalid optional characteristic %s", uuid)
        previous_brightness = self.last_readings.led_brightness
        self._publish_settings(**updates)
        if self.connected and (brightness := updates.get("led_brightness")) is not None:
            self.standby.reconcile_brightness(brightness, previous_brightness)
        if firmware := updates.get("firmware_version"):
            registry = dr.async_get(self.hass)
            identifier = (DOMAIN, self.bt_address)
            if lookup := getattr(registry, "async_get_device_by_identifier", None):
                device = lookup(identifier, self._config_entry_id)
            else:
                # Older HA has no scoped identifier lookup; restrict the search to this entry.
                device = next(
                    (
                        device
                        for device in dr.async_entries_for_config_entry(
                            registry, self._config_entry_id
                        )
                        if identifier in device.identifiers
                    ),
                    None,
                )
            if device is not None and device.sw_version != firmware:
                registry.async_update_device(device.id, sw_version=firmware)

    async def _probe_link(self) -> None:
        """Look for a fresh reply when temperature polling goes silent."""
        await self._read_status()
        if self._failed_polls:
            await self._read_setpoint()
        # An advertised target read can fail while other registers still work.
        # Give each auxiliary read a short turn so a stalled one can't mask a reply.
        for uuid in (UUID_LED_BRIGHTNESS, REGISTER2_UUID):
            if not self._failed_polls or self._off_waiters or self._rollback_waiters:
                return
            with suppress(_OptionalReadError, TimeoutError):
                async with asyncio.timeout(min(1.0, IO_TIMEOUT / 2)):
                    await self._read_optional(uuid)

    async def _poll_sensors(self) -> _TimedPump | None:
        """Keep OFF available while the peripheral still responds."""
        try:
            await self._read_temperature()
        except CONNECTION_ERRORS as err:
            if not self._link_active:
                raise
            # Wake active waits immediately so their workflows can run Stop all.
            self._temperature_sequence += 1
            self._last_failed_sample = self._temperature_sequence
            self._temperature_read_at = None
            self._publish(current_temperature=None, temperature_below_range=False)
            self._failed_polls += 1
            if self._failed_polls == 1:
                _LOGGER.debug("Volcano temperature poll failed: %s", err)
            if self._failed_polls >= MAX_FAILED_POLLS and not self._pending_starts:
                # A cached ON notification can outlive the adapter connection.
                # Only a fresh read, acknowledgement or notification resets the count.
                await self._probe_link()
                # A queued OFF can still work even if none of the reads did.
                if self._failed_polls and not (self._off_waiters or self._rollback_waiters):
                    run = self._timed_pump
                    if run is not None and run.deadline is not None:
                        # An air_off automation can request another start as
                        # soon as the stop is reported. Reserve this link for OFF.
                        self._reports.closing_for_recovery = True
                        self._wake_waiters()
                        return run
                    self._disconnected.set()
                    raise
                return
        if self._poll_status or self._refresh_status:
            await self._read_status()

    async def _read_temperature(self) -> None:
        # Waits ignore None, so a cold Volcano can't complete a temperature workflow.
        data = await self._read(UUID_TEMP)
        value = decode_reported_temperature(data)
        if self._disconnected.is_set():
            return
        self._temperature_sequence += 1
        if value is not None and value > MAX_READING_CELSIUS:
            # Fail the wait even if a valid sample arrives before the waiter runs.
            self._last_failed_sample = self._temperature_sequence
            self._temperature_read_at = None
            self._publish(current_temperature=None, temperature_below_range=False)
            return
        self._temperature_read_at = asyncio.get_running_loop().time()
        # Only the cold sentinel proves we were below the target. Other
        # unreported values must leave the display unknown without arming it.
        self._publish(current_temperature=value, temperature_below_range=data[:2] == b"\xff\xff")

    async def _read_setpoint(self) -> None:
        """Refresh the target without replacing an acknowledged write-only setting."""
        try:
            data = await self._read_optional(UUID_HEATER_SETPOINT)
            if data is not None and not self._disconnected.is_set():
                self._publish_settings(target_temperature=decode_temperature(data))
        except (_OptionalReadError, ProtocolError):
            self._publish(target_temperature=None)

    async def _write(self, uuid: str, payload: bytes, *, timed: _TimedPump | None = None) -> bool:
        """Write a command and return whether the device acknowledged it."""
        characteristic = self._client.services.get_characteristic(uuid)
        if characteristic is None:
            raise HomeAssistantError(f"Volcano characteristic {uuid} is unavailable")
        if not WRITE_MODES.intersection(characteristic.properties):
            raise HomeAssistantError(f"Volcano characteristic {uuid} is not writable")
        if uuid in SETTING_UUIDS and "read" in characteristic.properties:
            self._readable_settings.add(uuid)
        if (output := ON_TO_OFF.get(uuid, uuid)) in OFF_OUTPUTS:
            self._output_revisions[output] += 1
        # Every write supersedes earlier rollback attempts, but repeating ON
        # while heat is confirmed must keep the current temperature crossing.
        if uuid == UUID_HEAT_OFF or (uuid == UUID_HEAT_ON and self.state.heat_state is not True):
            self._heater_cycle_revision += 1
        if uuid in ON_TO_OFF:
            self._resolve_off(ON_TO_OFF[uuid], False)
        opposite = OPPOSITE_COMMAND.get(uuid)
        if opposite is not None:
            self._notified_outputs.discard(opposite)
        acknowledged = "write" in characteristic.properties
        # Wake immediately for a start. A target change restarts the countdown
        # once, when observe() sees the confirmed value from the device.
        if uuid in ON_TO_OFF:
            field = "heat_state" if uuid == UUID_HEAT_ON else "pump_state"
            if getattr(self.state, field) is False:
                self._publish(**{field: None}, raw_status=None)
            self.standby.activity()
        # Start timing after publishing the state, at the actual BLE write.
        # Neither a slow acknowledgement nor its status read extends the run.
        timeout = IO_TIMEOUT
        if timed is not None:
            timed.deadline = asyncio.get_running_loop().time() + timed.seconds
            timeout = min(timeout, timed.seconds)
        try:
            async with asyncio.timeout(timeout):
                await self._client.write_gatt_char(characteristic, payload, response=acknowledged)
            if acknowledged:
                self._failed_polls = 0
        finally:
            if opposite is not None:
                # A notification received during a write can predate the command.
                self._notified_outputs.discard(opposite)
        return acknowledged

    def _pump_near_stop(self) -> _TimedPump | None:
        run = self._timed_pump
        if run is None or run.deadline is None:
            return None
        return run if run.deadline - asyncio.get_running_loop().time() <= IO_TIMEOUT else None

    @asynccontextmanager
    async def _reserve_edit(
        self, field: str, *, unit_lock: bool = False
    ) -> AsyncIterator[_SettingEdit]:
        # Number edits can queue behind a unit change or another number edit
        # until after the pump has stopped. Remember the timer at submission.
        reading = DEFERRED_READS.get(field)
        readable = bool(reading and self.connected and "read" in self._properties(reading[0]))
        edit = _SettingEdit(field, self._generation, self._pump_near_stop(), readable)
        self._latest_edits[field] = edit
        try:
            async with self._unit_lock if unit_lock else nullcontext():
                yield edit
        finally:
            if self._latest_edits.get(field) is edit:
                del self._latest_edits[field]

    async def _refresh_deferred_setting(self, edit: _SettingEdit) -> None:
        """Catch a panel edit made since the last poll, before sending a delayed write."""
        reading = DEFERRED_READS.get(edit.field)
        if reading is None:
            return
        uuid = reading[0]
        if "read" not in self._properties(uuid):
            if not edit.readable and uuid not in self._readable_settings:
                # Genuinely write-only or notify-only firmware keeps its usual
                # confirmation rules. A lost capability is a failed check.
                return
            self._use_services_cache = False
            self._publish(**{edit.field: None})
        elif uuid == REGISTER2_UUID:
            await self._read_temperature_unit(confirming=True)
        else:
            # _publish_settings compares against the last good reading. A
            # matching reply to an earlier HA write advances that baseline
            # without cancelling a newer queued edit.
            await self._read_fields((reading,))
        if getattr(self.state, edit.field) is None:
            raise HomeAssistantError("Could not check the Volcano setting. Try again.")

    @asynccontextmanager
    async def _pump_safe_lock(self, edit: _SettingEdit | None = None) -> AsyncIterator[None]:
        """Leave time for a full setting or heater write before the pump needs OFF."""
        generation = edit.generation if edit else self._generation
        run = edit.deferred_by if edit else self._pump_near_stop()

        def check_request() -> None:
            if generation != self._generation:
                raise HomeAssistantError("Volcano reconnected while waiting for Bluetooth")
            if edit and (
                self._latest_edits.get(edit.field) is not edit or (run and edit.panel_changed)
            ):
                raise HomeAssistantError("Volcano setting superseded by a newer edit")

        async with self._io_lock:
            run = run or self._pump_near_stop()
            check_request()
            if run is None or self._off_waiters:
                yield
                return
            if edit:
                edit.deferred_by = run

        # These writes cannot safely be interrupted. Wait outside the BLE
        # lock, and never replay a command after a stop, failure or reconnect.
        await asyncio.shield(run.finished)

        def check_run() -> None:
            check_request()
            if (
                not run.completed
                or not self.connected
                or self.disconnecting
                or self._off_waiters
                or self._timed_pump is not None
                or self.state.pump_state is not False
            ):
                raise HomeAssistantError("Pump run interrupted. Check the Volcano and try again.")

        async with self._io_lock:
            check_run()
            if edit:
                await self._refresh_deferred_setting(edit)
                check_run()
                edit.deferred_by = None
            yield

    async def _command(
        self,
        operation: Callable,
        *,
        off: StopRequest | None = None,
        setting: _SettingEdit | None = None,
        start_heat: bool = False,
    ) -> tuple[int, int]:
        """Run one command under the same lock as polling."""

        def can_run() -> bool:
            return self._link_active if off else self.connected

        try:
            lock = self._pump_safe_lock(setting) if setting or start_heat else self._io_lock
            async with self._off_lock() if off else lock:
                # Disconnect may have completed while this OFF waited for I/O.
                if off is not None and self._stopped_by_disconnect(off):
                    return self._generation, self._temperature_sequence
                if not can_run():
                    raise HomeAssistantError("Volcano is not connected")
                if not off and self._reports.closing_for_recovery:
                    raise HomeAssistantError("Volcano Bluetooth is reconnecting")
                if not off and self._off_waiters:
                    # Do not replay a queued ON or setting after the user stops.
                    raise HomeAssistantError("Volcano command superseded by an OFF request")
                await operation()
                if not can_run():
                    raise HomeAssistantError("Volcano disconnected during the command")
                self._publish()
                return self._generation, self._temperature_sequence
        except CONNECTION_ERRORS as err:
            # During unload, connected is false even if BLE still works.
            # Keep the link available for queued OFF commands after a failed write.
            if not self._link_active:
                self._disconnected.set()
                self._invalidate()
            elif isinstance(err, BleakCharacteristicNotFoundError):
                self._use_services_cache = False
            raise HomeAssistantError(f"Volcano command failed: {err}") from err

    async def write_gatt_command(
        self,
        uuid: str,
        payload: bytes = b"",
        *,
        stop_request: StopRequest | None = None,
        start_revision: StartRevision | None = None,
    ) -> None:
        if uuid in ON_TO_OFF:
            await self._turn_on_output(uuid, payload, revision=start_revision)
        elif uuid in OFF_OUTPUTS:
            await self._stop_outputs((uuid,), payload, stop_request)
        else:
            async with self._reserve_edit(uuid) as edit:
                await self._command(lambda: self._write(uuid, payload), setting=edit)

    async def _write_setting(
        self,
        uuid: str,
        payload: bytes,
        field: str,
        expected: float | int,
        decoder: Callable,
        label: str,
    ) -> None:
        """Only accept a write acknowledgement alone on write-only firmware."""
        try:
            acknowledged = await self._write(uuid, payload)
            data = await self._read_optional(uuid, confirming=True)
        except _OptionalReadError as err:
            self._publish(**{field: None})
            raise HomeAssistantError(f"Volcano could not confirm the {label} setting") from err
        except (asyncio.CancelledError, *CONNECTION_ERRORS):
            # The device may already have applied a write whose response was interrupted.
            self._publish(**{field: None})
            raise
        if not self.connected:
            raise HomeAssistantError("Volcano disconnected while confirming the setting")
        if data is None:
            self._publish(**{field: expected if acknowledged else None})
            if not acknowledged:
                raise HomeAssistantError(
                    f"Volcano cannot confirm {label}: no readback or write acknowledgement"
                )
            return
        try:
            actual = decoder(data)
        except ProtocolError as err:
            self._publish(**{field: None})
            raise HomeAssistantError(f"Volcano reported an invalid {label}") from err
        if actual != expected:
            self._publish_settings(**{field: actual})
            raise HomeAssistantError(f"Volcano did not confirm the {label} setting")
        # A matching reply belongs to this write, even if another edit has queued.
        self._publish(**{field: actual})

    async def set_heater_temperature(
        self,
        temperature: float,
        *,
        wait: bool = False,
        unit: str = "C",
        use_device_unit: bool = False,
    ) -> None:
        """Round number entity input in the Volcano's display unit."""
        target: float
        generation = self._generation

        async def write_temperature() -> None:
            nonlocal target
            value, display_unit = temperature, unit
            if use_device_unit:
                self._check_unit_connection(generation)
                display_unit = self.state.temperature_unit or self.state.temperature_unit_fallback
                if display_unit is None:
                    raise HomeAssistantError(
                        "Volcano temperature unit is unknown; reconnect the device"
                    )
                if display_unit == "F":
                    value = temperature * 9 / 5 + 32
            payload = encode_temperature(value, display_unit)
            target = decode_temperature(payload)
            first_target = self.last_readings.target_temperature is None
            await self._write_setting(
                UUID_HEATER_SETPOINT,
                payload,
                "target_temperature",
                target,
                decode_temperature,
                "target temperature",
            )
            # Standby ignores the first passive reading. A confirmed edit is activity.
            if first_target:
                self.standby.activity()

        async with self._reserve_edit("target_temperature", unit_lock=use_device_unit) as edit:
            generation, sequence = await self._command(write_temperature, setting=edit)
        if wait:
            await self.wait_for_temperature(target, generation, sequence)

    @callback
    def normal_brightness_changed(self) -> None:
        """An explicit normal preset takes priority over an older display edit."""
        self._normal_brightness_revision += 1
        self._latest_edits.pop("led_brightness", None)

    async def set_led_brightness(self, brightness: int) -> None:
        if not MIN_BRIGHTNESS <= brightness <= MAX_BRIGHTNESS:
            raise ValueError("Brightness must be between 0 and 100")

        async def manual() -> None:
            revision = self._normal_brightness_revision
            previous = self.last_readings.led_brightness
            try:
                await self._write_brightness(brightness)
            except HomeAssistantError:
                # A conflicting readback can already contain a newer panel edit.
                actual = self.state.led_brightness
                if actual is not None and actual != previous:
                    self.standby.reconcile_brightness(actual, previous)
                raise
            if revision != self._normal_brightness_revision:
                # The newer preset may have matched the panel before this
                # in-flight write completed. Reapply it, even in that case.
                self.standby.activity()
                raise HomeAssistantError("Volcano brightness superseded by a newer preset")
            self.standby.activity(brightness=brightness)

        async with self._reserve_edit("led_brightness") as edit:
            await self._command(manual, setting=edit)

    async def _check_display(self, brightness: int) -> None:
        """Catch a manual adjustment made since the last settings poll."""
        if not self.can_read_brightness:
            return
        # A new level takes priority and can replace the pending request.
        first_reading = self.last_readings.led_brightness is None
        dimming = self.standby.dim_level is not None
        try:
            async with self._interruptible_io(limit=None if dimming else 1):
                await self._read_fields((BRIGHTNESS_READING,))
                # On an idle reconnect both reads can miss a manual edit.
                # Retry once within the same wake deadline before overwriting it.
                if (
                    not dimming
                    and self.last_readings.led_brightness is None
                    and self.standby.status == "Idle"
                    and self.standby.pending == brightness
                    and not self.disconnecting
                    and not self._off_waiters
                    and not self._rollback_waiters
                ):
                    await self._read_fields((BRIGHTNESS_READING,))
        except CONNECTION_ERRORS as err:
            if not dimming:
                return
            raise BrightnessCheckError("Brightness check failed") from err
        # A missed read shouldn't keep the screen dark when heating starts.
        if not dimming:
            return
        current = self.state.led_brightness
        if current is None:
            raise BrightnessCheckError("Brightness not available")
        if first_reading and current < brightness and self.standby.pending == brightness:
            self.standby.activity(brightness=current)

    async def async_apply_standby(self, brightness: int) -> None:
        """Give OFF priority and recheck the display request once BLE is free."""

        while self.connected:
            if (disconnect := self._disconnect_task) is not None and not disconnect.done():
                # A failed Disconnect can leave a live link. Recheck the request
                # after shutdown finishes, without holding its Bluetooth lock.
                await asyncio.wait({disconnect})
                continue
            async with self._io_lock:
                if not self.connected or self.standby.pending != brightness:
                    return
                if self.disconnecting:
                    continue
                if not self._off_waiters and not self._rollback_waiters:
                    # A missed poll on an awake display can hide a manual edit.
                    # Only a real wake should restore the old level without a good read.
                    missed_poll = (
                        self.state.led_brightness is None
                        and self.last_readings.led_brightness == brightness
                        and self.can_read_brightness
                        and not self.standby.restoring_display
                    )
                    if (
                        missed_poll
                        or self.standby.dim_level == brightness
                        or self.standby.restoring_display
                    ):
                        await self._check_display(brightness)
                        if missed_poll and self.state.led_brightness is None:
                            return
                        if (
                            self.standby.dim_level == brightness
                            and not await self._outputs_still_off()
                        ):
                            return
                        if not self.connected or self.standby.pending != brightness:
                            return
                        if self.disconnecting or self._off_waiters or self._rollback_waiters:
                            continue
                    if self.state.led_brightness == brightness:
                        return
                    dimming = self.standby.dim_level == brightness
                    try:
                        # Automatic LED writes can be reconciled by reading back the
                        # display later. Never apply this deadline to output writes.
                        async with self._interruptible_io():
                            if dimming:
                                self.standby.before_dim(brightness)
                            await self._write_brightness(brightness)
                    except CONNECTION_ERRORS as err:
                        raise HomeAssistantError("Display brightness change failed") from err
                    finally:
                        # A physical start during the write must wake the screen
                        # before the pending dim is published to automations.
                        if dimming:
                            await self._outputs_still_off()
                    return
            # Let a queued OFF take the lock, or clear its waiter if cancelled.
            # Reacquiring an uncontended asyncio.Lock need not yield on its own.
            await asyncio.sleep(0)

    async def _write_brightness(self, brightness: int) -> None:
        await self._write_setting(
            UUID_LED_BRIGHTNESS,
            brightness.to_bytes(2, "little"),
            "led_brightness",
            brightness,
            decode_brightness,
            "brightness",
        )

    async def set_auto_shutoff_setting(self, minutes: int) -> None:
        if not MIN_SHUTOFF_MINUTES <= minutes <= MAX_SHUTOFF_MINUTES:
            raise ValueError(
                f"Auto shutoff must be {MIN_SHUTOFF_MINUTES}–{MAX_SHUTOFF_MINUTES} minutes"
            )
        async with self._reserve_edit("auto_shut_off_setting") as edit:
            await self._command(
                lambda: self._write_setting(
                    UUID_AUTO_SHUT_OFF_SETTING,
                    (minutes * 60).to_bytes(2, "little"),
                    "auto_shut_off_setting",
                    minutes,
                    decode_shutoff_minutes,
                    "auto shutoff",
                ),
                setting=edit,
            )

    async def set_vibration(self, enabled: bool) -> None:
        async def write_register() -> None:
            if not self.supports_vibration:
                raise HomeAssistantError("Volcano vibration control is unavailable")
            try:
                await self._write(REGISTER3_UUID, encode_vibration(enabled))
                data = await self._read_optional(REGISTER3_UUID)
                actual = decode_vibration(data) if data is not None else None
            except (_OptionalReadError, ProtocolError) as err:
                self._publish(vibration=None)
                raise HomeAssistantError("Volcano could not confirm the vibration setting") from err
            except (asyncio.CancelledError, *CONNECTION_ERRORS):
                self._publish(vibration=None)
                raise
            if actual != enabled:
                self._publish_settings(vibration=actual)
                raise HomeAssistantError("Volcano did not confirm the vibration setting")
            self._publish(vibration=actual)

        async with self._reserve_edit("vibration") as edit:
            await self._command(write_register, setting=edit)

    def _check_unit_connection(self, generation: int) -> None:
        if not self.connected or generation != self._generation:
            raise HomeAssistantError("Volcano disconnected during the temperature unit change")

    async def set_temperature_unit(self, unit: str) -> None:
        payload = encode_temperature_unit(unit)
        generation = self._generation
        sequence = None
        acknowledged = False

        async def write_register() -> None:
            nonlocal sequence, acknowledged
            self._check_unit_connection(generation)
            if not self.supports_temperature_unit:
                raise HomeAssistantError("Volcano temperature unit control is unavailable")
            sequence = self._unit_sequence
            self._confirming_unit = unit
            try:
                acknowledged = await self._write(REGISTER2_UUID, payload)
            finally:
                # The device can repeat its previous unit before applying the write.
                # A matching notification counts immediately. A refusal must be newer.
                if self.state.temperature_unit != unit:
                    sequence = self._unit_sequence

        async with self._reserve_edit("temperature_unit", unit_lock=True) as edit:
            try:
                await self._command(write_register, setting=edit)
                await self._confirm_temperature_unit(unit, generation, sequence, acknowledged)
            except (HomeAssistantError, asyncio.CancelledError) as err:
                if sequence is None or not self.connected or generation != self._generation:
                    raise
                # One old readback can predate the change. Preserve a fresh
                # notification or a unit repeatedly read through the timeout.
                samples = self._unit_sequence - sequence
                reported = self.state.temperature_unit
                fresh = self._last_unit_notification > sequence or (
                    samples > 0 and reported == unit
                )
                refused = (
                    samples > 1
                    and reported is not None
                    and not isinstance(err, asyncio.CancelledError)
                )
                if not fresh and not refused:
                    self._unit_write_uncertain = True
                    self._unit_write_acknowledged = False
                    self._publish(temperature_unit=None, temperature_unit_fallback=None)
                raise
            finally:
                self._confirming_unit = None

    async def _confirm_temperature_unit(
        self, unit: str, generation: int, sequence: int, acknowledged: bool
    ) -> None:
        readable = "read" in self._properties(REGISTER2_UUID)
        retry_delay = 0.1

        def confirmed() -> bool:
            self._check_unit_connection(generation)
            # An already selected unit on notify-only firmware may not be repeated.
            return self.state.temperature_unit == unit and (
                self._unit_sequence != sequence or (not readable and acknowledged)
            )

        async def refresh() -> None:
            if not confirmed():
                await self._read_temperature_unit(confirming=True)

        try:
            async with asyncio.timeout(IO_TIMEOUT):
                while True:
                    if readable:
                        await self._command(refresh)
                    if confirmed():
                        return
                    # A successful read can still contain the pre-write unit.
                    # Keep number commands queued, but free Bluetooth for OFF.
                    if readable:
                        with suppress(TimeoutError):
                            await asyncio.wait_for(self._changed.wait(), retry_delay)
                        retry_delay = min(1.0, retry_delay * 2)
                    else:
                        await self._changed.wait()
        except TimeoutError:
            if confirmed():
                return
            if (
                acknowledged
                and not readable
                and (not self._last_unit_notification or self._unit_write_uncertain)
            ):
                # Setting the existing unit need not trigger a notification.
                self._unit_write_acknowledged = True
                self._unit_write_uncertain = False
                self._publish(temperature_unit=unit, temperature_unit_fallback=None)
                return
        raise HomeAssistantError("Volcano did not confirm the temperature unit")

    async def wait_until_connected(
        self, timeout: float = CONNECT_WAIT_TIMEOUT, *, wait_for_request: bool = False
    ) -> None:
        try:
            async with asyncio.timeout(timeout):
                while True:
                    changed = self._changed
                    if self.connected and not self.disconnecting:
                        return
                    if self._closed or (not self._requested and not wait_for_request):
                        raise HomeAssistantError("Volcano connection was stopped")
                    await changed.wait()
        except TimeoutError as err:
            if wait_for_request:
                raise HomeAssistantError(
                    f"Volcano did not connect within {timeout:g} seconds"
                ) from err
            raise HomeAssistantError(
                f"Timed out connecting to the Volcano after {timeout:g} seconds. "
                "Connection retries continue; use Disconnect to stop them or increase "
                "the connect action timeout."
            ) from err

    async def async_refresh_trigger_target(self, *, check_heat: bool = False) -> bool:
        """Refresh the device settings used by a temperature automation."""
        generation = self._generation
        async with self._io_lock:
            if (
                not self.connected
                or self._generation != generation
                or self.disconnecting
                or self._off_waiters
            ):
                return False
            try:
                async with self._interruptible_io(limit=1):
                    if check_heat and "read" in self._properties(UUID_PUMP_NOTIFICATIONS):
                        if not await self._read_status():
                            return False
                    await self._read_setpoint()
            except CONNECTION_ERRORS:
                return False
            return (
                self.connected
                and not self.disconnecting
                and not self._off_waiters
                and (not check_heat or self.state.heat_state is True)
                and self.state.target_temperature is not None
            )

    async def async_confirm_target(self, target: float) -> bool:
        """Verify the physical setpoint and heat before announcing a crossing."""
        return (
            await self.async_refresh_trigger_target(check_heat=True)
            and self.state.target_temperature == target
            and self.temperature_is_fresh
            and self.state.current_temperature >= target
        )

    async def wait_for_temperature(
        self,
        target: float,
        generation: int,
        sequence: int,
        timeout: float = TEMPERATURE_TIMEOUT,
    ) -> None:
        """Wait for a new reading at or above the target on this connection."""
        revision = self._target_revision

        def reached() -> bool:
            if not self.connected or generation != self._generation:
                raise HomeAssistantError("Volcano disconnected while waiting for temperature")
            if self._last_failed_sample > sequence:
                raise HomeAssistantError("Could not read the Volcano temperature while waiting")
            if self.state.target_temperature != target or revision != self._target_revision:
                raise HomeAssistantError("Volcano temperature target changed while waiting")
            return (
                self._temperature_sequence > sequence
                and self.temperature_is_fresh
                and self.state.current_temperature >= target
            )

        try:
            async with asyncio.timeout(timeout):
                while True:
                    changed = self._changed
                    if reached():
                        # The panel can change the target between its five-poll
                        # refreshes. Check again before a workflow starts the pump.
                        async with self._io_lock:
                            if reached():
                                try:
                                    await self._read_setpoint()
                                except CONNECTION_ERRORS as err:
                                    raise HomeAssistantError(
                                        "Could not verify the Volcano temperature target"
                                    ) from err
                                if reached():
                                    return
                    await changed.wait()
        except TimeoutError as err:
            raise HomeAssistantError(
                f"Timed out waiting for Volcano temperature {target} °C"
            ) from err

    async def wait_for_current_target(self, timeout: float) -> None:
        """Use the same fresh-sample and target checks as set_temperature."""
        if not self.connected or self.disconnecting:
            raise HomeAssistantError("Volcano is not connected")
        # The initial read can itself discover a change made on the panel.
        revision = self._target_revision if self.state.target_temperature is not None else None
        try:
            async with asyncio.timeout(timeout):
                if not await self.async_refresh_trigger_target():
                    raise HomeAssistantError("Could not verify the Volcano target temperature")
                if revision is not None and self._target_revision != revision:
                    raise HomeAssistantError("Volcano temperature target changed while waiting")
                target = self.state.target_temperature
                assert target is not None
                await self.wait_for_temperature(
                    target, self._generation, self._temperature_sequence, timeout
                )
        except TimeoutError as err:
            raise HomeAssistantError(
                "Timed out waiting for the Volcano target temperature"
            ) from err

    async def wait_until_outputs_off(self, timeout: float, *, check_once: bool = False) -> None:
        """Wait for both OFF states without stopping either output."""
        generation = self._generation
        sequence = self._reports.sequence
        first = True

        def check_connection() -> None:
            if not self.connected or self.disconnecting or generation != self._generation:
                raise HomeAssistantError("Volcano disconnected while waiting for heat and air")

        try:
            async with asyncio.timeout(timeout):
                while True:
                    check_connection()
                    async with self._io_lock:
                        check_connection()
                        # Verify cached OFF values on readable firmware. Never
                        # accept an old report while a start is still unsettled.
                        readable = "read" in self._properties(UUID_PUMP_NOTIFICATIONS)
                        if first and readable and not (self.starting_output or self._off_waiters):
                            try:
                                async with self._interruptible_io(limit=1):
                                    await self._read_status()
                            except CONNECTION_ERRORS:
                                pass
                        first = False
                        check_connection()
                        confirmed = (
                            self._reports.sequence > sequence
                            if readable
                            else self._notified_outputs >= OFF_OUTPUTS.keys()
                        )
                        if (
                            confirmed
                            and not self.starting_output
                            and self.state.heat_state is False
                            and self.state.pump_state is False
                        ):
                            return
                        if check_once:
                            raise HomeAssistantError("Heat and air must both be off")
                        # Share the next scheduled poll between simultaneous
                        # waiters. Reading on every update can wake them in a loop.
                        if readable:
                            self._refresh_status = True
                        changed = self._changed
                    await changed.wait()
        except TimeoutError as err:
            raise HomeAssistantError(
                "Timed out waiting for Volcano heat and air to turn off"
            ) from err
