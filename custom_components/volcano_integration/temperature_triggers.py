"""Device temperature triggers with thresholds chosen by each automation."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from homeassistant.core import CALLBACK_TYPE, Event, HassJob, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, TEMP_POLL_INTERVAL
from .events import CROSSING_TIMEOUT, EVENT_TYPE

if TYPE_CHECKING:
    from .bluetooth_coordinator import VolcanoBTManager

_SIGNAL = f"{DOMAIN}_temperature_"


@callback
def publish_sample(manager: "VolcanoBTManager", entry_id: str, *, sampled: bool) -> None:
    """Keep automation subscriptions across reloads without polling for each rule."""
    async_dispatcher_send(manager.hass, _SIGNAL + entry_id, manager, sampled)


@callback
def subscribe_samples(
    hass: HomeAssistant, entry_id: str, listener: Callable[["VolcanoBTManager", bool], None]
) -> CALLBACK_TYPE:
    return async_dispatcher_connect(hass, _SIGNAL + entry_id, listener)


@callback
def attach_temperature_trigger(
    hass: HomeAssistant,
    entry_id: str,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    """Evaluate one rule. Only fresh samples can advance a stability interval."""
    stable = config["type"] == "temperature_stable"
    degrees = config["tolerance" if stable else "gap"]
    # A difference of 9 °F is 5 °C. There is no offset for differences.
    threshold = degrees * 5 / 9 if config["unit"] == "°F" else degrees
    job = HassJob(action, f"Volcano {config['type']}")
    target = previous_sample = since = None
    armed = False
    pending = False
    revision = 0

    def reset() -> None:
        nonlocal previous_sample, since, armed, pending, revision
        previous_sample = since = None
        armed = pending = False
        revision += 1

    def matches(temperature: float, setpoint: float) -> bool:
        difference = setpoint - temperature
        if stable:
            return abs(difference) <= threshold + 1e-9
        return difference >= threshold - 1e-9

    async def confirm(manager: "VolcanoBTManager", attempt: int) -> None:
        nonlocal armed, pending
        if attempt != revision:
            return
        # The panel's setpoint can change between five-second refreshes. This
        # read may itself publish a new target and invalidate the attempt.
        valid = await manager.async_refresh_trigger_target(check_heat=stable)
        if attempt != revision:
            return
        pending = False
        state = manager.state
        if (
            not manager.connected
            or manager.disconnecting
            or manager.last_readings.target_temperature != target
            or not manager.temperature_is_fresh
            or (stable and (not valid or not state.heat_state))
            or (not stable and hass.loop.time() - since > CROSSING_TIMEOUT)
            or not matches(state.current_temperature, target)
        ):
            reset()
            return
        if not valid:
            # A below-target crossing can outlive one busy setpoint read.
            # Leave it armed for the next sample, never a setting change.
            return
        armed = False
        # Deliver the same template fields as an event trigger without broadcasting
        # one rule's threshold crossing to every automation on this device.
        data = {
            key: config[key]
            for key in ("device_id", "type", "unit", "gap", "duration", "tolerance")
            if key in config
        }
        event = Event(
            EVENT_TYPE, {**data, "temperature": state.current_temperature, "target": target}
        )
        trigger = {
            **trigger_info["trigger_data"],
            "platform": "device",
            "description": f"Volcano {config['type']}",
            "event": event,
        }
        hass.async_run_hass_job(job, {"trigger": trigger}, event.context)

    @callback
    def sample(manager: "VolcanoBTManager", sampled: bool) -> None:
        nonlocal target, previous_sample, since, armed, pending
        state = manager.state
        if not manager.connected:
            target = None
            reset()
            return
        # A missing setpoint still breaks a stability interval. For a crossing
        # we can compare with the last known target, then verify it over BLE.
        setpoint = state.target_temperature if stable else manager.last_readings.target_temperature
        if (
            manager.disconnecting
            or setpoint is None
            or state.current_temperature is None
            or (stable and not state.heat_state)
        ):
            reset()
            return
        now = hass.loop.time()
        if target != setpoint:
            reset()
            target = setpoint
            # Connecting and changing the target can both happen between samples.
            # A fresh reading can arm the next drop, never trigger it on its own.
            if not stable and not sampled and manager.temperature_is_fresh:
                previous_sample = manager.temperature_read_at
                armed = not matches(state.current_temperature, target)
        if not sampled:
            return
        if previous_sample is not None and now - previous_sample > 5 * TEMP_POLL_INTERVAL:
            reset()
        if not matches(state.current_temperature, target):
            reset()
            armed = not stable
            previous_sample = now
            return
        if since is None:
            since = now
            if stable:
                armed = True
        elif not stable and now - since > CROSSING_TIMEOUT:
            reset()
            return
        previous_sample = now
        if not armed or pending or (stable and now - since < config["duration"]):
            return
        pending = True
        hass.async_create_task(
            confirm(manager, revision), "Confirm Volcano temperature", eager_start=False
        )

    if manager := hass.data.get(DOMAIN, {}).get(entry_id):
        sample(manager, False)
    unsubscribe = subscribe_samples(hass, entry_id, sample)

    @callback
    def remove() -> None:
        reset()
        unsubscribe()

    return remove
