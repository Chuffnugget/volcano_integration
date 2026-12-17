/* Test-only Home Assistant facade. Never included in the HACS release. */
export function setup(card, options = {}) {
  const keys = { current: "current_temperature", target: "heater_temperature_setpoint", heat: "heat_status", air: "pump_status", connection: "bt_status", brightness: "led_brightness_number", shutoff: "auto_shutoff_minutes", vibration: "vibration", heatOn: "heat_on_button", airOn: "pump_on_button" };
  const ids = { current: "sensor.renamed_current", target: "number.renamed_target", heat: "sensor.renamed_heat", air: "sensor.renamed_air", connection: "sensor.renamed_bluetooth", brightness: "number.renamed_brightness", shutoff: "number.renamed_shutoff", vibration: "switch.renamed_vibration", heatOn: "button.renamed_heat_on", airOn: "button.renamed_air_on" };
  for (const [key, domain] of Object.entries({
    auto_standby: "switch", active_brightness: "number", standby_brightness: "number",
    standby_delay: "number", standby_status: "sensor",
  })) {
    keys[key] = key;
    ids[key] = `${domain}.renamed_${key}`;
  }
  keys.airOff = "pump_off_button";
  ids.airOff = "button.renamed_air_off";
  const registry = Object.entries(ids).map(([role, entity_id]) => ({
    entity_id, device_id: "volcano-one", platform: "volcano_integration", unique_id: `volcano_${keys[role]}_aa:bb:cc:dd:ee:ff`, disabled_by: null,
  }));
  registry.push(...registry.map(entry => ({ ...entry, device_id: "volcano-two", entity_id: `${entry.entity_id}_2`, unique_id: entry.unique_id.replace("aa:bb:cc:dd:ee:ff", "11:22:33:44:55:66") })));
  const callbacks = new Set();
  const calls = [];
  let subscriptions = 0;
  const hass = {
    states: {
      [ids.current]: { state: "180", attributes: { unit_of_measurement: "°C", device_temperature_unit: "C" } },
      [ids.target]: { state: "180", attributes: { unit_of_measurement: "°C", device_temperature_unit: "C", min: 40, max: 230, step: 1 } },
      [ids.heat]: { state: "OFF", attributes: {} },
      [ids.air]: { state: "OFF", attributes: {} },
      [ids.heatOn]: { state: "unknown", attributes: {} },
      [ids.airOn]: { state: "unknown", attributes: {} },
      [ids.airOff]: { state: "unknown", attributes: {} },
      [ids.connection]: { state: "CONNECTED", attributes: {} },
      [ids.brightness]: { state: "80", attributes: { min: 0, max: 100, step: 1, unit_of_measurement: "%" } },
      [ids.shutoff]: { state: "120", attributes: { min: 30, max: 360, step: 1, unit_of_measurement: "min" } },
      [ids.vibration]: { state: "off", attributes: {} },
      [ids.auto_standby]: { state: "off", attributes: {} },
      [ids.active_brightness]: { state: "80", attributes: { min: 0, max: 100, step: 1, unit_of_measurement: "%" } },
      [ids.standby_brightness]: { state: "10", attributes: { min: 0, max: 100, step: 1, unit_of_measurement: "%" } },
      [ids.standby_delay]: { state: "300", attributes: { min: 10, max: 300, step: 1, unit_of_measurement: "s" } },
      [ids.standby_status]: { state: "Disabled", attributes: {} },
    },
    config: { unit_system: { temperature: "°C" } },
    devices: { "volcano-one": { id: "volcano-one", identifiers: [["volcano_integration", "aa:bb:cc:dd:ee:ff"]] } },
    connection: { subscribeEvents: async callback => {
      callbacks.add(callback); subscriptions++;
      return () => { if (callbacks.delete(callback)) subscriptions--; };
    } },
    callWS: async () => {
      if (demo.registryFailure) throw new Error("Registry offline");
      return registry;
    },
    callService: async (domain, service, data) => {
      calls.push({ domain, service, data });
      if (demo.failure) throw new Error(demo.failure);
      const failure = demo.failures?.[data.entity_id] || demo.failures?.[service];
      if (failure) throw new Error(failure);
      if (demo.pauseServices?.includes(service)) await new Promise(resolve => { demo.resumeServices[service] = resolve; });
      else if (demo.pause) await new Promise(resolve => { demo.resume = resolve; });
      if (!demo.confirm) return;
      if (domain === "volcano_integration" && service === "stop_all") {
        for (const entity of data.entity_id || []) {
          const state = hass.states[entity];
          if (!state) continue;
          state.attributes.current = 0;
          if (entity.startsWith("script.")) state.state = "off";
        }
        hass.states[ids.heat].state = "OFF";
        hass.states[ids.air].state = "OFF";
      }
      if (domain === "volcano_integration" && service === "stop_automation_runs") {
        hass.states[data.entity_id].attributes.current = 0;
      }
      if (service === "turn_on" || service === "turn_off") {
        hass.states[data.entity_id].state = service === "turn_on" ? "on" : "off";
        if (domain === "script") hass.states[data.entity_id].attributes.current = service === "turn_on" ? 1 : 0;
      }
      if (service === "set_value" && !hass.states[data.entity_id].attributes.device_temperature_unit) {
        hass.states[data.entity_id].state = String(data.value);
      } else if (service === "set_value") {
        const state = hass.states[data.entity_id];
        // HA converts to native Celsius; the integration rounds in the device's unit.
        const fahrenheit = state.attributes.unit_of_measurement === "°F";
        const kelvin = state.attributes.unit_of_measurement === "K";
        const native = kelvin ? data.value - 273.15 : fahrenheit ? (data.value - 32) * 5 / 9 : data.value;
        const celsius = state.attributes.device_temperature_unit === "F"
          ? Math.round((Math.round(native * 9 / 5 + 32) - 32) * 5 / 9 * 10) / 10 : Math.round(native);
        const value = kelvin ? celsius + 273.15 : fahrenheit ? Number((celsius * 9 / 5 + 32).toFixed(4)) : celsius;
        state.state = String(value);
      }
      if (service.startsWith("heat_")) hass.states[ids.heat].state = service.endsWith("on") ? "ON" : "OFF";
      if (service.startsWith("pump_")) hass.states[ids.air].state = service.endsWith("on") ? "ON" : "OFF";
      if (service === "connect" || service === "disconnect") {
        if (service === "disconnect" && hass.states[ids.connection].state === "CONNECTED") {
          hass.states[ids.heat].state = "OFF";
          hass.states[ids.air].state = "OFF";
        }
        hass.states[ids.connection].state = service === "connect" ? "CONNECTED" : "DISCONNECTED";
        hass.states[ids.connection].attributes.connection_requested = service === "connect";
      }
      card.hass = hass;
    },
  };
  const demo = { card, hass, ids, registry, calls, confirm: true, resumeServices: {},
    get subscriptions() { return subscriptions; },
    update(role, state, attributes) {
      hass.states[ids[role]] = { ...hass.states[ids[role]], state, attributes: { ...hass.states[ids[role]].attributes, ...attributes } };
      card.hass = hass;
    },
    setDeviceUnit(unit) {
      for (const role of ["current", "target"]) hass.states[ids[role]].attributes.device_temperature_unit = unit;
      card.hass = hass;
    },
    registryChanged() { callbacks.forEach(callback => callback({})); },
  };
  card.setConfig({ type: "custom:volcano-hybrid-card", device: "volcano-one", ...options });
  card.hass = hass;
  return demo;
}
