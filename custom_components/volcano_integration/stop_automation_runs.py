"""Cancel automation runs without changing their enabled state or triggers."""

import asyncio
import logging
from collections.abc import Coroutine

import voluptuous as vol
from homeassistant.auth.permissions.const import CAT_ENTITIES, POLICY_CONTROL
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)
STOP_PHASE_TIMEOUT = 1.0
SERVICE_STOP_AUTOMATION_RUNS = "stop_automation_runs"
STOP_AUTOMATION_RUNS_SCHEMA = vol.Schema(
    {
        vol.Required("entity_id"): vol.All(
            cv.entity_ids, vol.Length(min=1), [vol.Match(r"^automation\.")]
        )
    }
)


async def _check_permissions(hass: HomeAssistant, call: ServiceCall, entity_ids: list[str]) -> None:
    if call.context.user_id is not None:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None:
            raise UnknownUser(context=call.context, permission=POLICY_CONTROL)
        for entity_id in entity_ids:
            if not user.is_active or not user.permissions.check_entity(entity_id, POLICY_CONTROL):
                raise Unauthorized(
                    context=call.context,
                    entity_id=entity_id,
                    perm_category=CAT_ENTITIES,
                    permission=POLICY_CONTROL,
                )


def _log_late_failure(task: asyncio.Task) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        _LOGGER.warning("%s failed after cancellation was requested: %s", task.get_name(), error)


async def _stop_phase(hass: HomeAssistant, stops: dict[str, Coroutine]) -> list[str]:
    """Start all cancellations in this phase, then bound the wait for cleanup."""
    if not stops:
        return []
    tasks = {
        hass.async_create_background_task(stop, f"Volcano stop {entity}"): entity
        for entity, stop in stops.items()
    }
    # A script can be waiting inside its own finally block. Don't interrupt its
    # cleanup or let it delay the OFF writes indefinitely. Never retry a late
    # stop, which could affect a new run.
    try:
        _, pending = await asyncio.wait(tasks, timeout=STOP_PHASE_TIMEOUT)
    except asyncio.CancelledError:
        for task in tasks:
            task.add_done_callback(_log_late_failure)
        raise
    errors = []
    for task, entity in tasks.items():
        if task in pending:
            task.add_done_callback(_log_late_failure)
            errors.append(f"{entity}: timed out waiting for cancellation. Check heat and air.")
        elif task.cancelled():
            errors.append(f"{entity}: cancellation was interrupted")
        elif (error := task.exception()) is not None:
            errors.append(f"{entity}: {error}")
    return errors


async def async_stop_selected_runs(hass: HomeAssistant, call: ServiceCall) -> list[str]:
    """Attempt every selected automation, then any scripts the automations could start."""
    targets = list(dict.fromkeys(call.data["entity_id"]))
    errors = []

    async def stop_entity(entity_id: str) -> None:
        if entity_id.startswith("automation."):
            domain, service = DOMAIN, SERVICE_STOP_AUTOMATION_RUNS
        else:
            domain, service = "script", "turn_off"
            await _check_permissions(hass, call, [entity_id])
            state = hass.states.get(entity_id)
            if state is None or state.state in ("unknown", "unavailable"):
                raise ServiceValidationError("Script is unavailable")
        await hass.services.async_call(
            domain, service, {"entity_id": entity_id}, blocking=True, context=call.context
        )

    for domain in ("automation", "script"):
        stops = {e: stop_entity(e) for e in targets if e.startswith(f"{domain}.")}
        errors.extend(await _stop_phase(hass, stops))
    return errors


async def async_stop_automation_runs(hass: HomeAssistant, call: ServiceCall) -> None:
    """Stop current runs only, with control permission for every explicit target."""
    entity_ids = list(dict.fromkeys(call.data["entity_id"]))
    await _check_permissions(hass, call, entity_ids)

    # Automation has no stop-only service. Use the same Script cancellation API
    # as HA's turn_off action, without disabling the entity or removing triggers.
    component = hass.data.get("automation")
    scripts = {}
    for entity_id in entity_ids:
        entity = component.get_entity(entity_id) if component is not None else None
        state = hass.states.get(entity_id)
        if entity is None or state is None or state.state == "unavailable":
            raise ServiceValidationError(f"Automation {entity_id} is not available")
        script = getattr(entity, "action_script", None)
        if not callable(getattr(script, "async_stop", None)):
            raise ServiceValidationError(
                f"Stopping runs without disabling {entity_id} is not supported"
            )
        scripts[entity_id] = script

    errors = await _stop_phase(
        hass, {entity_id: script.async_stop() for entity_id, script in scripts.items()}
    )
    if errors:
        raise HomeAssistantError("Could not stop automation runs: " + "; ".join(errors))
