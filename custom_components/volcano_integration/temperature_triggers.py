"""Device temperature triggers with thresholds chosen by each automation."""

from typing import TYPE_CHECKING

from homeassistant.core import CALLBACK_TYPE, Event, HassJob, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, TEMP_POLL_INTERVAL
from .events import EVENT_TYPE

if TYPE_CHECKING:
    from .bluetooth_coordinator import VolcanoBTManager

_SIGNAL = f"{DOMAIN}_temperature_"


@callback
def publish_sample(manager: "VolcanoBTManager", entry_id: str, *, sampled: bool) -> None:
    """Keep automation subscriptions across reloads without polling for each rule."""
    async_dispatcher_send(manager.hass, _SIGNAL + entry_id, manager, sampled)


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
            not valid
            or not manager.connected
            or manager.disconnecting
            or state.target_temperature != target
            or not manager.temperature_is_fresh
            or (stable and not state.heat_state)
            or not matches(state.current_temperature, target)
        ):
            reset()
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
        if (
            manager.disconnecting
            or state.target_temperature is None
            or state.current_temperature is None
            or (stable and not state.heat_state)
        ):
            reset()
            return
        now = hass.loop.time()
        if target != state.target_temperature:
            first = target is None
            reset()
            target = state.target_temperature
            # Connecting publishes the initial reading before the link is ready.
            # Use it as a baseline only, never as a crossing or elapsed time.
            if first and not stable and not sampled:
                previous_sample = manager.temperature_read_at
                armed = (
                    previous_sample is not None
                    and now - previous_sample <= 5 * TEMP_POLL_INTERVAL
                    and not matches(state.current_temperature, target)
                )
        if not sampled:
            return
        if previous_sample is not None and now - previous_sample > 5 * TEMP_POLL_INTERVAL:
            reset()
        if not matches(state.current_temperature, target):
            reset()
            armed = not stable
            previous_sample = now
            return
        elif stable and since is None:
            since = now
            armed = True
        previous_sample = now
        if not armed or pending or (stable and now - since < config["duration"]):
            return
        pending = True
        hass.async_create_task(
            confirm(manager, revision), "Confirm Volcano temperature", eager_start=False
        )

    if manager := hass.data.get(DOMAIN, {}).get(entry_id):
        sample(manager, False)
    unsubscribe = async_dispatcher_connect(hass, _SIGNAL + entry_id, sample)

    @callback
    def remove() -> None:
        reset()
        unsubscribe()

    return remove
