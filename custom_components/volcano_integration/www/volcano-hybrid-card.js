const DOMAIN = "volcano_integration";
const HOLD_DELAY = 400;
const HOLD_INTERVAL = 120;
const HOLD_SEND_INTERVAL = 300;
const PUMP_SECONDS = { min: 1, max: 300, step: 1 };
const PRESET_TEMPERATURES = Array.from({ length: 13 }, (_, index) => 170 + index * 5);
const EXTRA_OPTIONS = {
  show_brightness: "Show brightness",
  show_auto_shutoff: "Show auto shutoff",
  show_vibration: "Show vibration",
  show_auto_standby: "Show Auto Standby",
  show_timed_pump: "Show timed air pump",
  show_connection_diagnostics: "Show connection diagnostics",
  show_stop_all: "Show Stop all",
  show_script_buttons: "Show script buttons",
  show_temperature_presets: "Show temperature presets",
};
const DEFAULT_OPTIONS = {
  temperature_acceleration: 100,
  pump_duration: 5,
  ...Object.fromEntries(Object.keys(EXTRA_OPTIONS).map(key => [key, false])),
  stop_all_entities: [],
  collapse_extras: false,
};
const COLOURS = {
  panel_top: ["Panel", "Top", "#373a36"],
  panel_bottom: ["Panel", "Bottom", "#242724"],
  card_background: ["Panel", "Background", "#292b29"],
  card_border: ["Panel", "Border", "#454744"],
  shadow: ["Panel", "Shadow", "#000000"],
  screen_top: ["Display", "Background top", "#696e65"],
  screen_bottom: ["Display", "Background bottom", "#52594f"],
  screen_bezel: ["Display", "Bezel", "#151a15"],
  screen_border: ["Display", "Border", "#81867b"],
  current_temperature: ["Display", "Current temperature", "#ff850c"],
  target_temperature: ["Display", "Target temperature", "#f4f5f0"],
  icons: ["Display", "Icons", "#f5f6f0"],
  icon_glow: ["Display", "Icon glow", "#eeeeee"],
  button_background: ["Buttons", "Background", "#30332f"],
  button_border: ["Buttons", "Border", "#c4c9c0"],
  button_text: ["Buttons", "Text", "#f1f2ef"],
  button_symbols: ["Buttons", "Plus / minus", "#f5f5f0"],
  active_background: ["Buttons", "On background", "#583716"],
  active_border: ["Buttons", "On border", "#ff850c"],
  active_text: ["Buttons", "On text", "#ff9c33"],
  offline_border: ["Buttons", "Disconnected border", "#858884"],
  offline_text: ["Buttons", "Disconnected text", "#92958f"],
  hover: ["Buttons", "Hover", "#ffffff"],
  pressed: ["Buttons", "Pressed", "#ffffff"],
  focus: ["Buttons", "Keyboard focus", "#ffb55f"],
  status_background: ["Status", "Background", "#181a19"],
  status_text: ["Status", "Text", "#c5c8c5"],
  status_error: ["Status", "Error text", "#ffb68c"],
};

const MINI_OPTIONS = {
  show_device_name: "Show device name",
  show_bluetooth: "Show Bluetooth button",
  show_heat: "Show Heat button",
  show_air: "Show Air button",
  show_button_icons: "Show Heat and Air icons",
  show_button_text: "Show Heat and Air text",
  show_temperature_labels: "Show Current and Target labels",
  show_status: "Show status messages",
  show_temperature_slider: "Show temperature slider",
  show_temperature_buttons: "Show − and + buttons",
  dim_target: "Dim target temperature when heat is off",
  seven_segment: "Use seven-segment digits",
};
const MINI_DEFAULTS = {
  ...Object.fromEntries(Object.keys(MINI_OPTIONS).map(key => [key, key !== "show_device_name"])),
  slider_min: 40, slider_max: 230,
};
const MINI_COLOURS = {
  ...COLOURS,
  slider_fill: ["Slider", "Fill", "#ff850c"],
  slider_track: ["Slider", "Track", "#686b66"],
  slider_thumb: ["Slider", "Thumb", "#ff850c"],
  slider_thumb_border: ["Slider", "Thumb border", "#ffffff"],
  temperature_labels: ["Display", "Temperature labels", "#f4f5f0"],
  temperature_divider: ["Display", "Divider", "#aaafa4"],
  bluetooth_connected: ["Buttons", "Bluetooth connected", "#f5f6f0"],
  bluetooth_disconnected: ["Buttons", "Bluetooth disconnected", "#92958f"],
};

function cardConfig(config, mini = false) {
  // Ignore the unit override saved by older cards.
  const { temperature_unit, ...result } = config;
  if (result.colors != null) {
    if (typeof result.colors !== "object" || Array.isArray(result.colors)) throw new Error("Colours must be a mapping of colour names to #RRGGBB values.");
    for (const [key, value] of Object.entries(result.colors)) {
      if (!Object.hasOwn(mini ? MINI_COLOURS : COLOURS, key) || typeof value !== "string" || !/^#[0-9a-f]{6}$/i.test(value)) {
        throw new Error(`Check the colour name “${key}” and use a #RRGGBB value.`);
      }
    }
    result.colors = { ...result.colors };
  }
  if (result.temperature_acceleration !== undefined &&
      (!Number.isInteger(result.temperature_acceleration) || result.temperature_acceleration < 0 || result.temperature_acceleration > 300)) {
    throw new Error("Temperature acceleration must be a whole percentage from 0 to 300.");
  }
  if (result.pump_duration !== undefined && !validPumpDuration(result.pump_duration)) {
    throw new Error(`pump_duration must be a whole number of seconds from ${PUMP_SECONDS.min} to ${PUMP_SECONDS.max}.`);
  }
  if (mini) {
    const { slider_min: min, slider_max: max } = { ...MINI_DEFAULTS, ...result };
    if (!Number.isInteger(min) || !Number.isInteger(max) || min < 40 || max > 230 || min >= max) {
      throw new Error("Use whole degrees from 40 to 230 °C. Slider minimum must be below maximum.");
    }
    if (result.show_button_icons === false && result.show_button_text === false) {
      throw new Error("Show icons or text on the Heat and Air buttons.");
    }
  }
  const toggles = mini ? { ...MINI_OPTIONS, ...EXTRA_OPTIONS } : EXTRA_OPTIONS;
  for (const key of [...Object.keys(toggles), "collapse_extras"]) {
    if (result[key] !== undefined && typeof result[key] !== "boolean") throw new Error(`${key} must be true or false.`);
  }
  if (result.stop_all_entities !== undefined) {
    if (!Array.isArray(result.stop_all_entities) || result.stop_all_entities.some(id =>
      typeof id !== "string" || !/^(script|automation)\.[a-z0-9_]+$/.test(id))) {
      throw new Error("Stop all entities must be a list of script or automation entity IDs.");
    }
    result.stop_all_entities = [...new Set(result.stop_all_entities)];
  }
  if (result.script_buttons !== undefined) {
    if (!Array.isArray(result.script_buttons) || result.script_buttons.some(item =>
      !item || typeof item !== "object" || Array.isArray(item) ||
      typeof item.entity !== "string" || !/^script\.[a-z0-9_]+$/.test(item.entity) ||
      (item.show !== undefined && typeof item.show !== "boolean") ||
      Object.keys(item).some(key => !["entity", "show"].includes(key)))) {
      throw new Error("Each script button needs a script entity. If you set show, use true or false.");
    }
    if (new Set(result.script_buttons.map(item => item.entity)).size !== result.script_buttons.length) {
      throw new Error("Each script button must appear only once.");
    }
    result.script_buttons = result.script_buttons.map(item => ({ ...item }));
  }
  if (result.temperature_presets !== undefined) {
    if (!Array.isArray(result.temperature_presets) || result.temperature_presets.some(item =>
      !item || typeof item !== "object" || Array.isArray(item) || !PRESET_TEMPERATURES.includes(item.temperature) ||
      (item.show !== undefined && typeof item.show !== "boolean") ||
      (item.name !== undefined && (typeof item.name !== "string" || item.name.length > 60)) ||
      Object.keys(item).some(key => !["temperature", "name", "show"].includes(key)))) {
      throw new Error("Temperature presets use Celsius from 170 to 230 in steps of 5, with an optional name and show boolean.");
    }
    if (new Set(result.temperature_presets.map(item => item.temperature)).size !== result.temperature_presets.length) {
      throw new Error("Each preset temperature must appear only once.");
    }
    result.temperature_presets = result.temperature_presets.map(item => ({ ...item }));
  }
  return result;
}

function validPumpDuration(seconds) {
  return Number.isInteger(seconds) && seconds >= PUMP_SECONDS.min && seconds <= PUMP_SECONDS.max;
}

function temperaturePresets(config) {
  const selected = config.temperature_presets ?? PRESET_TEMPERATURES.map(temperature => ({ temperature }));
  const listed = new Set(selected.map(item => item.temperature));
  return [...selected, ...PRESET_TEMPERATURES.filter(temperature => !listed.has(temperature)).map(temperature => ({ temperature, show: false }))]
    .map(item => ({ ...item, show: item.show !== false }));
}

function scriptButtons(config) {
  const scripts = (config.stop_all_entities || []).filter(id => id.startsWith("script."));
  const ordered = (config.script_buttons || []).filter(item => scripts.includes(item.entity));
  const listed = new Set(ordered.map(item => item.entity));
  return [...ordered, ...scripts.filter(entity => !listed.has(entity)).map(entity => ({ entity }))]
    .map(item => ({ entity: item.entity, show: item.show !== false }));
}

const ROLES = {
  current: ["sensor", "current_temperature", "Current Temperature"],
  target: ["number", "heater_temperature_setpoint", "Heater Temperature Setpoint"],
  heat: ["sensor", "heat_status", "Heat Status"],
  air: ["sensor", "pump_status", "Pump Status"],
  connection: ["sensor", "bt_status", "Bluetooth Status"],
};
const OPTIONAL_ROLES = {
  heatOn: ["button", "heat_on_button"],
  airOn: ["button", "pump_on_button"],
  airOff: ["button", "pump_off_button"],
  brightness: ["number", "led_brightness_number"],
  shutoff: ["number", "auto_shutoff_minutes"],
  vibration: ["switch", "vibration"],
  auto_standby: ["switch", "auto_standby"],
  active_brightness: ["number", "active_brightness"],
  standby_brightness: ["number", "standby_brightness"],
  standby_delay: ["number", "standby_delay"],
  standby_status: ["sensor", "standby_status"],
};
const STANDBY_SLIDERS = ["active_brightness", "standby_brightness", "standby_delay"];
const SETTING_LABELS = {
  brightness: "current display brightness", shutoff: "auto shutoff", vibration: "vibration",
  auto_standby: "Auto Standby", active_brightness: "normal display brightness",
  standby_brightness: "dimmed display brightness", standby_delay: "standby delay",
};

// These controls edit Home Assistant preferences even when Bluetooth is offline.
function isStandbySetting(role) {
  return role === "auto_standby" || STANDBY_SLIDERS.includes(role);
}
const SEGMENTS = ["abcedf", "bc", "abged", "abgcd", "fgbc", "afgcd", "afgecd", "abc", "abcdefg", "abfgcd"];
const SEGMENT_PATHS = {
  a: "M7 2H27L31 6 27 10H7L3 6Z",
  b: "M29 11 33 7 31 29 27 32 24 28 26 14Z",
  c: "M27 34 31 37 29 58 25 61 22 57 24 38Z",
  d: "M4 60H24L28 64 24 68H4L0 64Z",
  e: "M2 35 6 38 4 57 0 61-3 57-1 39Z",
  f: "M4 8 8 12 6 28 2 32-1 28 1 12Z",
  g: "M5 30H25L29 34 25 38H5L1 34Z",
};

function renderDigits(element, value) {
  const rounded = Math.round(value);
  const displayed = Number.isFinite(value) && rounded >= 0 && rounded <= 999 ? String(rounded).padStart(3, " ") : "---";
  if (element.dataset.value === displayed) return;
  // Keep the SVG nodes alive during holds and incoming HA state updates.
  if (!element.childElementCount) {
    element.innerHTML = Array.from({ length: 3 }, (_, index) =>
      `<g transform="translate(${index * 44} 0)">${Object.values(SEGMENT_PATHS).map(path =>
        `<path d="${path}" opacity="0.035"/>`).join("")}</g>`).join("");
  }
  [...displayed].forEach((digit, index) => {
    if (element.dataset.value?.[index] === digit) return;
    const active = digit === "-" ? "g" : digit === " " ? "" : SEGMENTS[Number(digit)] || "";
    Object.keys(SEGMENT_PATHS).forEach((key, segmentIndex) => {
      const segment = element.children[index].children[segmentIndex];
      const opacity = active.includes(key) ? "1" : "0.035";
      if (segment.getAttribute("opacity") !== opacity) segment.setAttribute("opacity", opacity);
    });
  });
  element.dataset.value = displayed;
}

function displayUnit(value) {
  return value === "°F" || value === "F" ? "F" : value === "°C" || value === "C" ? "C" : null;
}

function unit(value) {
  return value === "K" ? "K" : displayUnit(value);
}

function convert(value, from, to) {
  if (!Number.isFinite(value) || !from || !to) return null;
  if (from === to) return value;
  const celsius = from === "K" ? value - 273.15 : from === "F" ? (value - 32) * 5 / 9 : value;
  if (to === "K") return celsius + 273.15;
  return to === "F" ? celsius * 9 / 5 + 32 : celsius;
}

// Current readings can overshoot the target. Setpoints have stricter limits.
function reading(state, to, min = 0, max = 300) {
  if (!state || ["unknown", "unavailable", ""].includes(state.state)) return null;
  const value = Number(state.state);
  const from = unit(state.attributes.unit_of_measurement);
  const celsius = convert(value, from, "C");
  if (celsius == null || celsius < min || celsius > max) return null;
  return convert(value, from, to);
}

function targetReading(state, to) {
  // HA reports Kelvin to one decimal place. A valid endpoint can round
  // half a tenth outside the range, e.g. 313.15 K becomes 313.1 K.
  if (state?.attributes?.unit_of_measurement === "K") {
    const kelvin = Number(state.state);
    if (kelvin < 313.1 || kelvin > 503.2) return null;
    return convert(Math.max(40, Math.min(230, kelvin - 273.15)), "C", to);
  }
  return reading(state, to, 40, 230);
}

function isVolcano(device) {
  return device.identifiers?.some(([domain]) => domain === DOMAIN);
}

function shutoffMinutes(state) {
  // The card edits and confirms whole minutes. Only number.set_value uses HA's chosen unit.
  const attrs = state.attributes;
  const factor = { "μs": 60000000, "µs": 60000000, ms: 60000, s: 60, min: 1, h: 1 / 60, d: 1 / 1440 }[attrs.unit_of_measurement];
  if (!Number.isFinite(factor)) return null;
  // HA can round fractional hours or days. Prefer the device's exact values.
  const values = attrs.native_unit_of_measurement === "min"
    ? [attrs.native_value, attrs.native_min_value, attrs.native_max_value, attrs.native_step]
    : [Number(state.state), attrs.min, attrs.max, attrs.step ?? factor].map(value => value / factor);
  if (!values.every(value => Number.isFinite(value) && Math.abs(value - Math.round(value)) < 1e-7)) return null;
  const [value, min, max, step] = values.map(Math.round);
  if (value < min || value > max || step <= 0 || (value - min) % step !== 0) return null;
  return { value, min, max, step, unit: "min", factor };
}

function standbyDelayText(value, unit) {
  if (unit === "min") return `${value} min`;
  const minutes = Math.floor(value / 60);
  const seconds = value % 60;
  if (!minutes) return `${seconds} s`;
  return seconds ? `${minutes} min ${seconds} s` : `${minutes} min`;
}

const STYLE = `
  :host { display:block; min-width:0; }
  ha-card { display:block; overflow:hidden; background:var(--card_background); border:1px solid var(--card_border);
    border-radius:16px; box-shadow:0 3px 12px color-mix(in srgb,var(--shadow) 13.333333%,transparent); }
  .panel { position:relative; width:100%; isolation:isolate; background:linear-gradient(160deg,var(--panel_top),var(--panel_bottom)); }
  svg.face { display:block; width:100%; height:auto; }
  .face, .adjuster { direction:ltr; }
  .key { fill:var(--button_background); stroke:var(--button_border); stroke-width:1.5; transition:fill .15s,stroke .15s; }
  .key.active { fill:var(--active_background); stroke:var(--active_border); }
  .key-label { fill:var(--button_text); font:700 17px Arial,sans-serif; letter-spacing:1px; text-anchor:middle; }
  .key-label.active { fill:var(--active_text); }
  .temperature { filter:drop-shadow(0 0 1px currentColor); }
  .current { color:var(--current_temperature); fill:var(--current_temperature); }
  .target { color:var(--target_temperature); fill:var(--target_temperature); }
  .heat-off .target { opacity:.65; }
  .unit { font:700 31px Arial,sans-serif; text-anchor:end; }
  .screen-icon { fill:none; stroke:var(--icons); stroke-width:3; stroke-linecap:round; stroke-linejoin:round; opacity:0; }
  .bluetooth-icon { stroke-linecap:square; stroke-linejoin:miter; }
  .power-icon { stroke-width:3.5; opacity:.35; }
  .air-icon { fill:var(--icons); stroke:none; }
  .screen-icon.active { opacity:1; filter:drop-shadow(0 0 1px color-mix(in srgb,var(--icon_glow) 40%,transparent)); }
  button { position:absolute; display:block; padding:0; margin:0; border:0; border-radius:8px;
    background:transparent; color:inherit; cursor:pointer; touch-action:manipulation; -webkit-tap-highlight-color:transparent; }
  button:hover:not(:disabled) { background:color-mix(in srgb,var(--hover) 7.058824%,transparent); }
  button:active:not(:disabled) { background:color-mix(in srgb,var(--pressed) 12.54902%,transparent); }
  button:focus-visible { outline:3px solid var(--focus); outline-offset:3px; background:color-mix(in srgb,var(--hover) 7.058824%,transparent); }
  button:disabled { cursor:default; }
  .decrease, .increase, .heat, .air { width:13.333333%; height:30.303030%; border-radius:10%; }
  .decrease, .heat { left:10.833333%; }
  .increase, .air { right:10.833333%; }
  .decrease, .increase { top:15.151515%; touch-action:none; user-select:none; -webkit-touch-callout:none; }
  .heat, .air { top:54.545455%; }
  .power { left:29%; top:32.575758%; width:8.666667%; height:16.666667%; }
  .target-edit { left:38%; top:54%; width:31%; height:32%; }
  .target-edit:hover:not(:disabled) { background:color-mix(in srgb,var(--hover) 4%,transparent); }
  dialog { box-sizing:border-box; width:min(340px,calc(100vw - 32px)); max-width:calc(100vw - 32px);
    padding:24px; border:1px solid var(--button_border); border-radius:16px; background:var(--card_background);
    color:var(--button_text); font:14px/1.5 system-ui,sans-serif; box-shadow:0 12px 40px #0007; }
  dialog::backdrop { background:#0008; }
  dialog label { display:block; margin-bottom:16px; font-size:16px; font-weight:600; }
  .temperature-entry { display:flex; align-items:center; gap:12px; }
  .temperature-entry input { min-width:0; width:100%; box-sizing:border-box; padding:10px 12px;
    border:1px solid var(--button_border); border-radius:8px; background:var(--button_background);
    color:var(--button_text); font:28px system-ui,sans-serif; }
  .temperature-entry input:focus-visible { outline:2px solid var(--focus); outline-offset:2px; }
  .temperature-entry-unit { font-size:24px; }
  .temperature-entry-range { color:var(--status_text); font-size:12px; }
  .temperature-entry-error { color:var(--status_error); overflow-wrap:anywhere; }
  .temperature-entry-error:empty { display:none; }
  .temperature-entry-actions { display:flex; justify-content:flex-end; gap:10px; margin-top:20px; }
  .temperature-entry-actions button { position:static; padding:10px 16px; background:var(--button_background); font:inherit; }
  .temperature-entry-actions button[type=submit] { background:var(--active_background); color:var(--active_text); }
  .extras-toggle { position:static; display:flex; align-items:center; justify-content:space-between;
    width:calc(100% - 40px); margin:0 20px 12px; padding:12px 14px; min-height:44px;
    color:var(--status_text); background:var(--status_background); font:13px/1.4 system-ui,sans-serif; text-align:left; gap:12px; }
  .extras-toggle span { overflow-wrap:anywhere; }
  .extras-toggle svg { width:16px; height:16px; flex-shrink:0; fill:none; stroke:currentColor; stroke-width:2; }
  .extras-toggle[aria-expanded=true] svg { transform:rotate(180deg); }
  .status { min-height:20px; margin:0; padding:8px 18px; font:12px/20px system-ui,sans-serif;
    white-space:normal; overflow-wrap:anywhere;
    text-align:center; color:var(--status_text); background:var(--status_background); }
  .status:empty { display:none; }
  .status.error { color:var(--status_error); }
  .retry-controls { position:static; width:100%; min-height:40px; border-radius:0;
    background:var(--status_background); color:var(--active_text); font:600 13px system-ui,sans-serif; }
  .stop-outputs { position:static; width:calc(100% - 32px); margin:0 16px 12px; min-height:44px;
    border:1px solid var(--active_border); font:600 14px/1.4 system-ui,sans-serif;
    color:var(--active_text); background:color-mix(in srgb,var(--active_background) 35%,transparent); }
  .stop-outputs:disabled { opacity:.5; }
  [hidden] { display:none !important; }
  .extras { container-type:inline-size; display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px;
    margin:0 20px 20px; padding:16px; border:1px solid color-mix(in srgb,var(--button_border) 12%,transparent);
    border-radius:14px; background:color-mix(in srgb,var(--status_background) 45%,var(--card_background));
    color:var(--button_text); font:13px/1.4 Arial,sans-serif; }
  .extra-row { min-width:0; }
  .brightness-row, .stop-row, .scripts-row, .presets-row, .standby-row, .pump-row, .diagnostics-row { grid-column:1/-1; }
  .setting-heading { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:4px; }
  .setting-label { display:flex; align-items:center; gap:7px; min-width:0; font-size:12px; font-weight:500; }
  .setting-icon { width:16px; height:16px; flex-shrink:0; fill:none; stroke:var(--status_text);
    stroke-width:1.6; stroke-linecap:round; stroke-linejoin:round; }
  .setting-value { color:var(--status_text); font-size:12px; font-variant-numeric:tabular-nums; }
  .slider-value { color:var(--active_text); font-size:13px; font-weight:600; }
  .setting-note { display:block; color:var(--status_text); font-size:11px; line-height:1.5; }
  .adjuster { display:flex; align-items:center; gap:12px; }
  .extras button { position:static; display:flex; align-items:center; justify-content:center; flex-shrink:0;
    height:40px; padding:0 12px; border:1px solid transparent; border-radius:9px;
    background:color-mix(in srgb,var(--button_border) 6%,transparent); color:var(--button_text); font:inherit; }
  .extras button:hover:not(:disabled) { background:color-mix(in srgb,var(--hover) 12%,var(--button_background)); }
  .extras button:active:not(:disabled) { background:color-mix(in srgb,var(--pressed) 18%,var(--button_background)); }
  .extras button:disabled, .extras input:disabled { opacity:.4; }
  .extras .adjuster button { width:36px; height:36px; padding:0; font-size:22px; }
  .extras input { accent-color:var(--active_border); min-width:0; }
  .extras input:focus-visible { outline:2px solid var(--focus); outline-offset:3px; }
  .extras input[type=range] { appearance:none; -webkit-appearance:none; flex:1; width:100%; height:36px;
    margin:0; padding:0; background:transparent; cursor:pointer; }
  .extras input[type=range]::-webkit-slider-runnable-track { height:4px; border-radius:4px;
    background:linear-gradient(to right,var(--active_border) var(--brightness-position,0%),
      color-mix(in srgb,var(--button_border) 20%,transparent) var(--brightness-position,0%)); }
  .extras input[type=range]::-webkit-slider-thumb { appearance:none; -webkit-appearance:none; width:14px;
    height:14px; margin-top:-5px; border:0; border-radius:50%; background:var(--active_border); }
  .extras input[type=range]::-moz-range-track { height:4px; border-radius:4px; background:color-mix(in srgb,var(--button_border) 20%,transparent); }
  .extras input[type=range]::-moz-range-progress { height:4px; border-radius:4px; background:var(--active_border); }
  .extras input[type=range]::-moz-range-thumb { width:14px; height:14px; border:0; border-radius:50%; background:var(--active_border); }
  .setting-tile { display:flex; flex-direction:column; justify-content:space-between; gap:12px; padding:12px;
    border-radius:10px; background:color-mix(in srgb,var(--button_border) 5%,transparent); }
  .extras:has(.shutoff-row[hidden]) .vibration-row, .extras:has(.vibration-row[hidden]) .shutoff-row { grid-column:1/-1; }
  .shutoff-controls, .vibration-controls { display:flex; align-items:center; gap:8px; min-height:30px; }
  .shutoff-value { appearance:textfield; -moz-appearance:textfield; width:3ch; box-sizing:border-box;
    padding:0; border:0; border-radius:3px; background:transparent; color:var(--button_text);
    font:500 24px/30px Arial,sans-serif; font-variant-numeric:tabular-nums; }
  .shutoff-value::-webkit-inner-spin-button, .shutoff-value::-webkit-outer-spin-button { -webkit-appearance:none; margin:0; }
  .shutoff-note, .vibration-note { margin-top:3px; }
  .extras button[role=switch] { position:relative; width:46px; height:28px; padding:0; border-radius:20px;
    background:color-mix(in srgb,var(--button_border) 23%,var(--button_background)); }
  .extras button[role=switch]::after { content:""; position:absolute; width:20px; height:20px; left:3px; top:3px;
    border-radius:50%; background:var(--button_text); transition:transform .15s; }
  .extras button[role=switch][aria-checked=true] { background:var(--active_border); }
  .extras button[role=switch][aria-checked=true]::after { transform:translateX(18px); }
  .vibration-state { color:var(--status_text); font-size:12px; }
  .standby-row { padding:12px; background:color-mix(in srgb,var(--button_border) 5%,transparent); border-radius:10px; }
  .standby-title, .pump-row .setting-label, .diagnostics-row .setting-label {
    display:flex; align-items:center; gap:8px; font-size:13px; font-weight:600; }
  .standby-title svg, .diagnostics-row svg { stroke:var(--active_text); }
  .pump-row svg { fill:var(--active_text); stroke:none; }
  .standby-row .slider { margin-top:10px; }
  .standby-status { display:flex; align-items:center; justify-content:space-between; gap:6px; flex-wrap:wrap;
    margin-top:8px; padding-top:10px; border-top:1px solid color-mix(in srgb,var(--button_border) 14%,transparent);
    color:var(--status_text); font-size:12px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
  .standby-status .error { color:var(--status_error); }
  .display-actions, .pump-controls { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .display-actions { margin-top:10px; }
  .display-actions button, .pump-controls button { flex:1 1 100px; height:auto; min-height:40px; padding:8px; }
  .display-note { margin-top:6px; }
  .pump-controls label { display:flex; align-items:center; gap:6px; }
  .pump-duration { width:5ch; padding:8px; border:1px solid color-mix(in srgb,var(--button_border) 35%,transparent);
    background:var(--status_background); color:var(--button_text); font:600 16px/1.25 Arial,sans-serif; border-radius:8px; }
  .pump-duration:invalid { border-color:var(--status_error); }
  .pump-note { margin-top:5px; }
  .diagnostics-row dl { display:grid; grid-template-columns:auto minmax(0,1fr); gap:6px 12px; margin:0;
    font-size:12px; font-variant-numeric:tabular-nums; }
  .diagnostics-row dt { color:var(--status_text); }
  .diagnostics-row dd { margin:0; text-align:end; overflow-wrap:anywhere; }
  @container(max-width:200px) { .diagnostics-row dl { grid-template-columns:minmax(0,1fr); }
    .diagnostics-row dd { text-align:start; } }
  .extras .stop-all { width:100%; gap:9px; font-weight:600; border-color:color-mix(in srgb,var(--active_border) 40%,transparent);
    color:var(--active_text); background:color-mix(in srgb,var(--active_background) 35%,transparent); }
  .stop-all svg { width:12px; height:12px; fill:currentColor; }
  .stop-row .setting-note { text-align:center; margin-top:7px; }
  .presets-row > .setting-label { margin-bottom:10px; }
  .preset-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(70px,1fr)); gap:8px; }
  .extras .temperature-preset { height:auto; min-height:44px; padding:10px 6px; flex-direction:column; gap:4px;
    border-color:color-mix(in srgb,var(--button_border) 10%,transparent); font-variant-numeric:tabular-nums; }
  .temperature-preset .preset-name { font-size:11px; overflow-wrap:anywhere; }
  .temperature-preset .preset-value { white-space:nowrap; font-weight:600; }
  .extras .temperature-preset[aria-pressed=true] { color:var(--active_text); background:var(--active_background); border-color:var(--active_border); }
  .script-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
  .scripts-row > .setting-label { margin-bottom:10px; }
  .extras .script-run { height:auto; min-height:60px; width:100%; justify-content:flex-start; gap:10px;
    padding:12px; text-align:left; border-color:color-mix(in srgb,var(--button_border) 10%,transparent); }
  .script-run svg { width:18px; height:18px; flex-shrink:0; fill:var(--active_text); }
  .script-copy { display:flex; flex-direction:column; min-width:0; gap:4px; }
  .script-name { font-size:13px; font-weight:600; overflow-wrap:anywhere; }
  .script-state { color:var(--status_text); font-size:11px; overflow-wrap:anywhere; }
  .extras .script-run.running { opacity:1; border-color:color-mix(in srgb,var(--active_border) 45%,transparent);
    background:color-mix(in srgb,var(--active_background) 35%,transparent); }
  .script-run.running .script-state { color:var(--active_text); }
  .script-run.running .script-state::before { content:""; display:inline-block; width:6px; height:6px;
    margin-right:6px; border-radius:50%; background:currentColor; }
  .script-run.failed .script-state { color:var(--status_error); }
  @container(max-width:300px) { .script-grid { grid-template-columns:1fr; } }
  @container(max-width:235px) { .setting-tile { grid-column:1/-1; } }
  @media(max-width:450px) { .extras { margin:0 12px 12px; padding:12px; gap:10px; }
    .extras-toggle { margin:0 12px 12px; width:calc(100% - 24px); } }
  .sr-only { position:absolute; width:1px; height:1px; padding:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
  .offline .temperature { opacity:.3; filter:none; }
  .offline .key { stroke:var(--offline_border); }
  .offline .key-label { fill:var(--offline_text); }
  @media (prefers-reduced-motion:reduce) { * { transition:none !important; } }
`;

function sliderMarkup(role, icon = "") {
  const label = SETTING_LABELS[role];
  const title = label[0].toUpperCase() + label.slice(1);
  return `<div class="slider">
    <div class="setting-heading">
      <label class="setting-label" for="${role}">${icon}${title}</label>
      <span class="${role}-value slider-value setting-value"></span>
    </div>
    <div class="adjuster">
      <button class="${role}-decrease" aria-label="Decrease ${label}">−</button>
      <input id="${role}" type="range" aria-label="${title}">
      <button class="${role}-increase" aria-label="Increase ${label}">+</button>
    </div>
  </div>`;
}

const MINI_STYLE = `
  :host { container-type:inline-size; display:block; color-scheme:dark }
  ha-card { border-radius:3.25cqw }
  .panel { box-sizing:border-box; padding:2.7cqw 3cqw; display:grid; gap:2.4cqw;
    background:linear-gradient(150deg,var(--panel_top),var(--panel_bottom)); }
  .strip,.trackrow { direction:ltr; display:flex; align-items:center; gap:1.8cqw; min-width:0; }
  .panel button { box-sizing:border-box; position:static; display:flex; align-items:center; justify-content:center;
    flex-flow:column; flex-shrink:0; gap:.8cqw; width:13.1cqw; height:13.1cqw; min-width:0;
    border:.27cqw solid var(--button_border); border-radius:1.55cqw; background:var(--button_background);
    color:var(--button_text); font:700 3.05cqw/1 Arial,sans-serif; letter-spacing:.04em; }
  .panel button:hover:not(:disabled) { box-shadow:inset 0 0 0 50cqw color-mix(in srgb,var(--hover) 7%,transparent); }
  .panel button:active:not(:disabled) { box-shadow:inset 0 0 0 50cqw color-mix(in srgb,var(--pressed) 16%,transparent); }
  .strip .power { color:var(--bluetooth_connected); }
  .panel.offline .power { color:var(--bluetooth_disconnected); border-color:var(--offline_border); }
  .panel.offline button:not(.power,.target-edit),.trackrow button:disabled { border-color:var(--offline_border);
    color:var(--offline_text); }
  .strip button[aria-pressed=true] { background:var(--active_background); color:var(--active_text);
    border-color:var(--active_border); }
  .strip > button > svg { width:4.9cqw; height:4.9cqw; stroke-width:2.45; stroke-linecap:round; stroke-linejoin:round;
    fill:none; stroke:currentColor; filter:drop-shadow(0 0 .16cqw color-mix(in srgb,var(--icon_glow) 38%,transparent)); }
  .strip .power svg { height:7.2cqw; width:7.2cqw; stroke-width:2.5; stroke-linecap:square; stroke-linejoin:miter; }
  .strip .air svg { fill:currentColor; stroke:none; }
  .strip.icononly .air svg,.strip.icononly .heat svg { width:6.6cqw; height:6.6cqw; }
  .lcd { flex:1; min-width:0; display:grid; grid-template-columns:1fr 1fr; align-items:stretch; box-sizing:border-box;
    background:linear-gradient(var(--screen_top),var(--screen_bottom)); border:.37cqw solid var(--screen_bezel);
    outline:.12cqw solid color-mix(in srgb,var(--screen_border) 48%,transparent); border-radius:.72cqw;
    min-height:13.5cqw; position:relative; }
  .lcd::after { content:""; position:absolute; top:13%; bottom:13%; left:50%; width:max(1px,.18cqw);
    background:var(--temperature_divider); }
  .lcd .data,.lcd .target-edit { display:flex; flex-direction:column; justify-content:center; align-items:center;
    gap:.65cqw; width:100%; height:100%; border:none; color:var(--temperature_labels); background:transparent;
    box-sizing:border-box; border-radius:0; }
  .lcd .target, .lcd .current { opacity:1; }
  .lcd g:is(.target,.current) { fill:currentColor; color:inherit; }
  .lcd .tag { font:700 2.35cqw/1 Arial,sans-serif; letter-spacing:.075em; }
  .lcd .number { display:flex; align-items:flex-start; justify-content:center; gap:.68cqw;
    font:700 3.55cqw/.96 Arial,sans-serif; letter-spacing:0; }
  .lcd .readout svg { display:block; fill:currentColor; height:7.38cqw; width:13.1cqw;
    filter:drop-shadow(0 0 .12cqw currentColor); }
  .lcd .readout { display:flex; align-items:center; height:7.38cqw; font:600 7.65cqw/.94 Arial,sans-serif;
    font-variant-numeric:tabular-nums; letter-spacing:-.035em; }
  .lcd .data .number { color:var(--current_temperature); }
  .lcd .target-edit .number { color:var(--target_temperature); }
  .dimming .target-edit .number { opacity:.58; }
  .offline .lcd .number { opacity:.48; }
  .trackrow { gap:2.4cqw; direction:ltr; }
  .trackrow.buttons-only button { flex:1; }
  .trackrow button { width:max(36px,8.15cqw); height:max(33px,7.3cqw); border-radius:1.28cqw;
    color:var(--button_symbols); font:500 max(25px,5.9cqw)/.9 Arial,sans-serif; }
  .trackrow svg { width:min(54%,5cqw); fill:none; stroke:currentColor; stroke-width:2.2; }
  .strip button:not(.power)[aria-pressed=false]:not(:disabled) svg { color:var(--icons); }
  .extras:not(:has(.vibration-row:not([hidden]))) .shutoff-row,.extras:not(:has(.shutoff-row:not([hidden]))) .vibration-row {
    grid-column:1/-1; display:flex; align-items:center; justify-content:space-between; gap:10px; }
  .mini-range { flex:1; box-sizing:border-box; margin:0; appearance:none; cursor:pointer; min-width:0; width:100%;
    height:max(33px,7.3cqw); background:transparent; touch-action:pan-y; --th:max(5px,1.28cqw); --sz:max(18px,4.1cqw);
    --progress:linear-gradient(to right,var(--slider_fill) var(--pct),var(--slider_track) var(--pct)); }
  .mini-range:disabled { opacity:.42; cursor:default; }
  .mini-range::-webkit-slider-runnable-track { background:var(--progress); height:var(--th); border-radius:20px; }
  .mini-range::-webkit-slider-thumb { appearance:none; width:var(--sz); height:var(--sz); border-radius:50%;
    border:.33cqw solid var(--slider_thumb_border); background:var(--slider_thumb);
    margin-top:calc((var(--th) - var(--sz))/2); }
  .mini-range::-moz-range-track { background:var(--progress); height:var(--th); border-radius:20px; }
  .mini-range::-moz-range-thumb { width:var(--sz); height:var(--sz); border:.33cqw solid var(--slider_thumb_border);
    border-radius:50%; background:var(--slider_thumb); }
  .mini-range:focus-visible { outline:2px solid var(--focus); outline-offset:1px; }
  .nametag { overflow-wrap:anywhere; font:600 max(13px,2.65cqw)/1.25 system-ui,sans-serif; color:var(--button_text);
    letter-spacing:-.02em; }
  .extras,.extras-toggle,.stop-outputs { margin:0 2.8cqw 2.6cqw; width:auto; box-sizing:border-box; }
  .extras-toggle,.stop-outputs { width:94.4cqw; }
  .extras { gap:10px; padding:13px; }
  @container (max-width:370px) {
    .panel { padding:3.15cqw 2.65cqw; }
    .strip { gap:1.5cqw; }
    .strip button:not(.target-edit) { width:13.15cqw; height:14.5cqw; font-size:3.15cqw; }
    .lcd { min-height:14.5cqw; }
    .lcd .tag { font-size:2.65cqw; }
    .extras { padding:10px; }
    .trackrow button { height:36px; }
  }
`;

const HYBRID_PANEL = `
    <div class="panel offline">
      <svg class="face" viewBox="0 0 600 264" aria-hidden="true">
        <defs>
          <linearGradient id="screen" x1="0" y1="0" x2="0" y2="1">
            <stop stop-color="var(--screen_top)"/><stop offset="1" stop-color="var(--screen_bottom)"/>
          </linearGradient>
        </defs>
        <rect x="173" y="27" width="254" height="210" rx="3" fill="var(--screen_bezel)" stroke="var(--screen_border)" stroke-opacity=".4"/>
        <rect x="175" y="29" width="250" height="206" rx="2" fill="url(#screen)"/>
        <g class="temperature current" transform="translate(237 48) scale(.93)"></g>
        <g class="temperature target" transform="translate(237 151) scale(.93)"></g>
        <text class="unit current" x="405" y="72">°C</text>
        <text class="unit target" x="405" y="175">°C</text>
        <g class="screen-icon bluetooth-icon" transform="translate(200 60)">
          <path d="M-7-8 8 7 0 14V-14L8-7-7 8"/>
        </g>
        <g class="screen-icon power-icon" transform="translate(200 108)">
          <path d="M-5-9A12 12 0 1 0 5-9M0-13V0"/>
        </g>
        <g class="screen-icon air-icon" transform="translate(200 154)">
          <path d="M-14-13H14L11-6H-11ZM-10-2H10L7 5H-7ZM-6 9H6L4 16H-4Z"/>
        </g>
        <g class="screen-icon heat-icon" transform="translate(200 204)">
          <path d="M0-15C2-8 11-5 11 3A11 11 0 0 1-11 3C-11-1-9-5-6-8L-4-2C0-5 1-10 0-15Z"/>
        </g>
        <rect class="key" x="65" y="40" width="80" height="80" rx="8"/>
        <path d="M89 80H121" fill="none" stroke="var(--button_symbols)" stroke-width="4" stroke-linecap="round"/>
        <rect class="key" x="455" y="40" width="80" height="80" rx="8"/>
        <path d="M479 80H511M495 64V96" fill="none" stroke="var(--button_symbols)" stroke-width="4" stroke-linecap="round"/>
        <rect class="key heat-key" x="65" y="144" width="80" height="80" rx="8"/>
        <rect class="key air-key" x="455" y="144" width="80" height="80" rx="8"/>
        <text class="key-label heat-label" x="105" y="190">HEAT</text>
        <text class="key-label air-label" x="495" y="190">AIR</text>
      </svg>
      <button class="decrease" aria-label="Decrease target temperature" title="Decrease target temperature (hold to repeat)"></button>
      <button class="increase" aria-label="Increase target temperature" title="Increase target temperature (hold to repeat)"></button>
      <button class="heat" aria-label="Toggle heat" aria-pressed="false" title="Toggle heat"></button>
      <button class="air" aria-label="Toggle air" aria-pressed="false" title="Toggle air"></button>
      <button class="power" aria-label="Connect Bluetooth" title="Connect Bluetooth"></button>
      <button class="target-edit" aria-label="Set target temperature" title="Tap to enter target temperature"></button>
      <span class="sr-only temperatures"></span>
    </div>`;

function miniReading(role, label) {
  return `<span class="tag">${label}</span>
    <span class="number">
      <span class="readout">
        <svg viewBox="-4 0 128 70" aria-hidden="true"><g class="${role}"></g></svg>
        <span class="plain" hidden></span>
      </span>
      <span class="t-unit"></span>
    </span>`;
}

const MINI_PANEL = `
  <div class="panel offline">
    <div class="nametag" hidden></div>
    <div class="strip">
      <button class="power" aria-label="Connect Bluetooth">
        <svg viewBox="-18 -18 36 36" aria-hidden="true"><path d="M-8-8 8 7 0 14V-14L8-7-8 8"/></svg>
      </button>
      <div class="lcd">
        <div class="data">${miniReading("current", "CURRENT")}</div>
        <button class="target-edit" title="Tap to enter target temperature" aria-label="Set target temperature">
          ${miniReading("target", "TARGET")}
        </button>
      </div>
      <button class="heat" aria-label="Toggle heat" aria-pressed="false" title="Toggle heat">
        <svg viewBox="-18 -18 36 36" aria-hidden="true"><path d="M0-15C2-8 11-5 11 3A11 11 0 0 1-11 3C-11-1-9-5-6-8L-4-2C0-5 1-10 0-15Z"/></svg>
        <span>HEAT</span>
      </button>
      <button class="air" aria-label="Toggle air" aria-pressed="false" title="Toggle air">
        <svg viewBox="-18 -18 36 36" aria-hidden="true"><path d="M-14-13H14L11-6H-11ZM-10-2H10L7 5H-7ZM-6 9H6L4 16H-4Z"/></svg>
        <span>AIR</span>
      </button>
    </div>
    <div class="trackrow">
      <button class="decrease" aria-label="Decrease target temperature" title="Decrease target temperature (hold to repeat)">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12H21"/></svg>
      </button>
      <input type="range" class="mini-range" step="1" aria-label="Target temperature">
      <button class="increase" aria-label="Increase target temperature" title="Increase target temperature (hold to repeat)">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12H21M12 3V21"/></svg>
      </button>
    </div>
    <span class="sr-only temperatures"></span>
  </div>`;

const CARD_CONTROLS = `
    <dialog class="temperature-dialog" aria-labelledby="temperature-entry-label">
      <form novalidate>
        <label id="temperature-entry-label" for="temperature-entry">Target temperature</label>
        <div class="temperature-entry"><input id="temperature-entry" type="number" inputmode="numeric" step="1" required aria-describedby="temperature-entry-range temperature-entry-error"><span class="temperature-entry-unit"></span></div>
        <p class="temperature-entry-range" id="temperature-entry-range"></p>
        <p class="temperature-entry-error" id="temperature-entry-error" role="alert"></p>
        <div class="temperature-entry-actions"><button type="button" class="temperature-cancel">Cancel</button><button type="submit">Set temperature</button></div>
      </form>
    </dialog>
    <button class="stop-outputs" type="button" hidden>Turn off heat and air</button>
    <button class="extras-toggle" type="button" aria-expanded="false" aria-controls="extra-controls" hidden><span>Extra controls</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button>
    <div class="extras" id="extra-controls" hidden>
      <div class="extra-row presets-row" hidden><span class="setting-label">Temperature presets</span><div class="preset-grid"></div><span class="presets-empty setting-note" hidden>No presets selected. Choose them in the card editor.</span></div>
      <div class="extra-row brightness-row" hidden>
        ${sliderMarkup("brightness", '<svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2V4M12 20V22M2 12H4M20 12H22M5 5L6.5 6.5M17.5 17.5L19 19M5 19L6.5 17.5M17.5 6.5L19 5"/></svg>')}
        <span class="setting-note" id="brightness-note" hidden>With Auto Standby on, changing this also sets the normal brightness.</span>
      </div>
      <div class="extra-row shutoff-row setting-tile" hidden>
        <label class="setting-label" for="shutoff"><svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="14" r="8"/><path d="M9 2H15M12 2V6M18 7L20 5M12 10V14L15 16"/></svg>Auto shutoff</label>
        <div><div class="shutoff-controls"><input id="shutoff" class="shutoff-value" type="number" aria-label="Auto shutoff in minutes"><span class="shutoff-unit setting-value">min</span></div><span class="shutoff-note setting-note" hidden>Unavailable</span></div>
      </div>
      <div class="extra-row vibration-row setting-tile" hidden>
        <span class="setting-label"><svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="4" width="8" height="16" rx="2"/><path d="M4 7L2 10 4 13 2 16M20 7L22 10 20 13 22 16"/></svg>Vibration</span>
        <div><div class="vibration-controls"><button class="vibration-toggle" role="switch" aria-label="Vibration" aria-checked="false"></button><span class="vibration-state">Off</span></div><span class="vibration-note setting-note" hidden></span></div>
      </div>
      <div class="extra-row standby-row" role="group" aria-labelledby="standby-title" hidden>
        <div class="setting-heading">
          <span class="standby-title" id="standby-title"><svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 13A9 9 0 0 1 11 3a9 9 0 1 0 10 10Z"/></svg>Auto Standby</span>
          <button class="standby-toggle" role="switch" aria-labelledby="standby-title" aria-describedby="standby-description" aria-checked="false"></button>
        </div>
        <span id="standby-description" class="setting-note">Dims the display after inactivity or when you disconnect. Auto shutoff stays unchanged.</span>
        ${STANDBY_SLIDERS.map(role => sliderMarkup(role)).join("")}
        <div class="standby-status"><span>Status</span><span class="standby-state"></span></div>
        <div class="display-actions">
          <button type="button" class="dim-now" aria-describedby="display-note">Dim now</button>
          <button type="button" class="wake-display" aria-describedby="display-note">Wake display</button>
        </div>
        <span id="display-note" class="display-note setting-note"></span>
      </div>
      <div class="extra-row pump-row setting-tile" hidden>
        <span class="setting-label"><svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 5h18l-1 4H4zM6 12h12l-1 3H7zM9 18h6l-1 3h-4z"/></svg>Timed air pump</span>
        <div>
          <div class="pump-controls">
            <label class="setting-value"><input class="pump-duration" type="number" required inputmode="numeric" aria-label="Pump duration in seconds" aria-describedby="pump-note">seconds</label>
            <button type="button" class="run-pump" aria-describedby="pump-note">Run pump</button>
            <button type="button" class="stop-pump" aria-describedby="pump-note" hidden>Stop pump</button>
          </div>
          <span id="pump-note" class="pump-note setting-note"></span>
        </div>
      </div>
      <div class="extra-row diagnostics-row setting-tile" hidden>
        <span class="setting-label"><svg class="setting-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 11-6 5V2l6 5L6 18"/></svg>Connection diagnostics</span>
        <dl>
          <dt>Retry count</dt><dd class="retry-count"></dd>
          <dt>Next retry</dt><dd class="next-retry"></dd>
          <dt>Last failure</dt><dd class="last-failure"></dd>
        </dl>
      </div>
      <div class="extra-row scripts-row" hidden>
        <span class="setting-label">Scripts</span>
        <div class="script-grid"></div>
        <span class="scripts-empty setting-note" hidden>No script buttons selected. Choose scripts in the card editor.</span>
      </div>
      <div class="extra-row stop-row" hidden>
        <button class="stop-all"><svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="2" width="12" height="12" rx="2"/></svg>Stop all</button>
        <span class="stop-note setting-note"></span>
      </div>
    </div>
    <p class="status" role="status" aria-live="polite"></p>
    <button class="retry-controls" type="button" hidden>Retry loading device controls</button>

`;

class VolcanoHybridCard extends HTMLElement {
  static mini = false;
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    const mini = this.constructor.mini;
    this.shadowRoot.innerHTML = `<style>${STYLE}${mini ? MINI_STYLE : ""}</style>
      <ha-card>${mini ? MINI_PANEL : HYBRID_PANEL}${CARD_CONTROLS}</ha-card>`;
    this._entities = {};
    this._generation = 0;
    this._startRevision = 0;
    this._runRevision = { heat: 0, air: 0 };
    this._outputRequests = new Map();
    this._stops = new Map();
    this._scriptRequests = new Map();
    this._scriptErrors = new Map();
    this._scriptNodes = new Map();
    this._presetNodes = new Map();
    this._sliderDrafts = {};
    this._stopRepeat = () => this._stopHold();
    this._visibilityChanged = () => {
      if (document.hidden) this._stopRepeat();
      this._renderStandbyStatus();
    };
    for (const action of ["decrease", "increase", "heat", "air", "power"]) {
      const button = this.shadowRoot.querySelector(`button.${action}`);
      if (action === "decrease" || action === "increase") {
        button.addEventListener("pointerdown", event => this._startHold(event, action));
        for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
          button.addEventListener(type, event => {
            if (event.pointerId === this._hold?.pointerId) this._stopHold();
          });
        }
        button.addEventListener("pointermove", event => {
          if (event.pointerId !== this._hold?.pointerId) return;
          const box = button.getBoundingClientRect();
          if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) this._stopHold();
        });
        button.addEventListener("contextmenu", event => event.preventDefault());
        // Space clicks on release. Enter can repeat while the key is held.
        button.addEventListener("keydown", event => {
          if (event.key !== " " && event.key !== "Enter") return;
          if (!event.repeat) this._temperatureKey = this._temperatureContext();
          if (!this._temperatureKey) event.preventDefault();
        });
        button.addEventListener("keyup", event => {
          if (event.key !== " " && event.key !== "Enter") return;
          if (!this._temperatureKey) event.preventDefault();
          this._temperatureKey = null;
        });
        button.addEventListener("blur", () => { this._temperatureKey = null; });
        // Pointer presses already ran on pointerdown. Keep keyboard and screen reader clicks.
        button.addEventListener("click", event => { if (event.detail === 0) this._adjustTemperature(action); });
      } else {
        const intent = () => {
          if (action === "power") return this._powerAction();
          return this._startIntent(this._state(action)?.state === "OFF", action);
        };
        this._bindPress(button, intent, () => this._action(action));
      }
    }
    this._bindExtraControls();
  }

  _startIntent(starting, role) {
    // A held stop belongs to the run that was active when the press began.
    return `${starting ? "start" : "stop"}:${this._startRevision}:${this._runRevision[role]}`;
  }

  _bindPress(button, intent, activate) {
    // A press belongs to the device and action shown when it started.
    const preset = button.matches(".temperature-preset");
    // A held preset stays enabled during a lookup solely to finish that press.
    const blocked = () => button.disabled || (preset && this._loading);
    const snapshot = () => ({ device: this._config?.device, connection: this._connection, intent: intent() });
    button.addEventListener("pointerdown", event => {
      // Disabled buttons can still get pointerdown, then click if re-enabled before release.
      if (event.button !== 0) return;
      this._pointerPress = blocked() ? null : { ...snapshot(), button, id: event.pointerId };
    });
    button.addEventListener("pointercancel", event => {
      if (this._pointerPress?.id === event.pointerId) this._pointerPress = null;
    });
    button.addEventListener("keydown", event => {
      if (event.key !== " " && event.key !== "Enter") return;
      if (event.defaultPrevented) return;
      if (event.repeat || blocked()) { event.preventDefault(); return; }
      if (event.key === " ") event.preventDefault();
      this._keyboardPress = { ...snapshot(), button, key: event.key };
    });
    button.addEventListener("keyup", event => {
      if (event.key !== " ") return;
      // After a cancelled touch Chromium can deliver both keys without a
      // click. Handle Space once on release through the same intent checks.
      event.preventDefault();
      const press = this._keyboardPress;
      if (press?.button === button && press.key === " ") button.click();
    });
    button.addEventListener("blur", () => {
      if (this._keyboardPress?.button !== button) return;
      this._keyboardPress = null;
      if (preset && this._loading) this._renderPresets();
    });
    button.addEventListener("click", event => {
      // A keyboard or assistive click can arrive while the pointer is still down.
      // Only pointer clicks require a matching press.
      const keyboard = this._keyboardPress?.button === button ? this._keyboardPress : null;
      const press = event.detail ? this._pointerPress : keyboard;
      if (event.detail) {
        if (press?.button !== button || (event.pointerId != null && event.pointerId !== press.id)) return;
        this._pointerPress = null;
      } else if (keyboard) this._keyboardPress = null;
      if (button.disabled || !button.isConnected || (!press && blocked())) return;
      if (press && (press.device !== this._config?.device || press.connection !== this._connection || press.intent !== intent())) return;
      this._timerRetry = "";
      activate();
    });
  }

  _bindExtraControls() {
    const root = this.shadowRoot;
    this._bindPress(root.querySelector(".target-edit"), () => this._unit(), () => this._openTemperatureEntry());
    const dialog = root.querySelector(".temperature-dialog");
    dialog.addEventListener("close", () => { if (!dialog.open) this._temperatureDraft = null; });
    dialog.querySelector("form").addEventListener("submit", event => { event.preventDefault(); this._submitTemperatureEntry(); });
    root.querySelector(".temperature-cancel").addEventListener("click", () => this._closeTemperatureEntry());
    root.querySelector(".extras-toggle").addEventListener("click", () => { this._extrasExpanded = !this._extrasExpanded; this._renderExtras(); });
    const shutoff = root.querySelector("#shutoff");
    for (const role of ["brightness", ...STANDBY_SLIDERS]) this._bindSlider(role);
    shutoff.addEventListener("input", () => {
      this._shutoffDraft = {
        role: "shutoff", rawValue: shutoff.value, entity: this._entities.shutoff, state: this._numberSetting("shutoff")?.value,
      };
    });
    shutoff.addEventListener("change", () => {
      const draft = this._shutoffDraft;
      if (!draft) return;
      this._shutoffDraft = null;
      // A user can finish the edit before HA confirms who owns the entity.
      if (this._loading) {
        this._queuedSetting = draft;
        this._render();
      } else this._setSetting("shutoff", draft.rawValue);
    });
    shutoff.addEventListener("blur", () => {
      if (this._shutoffDraft == null) return;
      this._shutoffDraft = null;
      this._renderExtras();
    });
    shutoff.addEventListener("keydown", event => {
      if (event.key === "Enter") shutoff.blur();
    });
    for (const [selector, role] of [[".vibration-toggle", "vibration"], [".standby-toggle", "auto_standby"]]) {
      this._bindPress(root.querySelector(selector), () => `${this._entities[role]}:${this._state(role)?.state}`,
        () => this._setSetting(role, this._state(role)?.state !== "on"));
    }
    for (const [selector, service] of [[".dim-now", "enter_standby"], [".wake-display", "wake_display"]]) {
      this._bindPress(root.querySelector(selector), () => this._startRevision, () => this._displayAction(service));
    }
    const seconds = root.querySelector(".pump-duration");
    Object.assign(seconds, PUMP_SECONDS);
    seconds.addEventListener("input", () => this._renderPump());
    seconds.addEventListener("keydown", event => { if (event.key === "Enter") seconds.blur(); });
    this._bindPress(root.querySelector(".run-pump"), () => `${this._startIntent(true, "air")}:${seconds.value}`, () => this._runPump());
    const stopPump = root.querySelector(".stop-pump");
    this._bindPress(stopPump, () => this._timedPump || this._startIntent(true, "air"), () => {
      if (!this.isConnected || !this._config.show_timed_pump || stopPump.hidden || stopPump.disabled) return;
      // Before the first ON report a toggle could start another run. Send OFF only.
      this._cancelSettings();
      this._commandToken = null;
      this._error = "";
      this._sendOutput("air", "pump_off", this._config.device, "OFF");
    });
    this._bindPress(root.querySelector(".stop-all"), () => this._config.stop_all_entities?.join(), () => this._stopAll());
    this._bindPress(root.querySelector(".stop-outputs"), () => "off", () => this._stopAll({ outputsOnly: true }));
    this._bindPress(root.querySelector(".retry-controls"), () => this._generation, () => {
      if (this._registryError && !this._actionBlocked("power")) this._resolve();
    });
  }

  _bindSlider(role) {
    const root = this.shadowRoot;
    const slider = root.getElementById(role);
    // Keep tracking a cancelled pointer until release. Its remaining input
    // events must not start a new draft on a re-enabled or rebound slider.
    let pointerId;
    const discard = () => {
      delete this._sliderDrafts[role];
      this._renderExtras();
    };
    slider.addEventListener("pointerdown", event => {
      if (!event.isPrimary || event.button !== 0) return;
      pointerId = event.pointerId;
      delete this._sliderDrafts[role];
      if (slider.disabled) return;
      root.querySelector("#shutoff").blur();
      if (!slider.disabled) this._sliderDrafts[role] = {
        initial: slider.value, unset: this._numberSetting(role)?.value === null,
      };
    });
    slider.addEventListener("pointerup", event => {
      if (event.pointerId !== pointerId || !event.isPrimary || event.button !== 0) return;
      pointerId = null;
      const drag = this._sliderDrafts[role];
      if (!drag || slider.disabled) { discard(); return; }
      // An unset slider already sits at the minimum, so selecting it fires no change.
      if (drag.unset && slider.value === slider.min && this._numberSetting(role)?.value === null) {
        delete this._sliderDrafts[role];
        this._setSetting(role, slider.min);
      } else if (drag.value == null || drag.value === drag.initial) discard();
    });
    slider.addEventListener("keydown", event => {
      // A disabled slider can miss pointerup when released outside its bounds.
      if (event.key.startsWith("Arrow") || ["Home", "End", "PageUp", "PageDown"].includes(event.key)) pointerId = null;
      if (event.key === "Home" && !event.repeat && this._numberSetting(role)?.value === null) {
        event.preventDefault();
        this._setSetting(role, slider.min);
      }
    });
    slider.addEventListener("pointercancel", event => {
      if (event.pointerId !== pointerId) return;
      pointerId = null;
      discard();
    });
    slider.addEventListener("input", () => {
      if (slider.disabled || (pointerId != null && !this._sliderDrafts[role])) { discard(); return; }
      // Keyboard and assistive input may have no preceding pointerdown.
      (this._sliderDrafts[role] ??= {}).value = slider.value;
      this._sliderValue(role, slider, slider.value);
    });
    slider.addEventListener("change", () => {
      const value = this._sliderDrafts[role]?.value;
      // Removing a focused slider can fire change before disconnectedCallback.
      if (pointerId != null || slider.disabled || value == null) { discard(); return; }
      delete this._sliderDrafts[role];
      this._setSetting(role, value);
    });
    for (const [key, delta] of [["decrease", -1], ["increase", 1]]) {
      this._bindPress(root.querySelector(`.${role}-${key}`), () => this._entities[role], () => {
        const setting = this._numberSetting(role);
        if (setting?.value != null) this._setSetting(role, setting.value + delta * setting.step);
      });
    }
  }

  static async getConfigElement() {
    // HA loads ha-form lazily through its built-in card editors.
    if (!customElements.get("ha-form")) {
      const helpers = await window.loadCardHelpers();
      const button = await helpers.createCardElement({ type: "button" });
      await button.constructor.getConfigElement();
    }
    return document.createElement(this.mini ? "volcano-mini-card-editor" : "volcano-hybrid-card-editor");
  }
  static getStubConfig(hass) {
    const device = Object.values(hass.devices || {}).find(isVolcano);
    return { device: device?.id || "" };
  }
  getCardSize() {
    if (this._config?.collapse_extras && !this._extrasExpanded) return 4;
    const scriptRows = this._config?.show_script_buttons ? Math.ceil(scriptButtons(this._config).filter(item => item.show).length / 2) : 0;
    const extras = Object.keys(EXTRA_OPTIONS).filter(key => this._config?.[key]).length;
    return 3 + extras + (this._config?.show_auto_standby ? 5 : 0) + Number(Boolean(this._config?.show_timed_pump))
      + Number(Boolean(this._config?.show_connection_diagnostics)) + Math.max(0, scriptRows - 1);
  }
  getGridOptions() { return { columns: 12, rows: "auto", min_columns: 6 }; }

  setConfig(config) {
    if (config.device != null && typeof config.device !== "string") throw new Error("Select one Volcano device.");
    const mini = this.constructor.mini;
    const nextConfig = cardConfig(config, mini);
    if (!this._config || this._config.device !== nextConfig.device || this._config.pump_duration !== nextConfig.pump_duration) {
      this.shadowRoot.querySelector(".pump-duration").value = nextConfig.pump_duration ?? DEFAULT_OPTIONS.pump_duration;
    }
    this._resetActions({ device: nextConfig.device ?? null });
    if (this._config?.device !== nextConfig.device) this._error = "";
    if (this._config?.device !== nextConfig.device || this._config?.collapse_extras !== nextConfig.collapse_extras) {
      this._extrasExpanded = !nextConfig.collapse_extras;
    }
    this._config = nextConfig;
    if (mini) this._layout = { ...MINI_DEFAULTS, ...nextConfig };
    for (const [key, [, , fallback]] of Object.entries(mini ? MINI_COLOURS : COLOURS)) {
      this.style.setProperty(`--${key}`, this._config.colors?.[key] || fallback);
    }
    this._entities = {};
    this._loading = false;
    this._registryError = "";
    this._resolve();
    this._render();
  }

  set hass(hass) {
    const changedConnection = this._connection !== hass.connection;
    this._connection = hass.connection;
    const changedRegistry = hass.entities && this._hass?.entities !== hass.entities;
    this._hass = hass;
    if (changedConnection) { this._resetActions(); this._entities = {}; this._unsubscribe(); }
    if (changedConnection || changedRegistry) this._resolve();
    if (this.isConnected) this._subscribe();
    this._render();
  }
  get hass() { return this._hass; }

  connectedCallback() {
    window.addEventListener("blur", this._stopRepeat);
    document.addEventListener("visibilitychange", this._visibilityChanged);
    this._subscribe();
    this._resolve();
  }
  disconnectedCallback() {
    clearTimeout(this._standbyTimer);
    this._standbyTimer = null;
    window.removeEventListener("blur", this._stopRepeat);
    document.removeEventListener("visibilitychange", this._visibilityChanged);
    this._unsubscribe();
    this._generation++;
    this._resetActions();
  }

  _subscribe() {
    if (!this._hass?.connection || this._subscription) return;
    const connection = this._hass.connection;
    const subscription = connection.subscribeEvents(() => this._resolve(), "entity_registry_updated");
    this._subscription = subscription;
    subscription.then(unsubscribe => {
      if (this._subscription !== subscription || !this.isConnected) unsubscribe();
      else this._unsubscribeRegistry = unsubscribe;
    }).catch(() => { if (this._subscription === subscription) this._subscription = null; });
  }

  _unsubscribe() {
    this._unsubscribeRegistry?.();
    this._unsubscribeRegistry = null;
    this._subscription = null;
  }

  async _resolve() {
    const generation = ++this._generation;
    if (!this._hass || !this._config?.device || !this.isConnected) return;
    // An old entity ID may already belong to a different device. Pause entity
    // writes synchronously, then combine registry events from the same update.
    if (!this._loading) {
      this._loading = true;
      this._render();
    }
    await Promise.resolve();
    if (generation !== this._generation) return;
    try {
      const registry = await this._hass.callWS({ type: "config/entity_registry/list" });
      if (generation !== this._generation) return;
      const entries = registry.filter(entry => entry.device_id === this._config.device && entry.platform === DOMAIN && !entry.disabled_by);
      const missing = [];
      const timer = this._entities.shutoff;
      const previous = this._entities;
      this._entities = Object.fromEntries(Object.entries({ ...ROLES, ...OPTIONAL_ROLES }).map(([role, [domain, key, label]]) => {
        const entity = entries.find(entry => entry.entity_id.startsWith(`${domain}.`) && entry.unique_id?.startsWith(`volcano_${key}_`));
        if (label && !entity) missing.push(label);
        return [role, entity?.entity_id];
      }));
      for (const role of Object.keys(this._sliderDrafts)) {
        if (previous[role] !== this._entities[role]) delete this._sliderDrafts[role];
      }
      if ((this._savingShutoff() || this._queuedSetting) && timer !== this._entities.shutoff) {
        this._resetActions();
        this._error = "Auto shutoff control changed. Check the settings and try again.";
      }
      this._missingControls = "";
      if (missing.length === Object.keys(ROLES).length) {
        this._missingControls = "No controls found. Select your Volcano Hybrid in the card editor and enable its entities on the device page.";
      } else if (missing.length) {
        const names = new Intl.ListFormat("en-GB").format(missing);
        this._missingControls = `Check that ${names} ${missing.length === 1 ? "is" : "are"} enabled on the Volcano’s device page.`;
      }
      this._registryError = "";
    } catch (error) {
      if (generation !== this._generation) return;
      this._registryError = `Could not load device controls (${error.message || "connection unavailable"}).` + this._connectionHint("retry");
    } finally {
      if (generation === this._generation) { this._loading = false; this._render(); }
    }
  }

  _state(role) { return this._hass?.states[this._entities[role]]; }
  _deviceUnit() { return displayUnit(this._state("current")?.attributes.device_temperature_unit) || displayUnit(this._state("target")?.attributes.device_temperature_unit); }
  _unit() {
    return this._deviceUnit() || displayUnit(this._state("target")?.attributes.temperature_unit_fallback)
      || displayUnit(this._state("current")?.attributes.temperature_unit_fallback);
  }
  _connected() { return this._state("connection")?.state === "CONNECTED"; }
  _connecting() {
    const connection = this._state("connection");
    return !this._connected() && (connection?.state === "CONNECTING" || connection?.attributes?.connection_requested === true);
  }
  _canToggle(role) {
    const state = this._state(role)?.state;
    // An unused HA button has state "unknown". Only a start needs the ON button.
    const start = this._state(`${role}On`);
    return state === "ON" || (state === "OFF" && Boolean(start) && start.state !== "unavailable");
  }
  _powerAction() {
    if (this._registryError) return "retry";
    return this._connected() || this._connecting() ? "disconnect" : "connect";
  }

  _connectionHint(action) {
    if (!this.constructor.mini) return ` Tap power to ${action}.`;
    return this._layout.show_bluetooth ? ` Tap Bluetooth to ${action}.` : "";
  }

  get _busy() { return Boolean(this._commandToken || this._outputRequests.size); }
  get _stopping() { return this._stops.get(this._config?.device); }

  _actionBlocked(action) {
    // An OFF or Disconnect targets the device directly. It can interrupt
    // settings, a registry refresh or a slow command on the other output.
    if (this._stopping || this._commandToken?.action) return true;
    if (action === "power") return (this._loading || this._busy) && this._powerAction() !== "disconnect";
    if (this._state(action)?.state === "ON") return this._outputRequests.get(action)?.expected === "OFF";
    if (action === "air" && this._timedPump) return true;
    return Boolean(this._loading || this._busy || this._pending || this._targetRequest);
  }

  _startHold(event, action) {
    const button = event.currentTarget;
    if (event.button !== 0 || !event.isPrimary || button.disabled || this._hold) return;
    const context = this._temperatureContext();
    if (!context) return;
    event.preventDefault();
    button.focus({ preventScroll: true });
    button.setPointerCapture(event.pointerId);
    this._lastTargetSend = null;
    const hold = this._hold = { button, pointerId: event.pointerId, started: performance.now(), context };
    const repeat = () => {
      if (this._hold !== hold) return;
      this._adjustTemperature(action);
      const elapsed = Math.max(0, performance.now() - hold.started - HOLD_DELAY);
      const acceleration = this._config.temperature_acceleration ?? DEFAULT_OPTIONS.temperature_acceleration;
      const interval = Math.max(60, HOLD_INTERVAL / (1 + elapsed / 2000 * acceleration / 100));
      if (this._hold === hold) hold.timer = setTimeout(repeat, interval);
    };
    this._adjustTemperature(action);
    if (this._hold === hold) hold.timer = setTimeout(repeat, HOLD_DELAY);
  }

  _stopHold() {
    const hold = this._hold;
    this._hold = null;
    if (!hold) return;
    clearTimeout(hold.timer);
    if (hold.button.hasPointerCapture(hold.pointerId)) hold.button.releasePointerCapture(hold.pointerId);
    clearTimeout(this._targetSendTimer);
    this._targetSendTimer = null;
    // Send the final selection as soon as the current write is confirmed.
    if (this._targetRequest) queueMicrotask(() => this._sendTemperature());
  }

  _cancelTemperature() {
    this._temperatureKey = null;
    this._stopHold();
    this._targetRequest = null;
    clearTimeout(this._targetSendTimer);
    this._targetSendTimer = null;
    if (this._pending?.role === "target") {
      clearTimeout(this._confirmationTimer);
      this._pending = null;
    }
  }

  _cancelSettings() {
    this._queuedSetting = null;
    this._cancelTemperature();
    clearTimeout(this._confirmationTimer);
    this._pending = null;
  }

  _clearOutputs({ keepTimer = false } = {}) {
    if (!keepTimer) this._timedPump = null;
    for (const request of this._outputRequests.values()) clearTimeout(request.timer);
    this._outputRequests.clear();
  }

  _resetActions({ device = this._config?.device, stopping = false } = {}) {
    this._startRevision++;
    this._pointerPress = null;
    this._keyboardPress = null;
    this._timerRetry = "";
    this._closeTemperatureEntry();
    this._scriptErrors.clear();
    this._sliderDrafts = {};
    this._shutoffDraft = null;
    // Until Stop all succeeds the timer can still be running and needs a way to stop it.
    if (stopping || device !== this._config?.device) this._clearOutputs({ keepTimer: stopping });
    this._cancelSettings();
    if (this._commandToken?.action === "power" && this._commandToken.device === device) return;
    this._commandToken = null;
  }

  _temperatureContext() {
    const state = this._state("target");
    const displayUnit = this._unit();
    const sourceUnit = unit(state?.attributes.unit_of_measurement);
    const { min, max } = state?.attributes || {};
    if (!this.isConnected || !this._connected() || !this._config?.device || this._registryError ||
        targetReading(state, displayUnit) == null || !Number.isFinite(min) || !Number.isFinite(max) || min > max) return null;
    return { device: this._config.device, entity: this._entities.target, displayUnit, sourceUnit, min, max };
  }

  _validTargetRequest(request) {
    const context = this._temperatureContext();
    return context && Object.entries(context).every(([key, value]) => request[key] === value);
  }

  // Leaving the timer field starts a save before the next control receives its click.
  _savingShutoff() {
    return this._commandToken?.role === "shutoff" || this._pending?.role === "shutoff";
  }

  _settingsBlocked({ allowRefresh = false } = {}) {
    return Boolean((this._loading && !allowRefresh) || this._registryError || this._stopping || this._queuedSetting || this._targetRequest ||
      (!this._savingShutoff() && (this._busy || this._pending)));
  }

  _temperatureBlocked({ allowRefresh = false } = {}) {
    return Boolean((this._loading && !allowRefresh) || this._stopping || this._queuedSetting || (!this._savingShutoff() &&
      ((this._busy && this._commandToken?.role !== "target") || (this._pending && this._pending.role !== "target"))));
  }

  _temperatureLimits(context) {
    return {
      min: Math.ceil(Math.max(convert(context.min, context.sourceUnit, context.displayUnit), convert(40, "C", context.displayUnit))),
      max: Math.floor(Math.min(convert(context.max, context.sourceUnit, context.displayUnit), convert(230, "C", context.displayUnit))),
    };
  }

  _setTarget(value, options) {
    const context = this._temperatureContext();
    if (!context || this._temperatureBlocked(options)) return false;
    const { min, max } = this._temperatureLimits(context);
    if (!Number.isInteger(value) || value < min || value > max) return false;
    // A timer save, a lookup or the hold rate limit can delay the first write.
    // Keep its original reading until dispatch, even after the lookup finishes.
    this._targetRequest ||= { ...context, original: Number(this._state("target").state) };
    this._targetRequest.value = value;
    if (this._loading) this._targetRequest.refreshUntil = performance.now() + 5000;
    this._error = "";
    this._render();
    return true;
  }

  _adjustTemperature(action) {
    const context = this._temperatureContext();
    if (!context || this._temperatureBlocked()) return;
    const target = this._targetRequest?.value ?? Math.round(targetReading(this._state("target"), context.displayUnit));
    const { min, max } = this._temperatureLimits(context);
    const value = Math.max(min, Math.min(max, target + (action === "increase" ? 1 : -1)));
    if (value !== target) this._setTarget(value);
  }

  _openTemperatureEntry() {
    const context = this._temperatureContext();
    if (!context || this._temperatureBlocked()) return;
    this._stopHold();
    this._temperatureDraft = context;
    const root = this.shadowRoot, { min, max } = this._temperatureLimits(context);
    const input = root.querySelector("#temperature-entry");
    Object.assign(input, { min, max, value: this._targetRequest?.value ?? Math.round(targetReading(this._state("target"), context.displayUnit)) });
    root.querySelector(".temperature-entry-unit").textContent = `°${context.displayUnit}`;
    root.querySelector(".temperature-entry-range").textContent = `${min}–${max} °${context.displayUnit} · whole degrees`;
    root.querySelector(".temperature-entry-error").textContent = "";
    root.querySelector(".temperature-dialog").showModal();
    input.focus(); input.select();
  }

  _closeTemperatureEntry() {
    this._temperatureDraft = null;
    const dialog = this.shadowRoot.querySelector(".temperature-dialog");
    if (dialog.open) dialog.close();
  }

  _submitTemperatureEntry() {
    const draft = this._temperatureDraft;
    if (!draft || !this._validTargetRequest(draft)) { this._closeTemperatureEntry(); return; }
    const input = this.shadowRoot.querySelector("#temperature-entry");
    const value = Number(input.value), { min, max } = this._temperatureLimits(draft);
    if (input.value.trim() === "" || !Number.isInteger(value) || value < min || value > max) {
      this.shadowRoot.querySelector(".temperature-entry-error").textContent = `Enter a whole number from ${min} to ${max} °${draft.displayUnit}.`;
      input.focus(); return;
    }
    if (this._setTarget(value)) this._closeTemperatureEntry();
  }

  _settingFailed(role, message) {
    this._timerRetry = "";
    const next = this._queuedSetting;
    this._cancelSettings();
    // Only a local preference can proceed after a failed timer save.
    // It still needs to pass the same registry and state checks as any other edit.
    if (role === "shutoff" && isStandbySetting(next?.role)) {
      this._queuedSetting = { ...next, previousError: message };
    }
    this._error = message;
    this._render();
  }

  _settingMatches({ role, entity, expected }) {
    if (this._registryError || this._entities[role] !== entity) return false;
    const value = role === "shutoff" ? this._numberSetting(role)?.value : this._state(role)?.state;
    if (typeof expected !== "number") return value === expected;
    const tolerance = role === "target" ? 0.11 : Math.min(0.11, (this._numberSetting(role)?.step ?? 0) / 2);
    return value != null && value !== "" && Math.abs(Number(value) - expected) < tolerance;
  }

  _waitForConfirmation(confirmation) {
    if (confirmation.confirmed) return;
    clearTimeout(this._confirmationTimer);
    this._pending = confirmation;
    this._confirmationTimer = setTimeout(() => {
      if (this._pending !== confirmation) return;
      this._settingFailed(confirmation.role, "No status confirmation yet. Check the device before trying again.");
    }, 5000);
  }

  _targetSuperseded(request) {
    return (request.original != null && Number(this._state("target")?.state) !== request.original) ||
      (request.refreshUntil != null && performance.now() >= request.refreshUntil);
  }

  async _sendTemperature() {
    const request = this._targetRequest;
    if (!request || this._loading || this._stopping || this._busy || this._pending || !this._validTargetRequest(request)) return;
    if (this._targetSuperseded(request)) {
      this._cancelTemperature();
      this._render();
      return;
    }
    if (Math.round(targetReading(this._state("target"), request.displayUnit)) === request.value) {
      this._targetRequest = null;
      this._render();
      return;
    }
    // Limit Bluetooth writes during a hold, but send taps and the final value immediately.
    const delay = this._hold && this._lastTargetSend != null
      ? HOLD_SEND_INTERVAL - (performance.now() - this._lastTargetSend) : 0;
    if (delay > 0) {
      this._targetSendTimer ??= setTimeout(() => {
        this._targetSendTimer = null;
        this._sendTemperature();
      }, delay);
      return;
    }
    clearTimeout(this._targetSendTimer);
    this._targetSendTimer = null;
    this._lastTargetSend = performance.now();
    const converted = convert(request.value, request.displayUnit, request.sourceUnit);
    const value = Math.max(request.min, Math.min(request.max, Number(converted.toFixed(4))));
    // From here the card's own readback may arrive while more taps are queued.
    delete request.original;
    delete request.refreshUntil;
    const token = this._commandToken = {
      role: "target", entity: request.entity, expected: value, displayValue: request.value,
    };
    this._busyMessage = "Sending…";
    this._render();
    try {
      await this._hass.callService("number", "set_value", { entity_id: request.entity, value });
      if (this._commandToken !== token || this._targetRequest !== request || !this._validTargetRequest(request)) return;
      this._waitForConfirmation(token);
    } catch (error) {
      // HA can publish an unknown target and clear the draft before rejecting the call.
      if (this._commandToken === token && this._entities.target === request.entity && this._config.device === request.device) {
        this._cancelTemperature();
        this._error = error.message || "Command failed. Check the Bluetooth connection.";
      }
    } finally {
      if (this._commandToken === token) {
        this._commandToken = null;
        this._render();
      }
    }
  }

  _observeStop(request, roles) {
    // Another controller can restart an output before HA replies. Keep watching
    // the same sensors through a lookup, but discard evidence if an ID changes.
    if (this._registryError) return;
    const off = [];
    for (const role of roles) {
      const id = this._entities[role] ?? (this._loading && request.reports[role]?.id);
      if (!id) continue;
      if (request.reports[role]?.id !== id) request.reports[role] = { id };
      const report = request.reports[role];
      const state = this._hass?.states[id]?.state;
      if (state === "ON") report.wasOn = true;
      if (state === "OFF") off.push(report);
    }
    // An unchanged OFF at the start of the request proves nothing by itself.
    if (off.some(report => report.wasOn)) {
      for (const report of off) report.stopped = true;
    }
  }

  _reconnected(request) {
    // A lookup can briefly hide every entity. Only an explicit Bluetooth state
    // change ends a session, and a stop sent while connecting covers its first one.
    if (this._registryError || (request.link !== "CONNECTED" && request.link !== "CONNECTING")) return false;
    const id = this._entities.connection ?? (this._loading && request.connection);
    const status = this._hass?.states[id]?.state;
    if (status === "CONNECTED") {
      request.link = status;
      return request.lostLink && !this._loading;
    }
    if (status === "DISCONNECTED" || (status === "CONNECTING" && request.link === "CONNECTED")) {
      request.lostLink = true;
    }
    return false;
  }

  _renderFace({ connected, displayUnit }) {
    const root = this.shadowRoot;
    root.querySelectorAll(".unit").forEach(element => { element.textContent = displayUnit ? `°${displayUnit}` : ""; });
    root.querySelector(".power-icon").classList.toggle("active", connected);
    root.querySelector(".bluetooth-icon").classList.toggle("active", connected);
    for (const role of ["heat", "air"]) {
      const active = connected && this._state(role)?.state === "ON";
      root.querySelector(`.${role}-key`).classList.toggle("active", active);
      root.querySelector(`.${role}-label`).classList.toggle("active", active);
      root.querySelector(`.${role}-icon`).classList.toggle("active", active);
    }
  }

  _render() {
    if (!this._config) return;
    const connected = this._connected();
    if (this._commandToken?.display && this._reconnected(this._commandToken)) this._commandToken = null;
    if (this._timedPump) {
      this._observeStop(this._timedPump, ["air"]);
      if (this._timedPump.reports.air?.stopped || this._reconnected(this._timedPump)) this._timedPump = null;
    }
    const stop = this._stopping;
    if (stop) this._observeStop(stop, ["heat", "air"]);
    // The backend verified both outputs. Disconnected sensors can go unavailable before the reply.
    const stopped = !this._loading && stop?.confirming && ["heat", "air"].every(role => {
      const state = this._state(role)?.state;
      return state == null || state === "OFF" || state === "unavailable" || stop.reports[role]?.stopped;
    });
    if (stopped || (stop && this._reconnected(stop))) {
      clearTimeout(stop.timer);
      this._stops.delete(stop.device);
    }
    for (const [role, request] of this._outputRequests) {
      if (request.expected === "OFF") this._observeStop(request, [role]);
      const finished = request.timer != null && !this._loading &&
        (!connected || this._state(role)?.state === request.expected || request.reports[role]?.stopped);
      if (finished || this._reconnected(request)) {
        clearTimeout(request.timer);
        this._outputRequests.delete(role);
      }
    }
    if (this._wasConnected && !connected) {
      this._startRevision++;
      this._timerRetry = "";
    }
    this._wasConnected = connected;
    const displayUnit = this._unit();
    if (this._temperatureDraft && !this._validTargetRequest(this._temperatureDraft)) {
      this._closeTemperatureEntry();
      this._error = "Temperature settings or connection changed. Tap the target to enter it again.";
    }
    const current = connected ? reading(this._state("current"), displayUnit) : null;
    if (this._targetRequest && this._targetSuperseded(this._targetRequest)) this._cancelTemperature();
    // A fast confirmation clears the request while the button is still held.
    const activeTarget = this._hold?.context ?? this._targetRequest;
    if (this._temperatureKey && !this._validTargetRequest(this._temperatureKey)) this._temperatureKey = null;
    if (activeTarget && !this._validTargetRequest(activeTarget)) this._cancelTemperature();
    // HA can publish the write and a later panel edit before the service replies.
    // Retire only the preview we sent. A newer tap or hold still needs its write.
    const setting = this._pending ?? this._commandToken;
    if (setting?.role && !setting.confirmed && this._settingMatches(setting)) {
      setting.confirmed = true;
      if (setting.role === "target" && this._targetRequest?.value === setting.displayValue) {
        this._targetRequest = null;
      }
    }
    const target = connected ? this._targetRequest?.value ?? targetReading(this._state("target"), displayUnit) : null;
    const next = this._queuedSetting;
    if (next && ((!connected && !isStandbySetting(next.role)) || this._registryError || this._entities[next.role] !== next.entity ||
        (next.role === "shutoff" ? this._numberSetting("shutoff")?.value : this._state(next.role)?.state) !== next.state)) {
      this._queuedSetting = null;
    }
    // Local preferences can still follow a timer save when BLE drops before readback.
    const lostDevice = this._pending && !connected && !isStandbySetting(this._pending.role) && this.isConnected;
    if (!this._loading && (this._pending?.confirmed || lostDevice)) {
      clearTimeout(this._confirmationTimer);
      this._pending = null;
    }
    const followUp = !this._loading && !this._savingShutoff() && this._queuedSetting;
    if (followUp) this._queuedSetting = null;
    const root = this.shadowRoot;
    root.querySelector(".panel").classList.toggle("offline", !connected);
    root.querySelector(".panel").classList.toggle("heat-off", connected && this._state("heat")?.state === "OFF");
    const context = this._temperatureContext();
    const limits = context && this._temperatureLimits(context);
    const blocked = !limits || this._temperatureBlocked();
    const preview = this._renderFace({ current, target, displayUnit, connected, limits, blocked });
    const shownTarget = preview ?? target;
    renderDigits(root.querySelector("g.current"), current);
    renderDigits(root.querySelector("g.target"), shownTarget);
    root.querySelector(".temperatures").textContent = `Current temperature: ${current == null ? "unavailable" : Math.round(current)}. Target temperature: ${shownTarget == null ? "unavailable" : Math.round(shownTarget)}${displayUnit ? ` degrees ${displayUnit === "C" ? "Celsius" : "Fahrenheit"}` : ". Device temperature unit unavailable"}.`;
    for (const role of ["heat", "air"]) {
      const active = connected && this._state(role)?.state === "ON";
      const button = root.querySelector(`button.${role}`);
      // A physical button or another dashboard may have stopped this output
      // since pointerdown, even if it is OFF again when the press ends.
      if (!active && button.getAttribute("aria-pressed") === "true") this._runRevision[role]++;
      button.setAttribute("aria-pressed", String(active));
      button.disabled = !connected || !this._canToggle(role) || Boolean(this._registryError) || this._actionBlocked(role);
    }
    root.querySelector(".target-edit").disabled = blocked;
    root.querySelector(".decrease").disabled = blocked || Math.round(target) <= limits.min;
    root.querySelector(".increase").disabled = blocked || Math.round(target) >= limits.max;
    if (this._hold?.button.disabled) this._stopHold();
    const power = root.querySelector("button.power");
    const connecting = this._connecting();
    const disconnectLabel = this._state("auto_standby")?.state === "on"
      ? "Turn off heat and air, dim the display, then disconnect Bluetooth"
      : "Turn off heat and air, then disconnect Bluetooth";
    const powerLabel = this._registryError ? "Retry loading device controls"
      : connected ? disconnectLabel : connecting ? "Cancel Bluetooth connection" : "Connect Bluetooth";
    power.setAttribute("aria-label", powerLabel);
    power.title = powerLabel;
    power.disabled = !this._config.device || this._actionBlocked("power") || (!this._entities.connection && !this._registryError);
    const retry = root.querySelector(".retry-controls");
    retry.hidden = !this._registryError || !this.constructor.mini || this._layout.show_bluetooth;
    retry.disabled = power.disabled;
    let status = "";
    if (!this._config.device) status = "Select your Volcano device in the card editor.";
    else if (this._stopping) status = this._stopping.confirming ? "Waiting for heat and air status…" : "Stopping…";
    else if (this._error || this._registryError) status = [this._error, this._registryError].filter(Boolean).join(" ");
    else if (this._targetRequest) status = `Setting target to ${this._targetRequest.value} °${this._targetRequest.displayUnit}…`;
    else if (this._commandToken) status = this._busyMessage;
    else if (this._outputRequests.size) {
      const outputs = [...this._outputRequests.values()];
      status = outputs.some(request => request.timer == null) ? "Sending…"
        : `Waiting for ${outputs.map(request => request.role).join(" and ")} status…`;
    }
    else if (this._pending) status = `Waiting for ${this._pending.role === "target" ? "target temperature" : SETTING_LABELS[this._pending.role] || this._pending.role} status…`;
    else if (this._loading) status = "Finding device controls…";
    else if (connecting) status = "Connecting…" + this._connectionHint("cancel");
    else if (!connected && this._entities.connection) status = [this.constructor.mini ? "Bluetooth disconnected." + this._connectionHint("connect") : "Bluetooth disconnected · Tap power to connect", this._missingControls].filter(Boolean).join(" · ");
    else if (this._missingControls) status = this._missingControls;
    else if (this._timerRetry) status = `Auto shutoff saved. Tap ${this._timerRetry} again.`;
    else if (!displayUnit) status = "Device temperature unit unavailable. Reconnect the Volcano to read its setting.";
    else if (!this._deviceUnit()) status = "Using °C until the Volcano reports its unit.";
    const statusElement = root.querySelector(".status");
    if (this.constructor.mini) {
      const warning = !this._config.device || this._timerRetry || this._error ||
        this._registryError || this._missingControls || (connected && !this._deviceUnit());
      statusElement.hidden = !this._layout.show_status && !warning;
    }
    statusElement.textContent = status;
    statusElement.classList.toggle("error", Boolean(this._error || this._registryError));
    this._renderExtras();
    if (followUp && this.isConnected) this._setSetting(followUp.role, followUp.rawValue, followUp.previousError);
    if (this._targetRequest && !this._loading && !this._busy && !this._pending) queueMicrotask(() => this._sendTemperature());
  }

  _numberSetting(role) {
    const state = this._state(role);
    if (!state || (!this._connected() && !isStandbySetting(role))) return null;
    // Before the first connection the user may choose an active level explicitly.
    const unset = role === "active_brightness" && state.state === "unknown";
    if (!unset && ["", "unknown", "unavailable"].includes(state.state)) return null;
    if (role === "shutoff") return shutoffMinutes(state);
    const { unit_of_measurement = "" } = state.attributes;
    let { min, max, step = 1 } = state.attributes;
    let value = Number(state.state);
    if (![min, max, step].every(Number.isFinite) || min > max || step <= 0) return null;
    if (unset) return { value: null, min, max, step, unit: unit_of_measurement };
    if (role === "standby_brightness") {
      // The normal level and the dimmed slider's limit can arrive in different HA updates.
      const normal = this._numberSetting("active_brightness")?.value;
      if (normal != null) max = Math.min(max, normal);
      value = Math.min(value, max);
    }
    if (!Number.isFinite(value) || value < min || value > max) return null;
    return { value, min, max, step, unit: unit_of_measurement };
  }

  _sliderValue(role, slider, value, unavailable = false) {
    const text = unavailable ? "Unavailable" : value == null ? "Not set" :
      role === "standby_delay" ? standbyDelayText(value, this._state(role)?.attributes.unit_of_measurement) : `${value}%`;
    this.shadowRoot.querySelector(`.${role}-value`).textContent = text;
    slider.setAttribute("aria-valuetext", text);
    const min = Number(slider.min), max = Number(slider.max);
    const percent = max > min ? Math.max(0, Math.min(100, (Number(slider.value) - min) / (max - min) * 100)) : 0;
    slider.style.setProperty("--brightness-position", `${percent}%`);
  }

  _renderSlider(role, busy) {
    const root = this.shadowRoot;
    const slider = root.getElementById(role);
    const setting = this._numberSetting(role);
    if (!setting || busy || setting.min === setting.max || Number(slider.min) !== setting.min ||
        Number(slider.max) !== setting.max || Number(slider.step) !== setting.step) delete this._sliderDrafts[role];
    const value = this._sliderDrafts[role]?.value ?? setting?.value;
    if (setting) {
      Object.assign(slider, { min: setting.min, max: setting.max, step: setting.step, value: value ?? setting.min });
    } else slider.value = slider.min || "0";
    this._sliderValue(role, slider, value, !setting);
    slider.disabled = busy || !setting || setting.min === setting.max;
    root.querySelector(`.${role}-decrease`).disabled = busy || value == null || value <= setting.min;
    root.querySelector(`.${role}-increase`).disabled = busy || value == null || value >= setting.max;
  }

  _renderStandbyStatus() {
    clearTimeout(this._standbyTimer);
    this._standbyTimer = null;
    if (!this.isConnected || !this._config?.show_auto_standby || document.hidden ||
        (this._config.collapse_extras && !this._extrasExpanded)) return;
    const state = this._state("standby_status");
    const error = state?.attributes.error;
    const output = this.shadowRoot.querySelector(".standby-state");
    const enabled = this._state("auto_standby")?.state;
    let status = "Unavailable";
    if (enabled === "off") status = "Disabled";
    else if (enabled === "on" && ["DISCONNECTED", "CONNECTING"].includes(this._state("connection")?.state)) status = "Bluetooth disconnected";
    else if (enabled === "on" && ["Active", "Idle", "Standby"].includes(state?.state)) {
      status = state.state;
      // HA owns the deadline. Expiry alone doesn't confirm the display has dimmed.
      const remaining = Date.parse(state.attributes.standby_at) - Date.now();
      if (!error && status === "Idle" && remaining > 0) {
        const seconds = Math.ceil(remaining / 1000);
        status = `Standby in ${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
        this._standbyTimer = setTimeout(() => this._renderStandbyStatus(), remaining % 1000 || 1000);
      }
    }
    output.classList.toggle("error", Boolean(error));
    output.textContent = error || status;
  }

  _displayBlock(dim) {
    if (!this.isConnected || !this._config.show_auto_standby || this._settingsBlocked() || this._savingShutoff()) return "Busy";
    if (this._state("auto_standby")?.state !== "on") return "Turn on Auto Standby to use these buttons.";
    if (!this._connected()) return "Connect to change the display.";
    if (this._state("active_brightness")?.state === "unknown") return "Set a normal display brightness first.";
    if (dim && (this._timedPump || this._state("heat")?.state !== "OFF" || this._state("air")?.state !== "OFF")) {
      return "Heat and air must both be off to dim.";
    }
    return "";
  }

  _renderDisplayActions() {
    if (!this._config.show_auto_standby) return;
    const root = this.shadowRoot;
    const reason = this._displayBlock(true);
    root.querySelector(".dim-now").disabled = Boolean(reason);
    root.querySelector(".wake-display").disabled = Boolean(this._displayBlock(false));
    const note = root.querySelector(".display-note");
    note.hidden = !reason || reason === "Busy";
    note.textContent = reason;
  }

  async _displayAction(service) {
    const dim = service === "enter_standby";
    if (this._displayBlock(dim)) return;
    const token = this._commandToken = { display: true, connection: this._entities.connection, link: "CONNECTED" };
    this._busyMessage = dim ? "Dimming display…" : "Waking display…";
    this._error = "";
    this._render();
    try {
      await this._hass.callService(DOMAIN, service, { device_id: this._config.device });
    } catch (error) {
      if (this._commandToken === token) this._error = error.message || "Could not change the display.";
    } finally {
      if (this._commandToken === token) {
        this._commandToken = null;
        this._render();
      }
    }
  }

  _pumpBlock(seconds) {
    if (!this._connected()) return "Connect to run the pump.";
    if (this._timedPump) {
      if (this._state("air")?.state !== "ON") return "Waiting for air pump status…";
      return "Timed pump running.";
    }
    if (this._state("air")?.state === "ON") return "The pump is already on.";
    if (this._state("air")?.state !== "OFF") return "Waiting for air pump status…";
    const off = this._state("airOff");
    if (!this._canToggle("air") || !off || off.state === "unavailable") return "Enable both pump buttons on the device page.";
    if (!validPumpDuration(seconds)) return `Enter ${PUMP_SECONDS.min}–${PUMP_SECONDS.max} whole seconds.`;
    return "";
  }

  _renderPump() {
    const root = this.shadowRoot;
    root.querySelector(".pump-row").hidden = !this._config.show_timed_pump;
    if (!this._config.show_timed_pump) return;
    const input = root.querySelector(".pump-duration");
    const button = root.querySelector(".run-pump");
    const stop = root.querySelector(".stop-pump");
    // Keep the same pump-only stop through the first ON report and any sensor outage.
    const hiddenAir = this._layout?.show_air === false && this._state("air")?.state === "ON";
    stop.hidden = this._timedPump ? Boolean(this._timedPump.lostLink) : !this._connected() || !hiddenAir;
    stop.disabled = Boolean(this._stopping || this._commandToken?.action || this._outputRequests.get("air")?.expected === "OFF");
    button.hidden = !stop.hidden;
    const note = root.querySelector(".pump-note");
    const reason = this._pumpBlock(input.valueAsNumber);
    input.disabled = Boolean(this._timedPump);
    button.disabled = Boolean(reason || this._registryError || this._actionBlocked("air"));
    note.textContent = reason;
    note.hidden = !reason;
  }

  async _runPump() {
    const seconds = this.shadowRoot.querySelector(".pump-duration").valueAsNumber;
    if (!this.isConnected || !this._config.show_timed_pump || this._registryError || this._actionBlocked("air") || this._pumpBlock(seconds)) return;
    // HA owns the timer. Keep the request separate so AIR, Power and Stop all
    // can interrupt the run even while the service is waiting to switch off.
    const token = this._timedPump = { connection: this._entities.connection, link: "CONNECTED", reports: {} };
    this._error = "";
    this._render();
    try {
      await this._hass.callService(DOMAIN, "run_pump", { device_id: this._config.device, seconds });
    } catch (error) {
      if (this._timedPump === token && !this._stopping) this._error = error.message || "Timed pump failed. Check the device.";
    } finally {
      if (this._timedPump === token) {
        this._timedPump = null;
        this._render();
      }
    }
  }

  _renderDiagnostics() {
    const root = this.shadowRoot;
    root.querySelector(".diagnostics-row").hidden = !this._config.show_connection_diagnostics;
    if (!this._config.show_connection_diagnostics) return;
    const connection = !this._registryError && this._state("connection");
    const data = connection?.attributes;
    const next = Date.parse(data?.next_retry_at);
    root.querySelector(".retry-count").textContent = data?.retry_count ?? "—";
    root.querySelector(".next-retry").textContent = Number.isFinite(next) ? new Date(next).toLocaleTimeString() : "—";
    root.querySelector(".last-failure").textContent = data?.last_failure_reason || "—";
  }

  _renderExtras() {
    const root = this.shadowRoot;
    const busy = this._settingsBlocked();
    const hasExtras = Object.keys(EXTRA_OPTIONS).some(key => this._config[key]);
    const expanded = !this._config.collapse_extras || this._extrasExpanded;
    root.querySelector(".extras").hidden = !hasExtras || !expanded;
    const toggleExtras = root.querySelector(".extras-toggle");
    toggleExtras.hidden = !hasExtras || !this._config.collapse_extras;
    toggleExtras.setAttribute("aria-expanded", String(Boolean(expanded)));
    const runningScripts = (this._config.stop_all_entities || []).filter(id => id.startsWith("script.") && this._scriptRunning(id)).length;
    toggleExtras.querySelector("span").textContent = `Extra controls${runningScripts ? ` · ${runningScripts} script${runningScripts === 1 ? "" : "s"} running` : ""}`;
    for (const [role, option] of [["brightness", "brightness"], ["shutoff", "auto_shutoff"], ["vibration", "vibration"], ["stop", "stop_all"], ["scripts", "script_buttons"], ["presets", "temperature_presets"]]) {
      root.querySelector(`.${role}-row`).hidden = !this._config[`show_${option}`];
    }
    this._renderSlider("brightness", busy);
    const linked = this._state("auto_standby")?.state === "on";
    root.querySelector("#brightness-note").hidden = !linked;
    if (linked) root.querySelector("#brightness").setAttribute("aria-describedby", "brightness-note");
    else root.querySelector("#brightness").removeAttribute("aria-describedby");
    root.querySelector(".standby-row").hidden = !this._config.show_auto_standby;
    if (this._config.show_auto_standby) {
      const state = this._state("auto_standby")?.state;
      const toggle = root.querySelector(".standby-toggle");
      toggle.disabled = busy || !["on", "off"].includes(state);
      toggle.setAttribute("aria-checked", String(state === "on"));
      for (const role of STANDBY_SLIDERS) this._renderSlider(role, busy);
    }
    this._renderStandbyStatus();
    this._renderDisplayActions();
    this._renderPump();
    this._renderDiagnostics();
    const shutoff = this._numberSetting("shutoff");
    const input = root.querySelector("#shutoff");
    const draft = this._shutoffDraft;
    if (draft && (!shutoff || draft.entity !== this._entities.shutoff || draft.state !== shutoff.value)) this._shutoffDraft = null;
    const timerBusy = this._settingsBlocked({ allowRefresh: Boolean(this._shutoffDraft) }) || this._savingShutoff();
    if (timerBusy) this._shutoffDraft = null;
    if (shutoff) Object.assign(input, { min: shutoff.min, max: shutoff.max, step: shutoff.step });
    if (!this._shutoffDraft) input.value = this._queuedSetting?.role === "shutoff" ? this._queuedSetting.rawValue : shutoff?.value ?? "";
    input.disabled = !shutoff || timerBusy;
    input.title = shutoff ? `${input.min}–${input.max} min` : "Unavailable";
    root.querySelector(".shutoff-note").hidden = Boolean(shutoff);
    const vibration = this._connected() && ["on", "off"].includes(this._state("vibration")?.state);
    const toggle = root.querySelector(".vibration-toggle");
    const on = vibration && this._state("vibration").state === "on";
    toggle.disabled = !vibration || busy;
    toggle.setAttribute("aria-checked", String(Boolean(on)));
    root.querySelector(".vibration-state").textContent = vibration ? on ? "On" : "Off" : "—";
    root.querySelector(".vibration-note").hidden = Boolean(vibration);
    root.querySelector(".vibration-note").textContent = vibration ? "" : "Unavailable";
    const selected = this._config.stop_all_entities || [];
    root.querySelector(".stop-all").disabled = !this._canStopAll();
    const stopOutputs = root.querySelector(".stop-outputs");
    const visibleDeviceStop = expanded && this._config.show_stop_all && !selected.length;
    stopOutputs.hidden = visibleDeviceStop || !this._needsOutputStop();
    stopOutputs.disabled = Boolean(this._stopping);
    const scripts = selected.filter(id => id.startsWith("script.")).length;
    const automations = selected.length - scripts;
    const targets = [];
    if (scripts) targets.push(`stops ${scripts} script${scripts === 1 ? "" : "s"}`);
    if (automations) targets.push(`stops ${automations} automation${automations === 1 ? "" : "s"}`);
    root.querySelector(".stop-note").textContent = targets.length ? `Also ${targets.join(" and ")}` : "";
    root.querySelector(".stop-note").hidden = !targets.length;
    this._renderScripts();
    this._renderPresets();
    // A registry refresh disables controls briefly, even if no relevant entity changed.
    if (!this._loading && this._pointerPress?.button.disabled) this._pointerPress = null;
  }

  _renderScripts() {
    const grid = this.shadowRoot.querySelector(".script-grid");
    const selected = this._config.show_script_buttons ? scriptButtons(this._config).filter(item => item.show) : [];
    const ids = new Set(selected.map(item => item.entity));
    // Script actions belong to HA entities and can outlive a card edit or remount.
    for (const [entity, request] of this._scriptRequests) {
      // A stopped script may already have a new run by the time turn_off returns.
      request.confirmed ||= this._scriptActionConfirmed(entity, request);
      if (request.acknowledged && request.confirmed) {
        clearTimeout(request.timer);
        this._scriptRequests.delete(entity);
      }
    }
    for (const entity of this._scriptErrors.keys()) {
      if (!ids.has(entity)) this._scriptErrors.delete(entity);
    }
    for (const [id, button] of this._scriptNodes) {
      if (!ids.has(id)) { button.remove(); this._scriptNodes.delete(id); delete this._runRevision[id]; }
    }
    this.shadowRoot.querySelector(".scripts-empty").hidden = Boolean(selected.length);
    selected.forEach(({ entity }, index) => {
      let button = this._scriptNodes.get(entity);
      if (!button) {
        button = document.createElement("button");
        button.type = "button"; button.className = "script-run"; button.dataset.entity = entity;
        button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 4.5v15l12-7.5Z"/></svg><span class="script-copy"><span class="script-name"></span><span class="script-state" aria-live="polite"></span></span>';
        // Very short scripts may finish between two dashboard updates.
        this._runRevision[entity] = 0;
        const intent = () => `${this._startIntent(!this._scriptRunning(entity), entity)}:${this._hass?.states[entity]?.attributes.last_triggered}`;
        this._bindPress(button, intent, () => {
          if (this._scriptRunning(entity)) this._stopScript(entity);
          else this._runScript(entity);
        });
        this._scriptNodes.set(entity, button);
      }
      if (grid.children[index] !== button) grid.insertBefore(button, grid.children[index] || null);
      const state = this._hass?.states[entity];
      const name = state?.attributes.friendly_name || entity;
      const available = state && ["on", "off"].includes(state.state);
      const running = this._scriptRunning(entity);
      const pending = this._scriptRequests.get(entity);
      const failure = this._scriptErrors.get(entity);
      if (failure && this._scriptActionConfirmed(entity, failure)) this._scriptErrors.delete(entity);
      const error = this._scriptErrors.get(entity)?.message;
      const label = !available ? "Unavailable" : pending ? pending.stop ? "Stopping…" : "Starting…"
        : error || (running ? "Running · Stop" : "Run script");
      button.querySelector(".script-name").textContent = name;
      button.querySelector(".script-state").textContent = label;
      button.querySelector("svg path").setAttribute("d", running ? "M6 6H18V18H6Z" : "M8 4.5v15l12-7.5Z");
      button.setAttribute("aria-label", `${running ? "Stop" : "Run"}: ${name}`);
      button.title = `${name} · ${label}`;
      if (!running && button.classList.contains("running")) this._runRevision[entity]++;
      button.classList.toggle("running", running);
      button.classList.toggle("failed", Boolean(error && !pending));
      button.disabled = !available || Boolean(pending || this._stopping) ||
        (!running && Boolean(this._busy || this._pending || this._targetRequest)) || !this._hass;
    });
  }

  _scriptRunning(entity) {
    const state = this._hass?.states[entity];
    return Boolean(state && ["on", "off"].includes(state.state) && (state.state === "on" || Number(state.attributes.current) > 0));
  }

  _scriptActionConfirmed(entity, action) {
    const state = this._hass?.states[entity];
    if (!state || !["on", "off"].includes(state.state)) return false;
    const running = this._scriptRunning(entity);
    return action.stop ? !running : running || Boolean(
      state.attributes.last_triggered && state.attributes.last_triggered !== action.lastTriggered
    );
  }

  _runScript(entity) { return this._scriptAction(entity, false); }
  _stopScript(entity) { return this._scriptAction(entity, true); }

  async _scriptAction(entity, stop) {
    if (!this.isConnected || !this._config?.show_script_buttons || this._stopping ||
        (!stop && (this._busy || this._pending || this._targetRequest)) || this._scriptRequests.has(entity) ||
        !scriptButtons(this._config).some(item => item.entity === entity && item.show)) return;
    const state = this._hass?.states[entity];
    if (!state || !["on", "off"].includes(state.state) || this._scriptRunning(entity) !== stop) return;
    const request = { stop, lastTriggered: state.attributes.last_triggered };
    this._scriptRequests.set(entity, request); this._scriptErrors.delete(entity);
    this._renderScripts();
    try {
      // script.turn_on returns without waiting for the script to finish.
      await this._hass.callService("script", stop ? "turn_off" : "turn_on", { entity_id: entity });
      if (this._scriptRequests.get(entity) !== request) return;
      request.acknowledged = true;
      request.timer = setTimeout(() => {
        if (this._scriptRequests.get(entity) !== request) return;
        this._scriptRequests.delete(entity);
        this._scriptErrors.set(entity, { stop, lastTriggered: request.lastTriggered, message: `Could not confirm the script ${stop ? "stopped" : "started"}.` });
        this._renderScripts();
      }, 5000);
    } catch (error) {
      if (this._scriptRequests.get(entity) === request) {
        this._scriptRequests.delete(entity);
        this._scriptErrors.set(entity, { stop, lastTriggered: request.lastTriggered, message: error.message || `Could not ${stop ? "stop" : "start"} script.` });
      }
    } finally { this._renderScripts(); }
  }

  _renderPresets() {
    const grid = this.shadowRoot.querySelector(".preset-grid");
    const selected = this._config.show_temperature_presets ? temperaturePresets(this._config).filter(item => item.show) : [];
    const keys = new Set(selected.map(item => item.temperature));
    for (const [key, button] of this._presetNodes) {
      if (!keys.has(key)) { button.remove(); this._presetNodes.delete(key); }
    }
    this.shadowRoot.querySelector(".presets-empty").hidden = Boolean(selected.length);
    const displayUnit = this._unit(), context = this._temperatureContext();
    const limits = context && this._temperatureLimits(context);
    const target = this._targetRequest?.value ?? targetReading(this._state("target"), displayUnit);
    selected.forEach((preset, index) => {
      let button = this._presetNodes.get(preset.temperature);
      if (!button) {
        button = document.createElement("button"); button.type = "button";
        button.className = "temperature-preset"; button.dataset.celsius = String(preset.temperature);
        button.innerHTML = '<span class="preset-name"></span><span class="preset-value"></span>';
        const intent = () => `${this._startRevision}:${this._entities.target}:${this._unit()}`;
        this._bindPress(button, intent, () => {
          if (!this._config.show_temperature_presets || !temperaturePresets(this._config).some(item => item.temperature === preset.temperature && item.show)) return;
          const unit = this._unit();
          if (unit) this._setTarget(Math.round(convert(preset.temperature, "C", unit)), { allowRefresh: true });
        });
        this._presetNodes.set(preset.temperature, button);
      }
      if (grid.children[index] !== button) grid.insertBefore(button, grid.children[index] || null);
      const value = displayUnit ? Math.round(convert(preset.temperature, "C", displayUnit)) : null;
      const label = value == null ? "—" : `${value} °${displayUnit}`;
      button.querySelector(".preset-name").textContent = preset.name || "";
      button.querySelector(".preset-name").hidden = !preset.name;
      button.querySelector(".preset-value").textContent = label;
      button.setAttribute("aria-label", `Set target to ${label}${preset.name ? ` (${preset.name})` : ""}`);
      button.setAttribute("aria-pressed", String(this._connected() && value != null && target != null && Math.round(target) === value));
      const held = this._pointerPress?.button === button || this._keyboardPress?.button === button;
      button.disabled = !limits || value == null || value < limits.min || value > limits.max ||
        this._temperatureBlocked({ allowRefresh: held });
    });
  }

  async _setSetting(role, rawValue, previousError = "") {
    const standby = isStandbySetting(role);
    if (this._settingsBlocked() || (!standby && !this._connected())) { this._render(); return; }
    const option = standby ? "auto_standby" : role === "shutoff" ? "auto_shutoff" : role;
    if (!this._config[`show_${option}`]) return;
    const entity = this._entities[role];
    let domain, service, data, expected;
    if (role === "vibration" || role === "auto_standby") {
      if (!["on", "off"].includes(this._state(role)?.state)) return;
      domain = "switch"; service = rawValue ? "turn_on" : "turn_off";
      data = { entity_id: entity }; expected = rawValue ? "on" : "off";
    } else {
      const setting = this._numberSetting(role);
      if (!setting) return;
      const value = Number(rawValue);
      const steps = (value - setting.min) / setting.step;
      if (String(rawValue).trim() === "" || value < setting.min || value > setting.max || !Number.isInteger(steps)) {
        this._error = `Choose ${SETTING_LABELS[role]} from ${setting.min} to ${setting.max} ${setting.unit}, in steps of ${setting.step}.`;
        this._render(); return;
      }
      if (setting.value != null && Math.abs(value - setting.value) < setting.step / 2) { this._render(); return; }
      domain = "number"; service = "set_value"; expected = value;
      data = { entity_id: entity, value: role === "shutoff" ? value * setting.factor : value };
    }
    if (this._savingShutoff()) {
      if (role !== "shutoff") {
        this._queuedSetting = { role, rawValue, entity, state: this._state(role).state };
        this._render();
      }
      return;
    }
    const token = this._commandToken = { role, entity, expected };
    // Saving on blur can disable the pressed button before its click. Never replay a start later.
    const pressed = this._pointerPress?.button;
    this._timerRetry = role === "shutoff" && pressed?.matches(".run-pump, .dim-now, .wake-display")
      ? pressed.textContent : "";
    this._busyMessage = `Setting ${SETTING_LABELS[role]}…`; this._error = previousError;
    this._render();
    try {
      await this._hass.callService(domain, service, data);
      if (this._commandToken === token && this.isConnected && this._entities[role] === entity) this._waitForConfirmation(token);
    } catch (error) {
      if (this._commandToken === token) {
        this._commandToken = null;
        const message = [previousError, error.message || "Setting failed. Check the Bluetooth connection."].filter(Boolean).join(" ");
        this._settingFailed(role, message);
      }
    } finally {
      if (this._commandToken === token) { this._commandToken = null; this._render(); }
    }
  }

  _needsOutputStop() {
    if (!this._config?.device || !this._hass) return false;
    // Even the first registry lookup can fail. OFF needs only the device ID.
    if (this._registryError) return true;
    const status = this._state("connection")?.state;
    if (status === "DISCONNECTED" || status === "CONNECTING") return false;
    const timerVisible = this._config.show_timed_pump && (!this._config.collapse_extras || this._extrasExpanded);
    if (this._timedPump && !timerVisible && this._state("air")?.state !== "ON") return true;
    // Keep an OFF control available when a hidden output is running.
    if (this.constructor.mini && (["heat", "air"].some(role =>
      !this._layout[`show_${role}`] && this._state(role)?.state === "ON") ||
      (!this._layout.show_air && this._timedPump))) return true;
    return (status == null || status === "unknown" || status === "unavailable") &&
      ["heat", "air"].some(role => this._state(role)?.state === "ON");
  }

  _canStopAll() {
    return Boolean(this._config?.show_stop_all && this._config.device && this._hass && !this._stopping &&
      (this._connected() || this._config.stop_all_entities?.length || this._needsOutputStop()));
  }

  async _stopAll({ outputsOnly = false } = {}) {
    if (this._stopping) return;
    if (outputsOnly ? !this._needsOutputStop() : !this._canStopAll()) return;
    const hass = this._hass, device = this._config.device;
    const selected = outputsOnly ? [] : [...(this._config.stop_all_entities || [])];
    this._resetActions({ stopping: true });
    // Switching back to a device must still show its own pending shutdown.
    const token = { device, connection: this._entities.connection, link: this._state("connection")?.state, reports: {} };
    this._stops.set(device, token);
    this._error = "";
    this._render();
    let failure;
    try {
      // HA completes shutdown even if the dashboard closes.
      await hass.callService(DOMAIN, "stop_all", {
        device_id: device, ...(selected.length ? { entity_id: selected } : {}),
      });
    } catch (error) { failure = error.message || "Stop all failed. Check the device."; }
    if (this._stops.get(device) !== token) return;
    if (this._config?.device !== device) {
      this._stops.delete(device);
      return;
    }
    if (failure) {
      this._stops.delete(device);
      this._error = outputsOnly
        ? `Could not confirm heat and air are off. ${failure}`
        : `Could not stop everything. ${failure}`;
    } else {
      this._timedPump = null;
      // Stop all can finish before a script start returns. Keep that Run button locked.
      for (const entity of selected) {
        const request = this._scriptRequests.get(entity);
        if (!request?.acknowledged) continue;
        clearTimeout(request.timer);
        this._scriptRequests.delete(entity);
      }
      // With no reliable entity mapping the backend's confirmation is definitive.
      if (this._registryError) this._stops.delete(device);
      else {
        token.confirming = true;
        token.timer = setTimeout(() => {
          if (this._stops.get(device) !== token) return;
          this._stops.delete(device);
          if (this._config?.device !== device) return;
          this._error = "No status confirmation yet. Check the device before trying again.";
          this._render();
        }, 5000);
      }
    }
    this._render();
  }

  async _sendOutput(role, service, device, expected) {
    // Heat and air have independent replies and status confirmations. A late
    // response must never clear a newer OFF, Stop all or device selection.
    const request = { role, expected, connection: this._entities.connection, link: "CONNECTED", reports: {} };
    this._outputRequests.set(role, request);
    this._render();
    try {
      await this._hass.callService(DOMAIN, service, { device_id: device });
      if (this._outputRequests.get(role) !== request) return;
      if (service === "pump_off") this._timedPump = null;
      request.timer = setTimeout(() => {
        if (this._outputRequests.get(role) !== request) return;
        this._outputRequests.delete(role);
        this._error = `No status confirmation for ${role} yet. Check the device before trying again.`;
        this._render();
      }, 5000);
    } catch (error) {
      if (this._outputRequests.get(role) !== request) return;
      this._outputRequests.delete(role);
      this._error = error.message || "Command failed. Check the Bluetooth connection.";
    }
    this._render();
  }

  async _action(action) {
    if (action === "decrease" || action === "increase") { this._adjustTemperature(action); return; }
    if (!this._config?.device || this._actionBlocked(action)) return;
    if (this._registryError) {
      if (action === "power") await this._resolve();
      return;
    }
    const device = this._config.device;
    const connected = this._connected();
    if (action !== "power" && (!["heat", "air"].includes(action) || !connected || !this._canToggle(action))) return;
    this._cancelSettings();
    this._error = "";
    if (action !== "power") {
      const on = this._state(action).state === "ON";
      const service = `${action === "air" ? "pump" : "heat"}_${on ? "off" : "on"}`;
      this._commandToken = null;
      return this._sendOutput(action, service, device, on ? "OFF" : "ON");
    }
    const service = this._powerAction();
    const data = { device_id: device, ...(service === "connect" ? { wait_until_connected: false } : {}) };
    const token = this._commandToken = { action, device };
    this._busyMessage = connected ? "Turning off heat and air…" : "Sending…";
    this._render();
    try {
      await this._hass.callService(DOMAIN, service, data);
      if (this._commandToken === token && service === "disconnect") this._clearOutputs();
    } catch (error) {
      if (this._commandToken === token) this._error = error.message || "Command failed. Check the Bluetooth connection.";
    } finally {
      if (this._commandToken === token) {
        this._commandToken = null;
        this._render();
      }
    }
  }
}

class VolcanoMiniCard extends VolcanoHybridCard {
  static mini = true;

  constructor() {
    super();
    const slider = this._range = this.shadowRoot.querySelector(".mini-range");
    const cancel = () => {
      this._discardRange();
      this._render();
    };
    slider.addEventListener("pointerdown", event => {
      if (!event.isPrimary || event.button !== 0) return;
      this._rangePointer = event.pointerId;
      this._beginRange();
    });
    slider.addEventListener("keydown", event => {
      if (event.key === "Escape") cancel();
      else if (event.key.startsWith("Arrow") || ["PageUp", "PageDown", "Home", "End"].includes(event.key)) {
        // Chrome sends a separate change for each repeat of a held key.
        if (event.repeat && (!this._rangeKey || !this._validTargetRequest(this._rangeKey))) {
          event.preventDefault();
          return;
        }
        this._beginRange();
        this._rangeKey = this._rangeDraft?.context;
        // Home and End may target a limit the thumb already occupies.
        if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          this._finishRange(Number(event.key === "Home" ? slider.min : slider.max));
        }
      }
    });
    slider.addEventListener("keyup", () => { this._rangeKey = null; });
    slider.addEventListener("pointerup", event => {
      if (event.pointerId !== this._rangePointer) return;
      this._rangePointer = null;
      // A native range skips change when the thumb ends where it started.
      // With custom limits the actual target may be beyond that endpoint.
      const draft = this._rangeDraft;
      if (draft && slider.valueAsNumber === draft.initial) this._finishRange(draft.initial);
    });
    slider.addEventListener("pointercancel", event => {
      if (event.pointerId === this._rangePointer) this._rangePointer = null;
      cancel();
    });
    slider.addEventListener("blur", cancel);
    this._stopRepeat = () => {
      this._stopHold();
      if (this._rangeDraft) cancel();
    };
    slider.addEventListener("input", () => {
      // Screen readers can send input without a preceding pointer or key event.
      if (!this._rangeDraft && this._rangePointer == null) this._beginRange();
      if (this._rangeDraft) this._rangeDraft.value = slider.valueAsNumber;
      this._render();
    });
    slider.addEventListener("change", () => this._finishRange(this._rangeDraft?.value));
  }

  _beginRange() {
    const context = this._temperatureContext();
    if (!context || this._range.disabled || this._range.hidden) return;
    const target = this._targetRequest?.value ?? Math.round(targetReading(this._state("target"), context.displayUnit));
    this._rangeDraft = { context, initial: this._range.valueAsNumber, target };
  }

  _finishRange(value) {
    const draft = this._rangeDraft;
    this._rangeDraft = null;
    if (draft && value != null && value !== draft.target && this._validTargetRequest(draft.context) &&
        !this._range.disabled && !this._range.hidden && this._setTarget(value)) return;
    this._render();
  }

  _stopHold() {
    // A fast confirmation can arrive before pointerup, with no later HA
    // update to re-enable the slider. Render after the hold fully ends.
    if (this._hold) queueMicrotask(() => this._render());
    super._stopHold();
  }

  _discardRange() {
    // Keep the pointer ID until release or cancellation. A stale drag must
    // not look like fresh assistive input on a new device or in a new unit.
    // A detached slider won't receive the release.
    if (!this.isConnected) this._rangePointer = null;
    this._rangeDraft = null;
    this._rangeKey = null;
  }

  _cancelTemperature() {
    this._discardRange();
    super._cancelTemperature();
  }

  setConfig(config) {
    super.setConfig(config);
    const root = this.shadowRoot;
    const options = this._layout;
    root.querySelector(".nametag").hidden = !options.show_device_name;
    root.querySelector(".power").hidden = !options.show_bluetooth;
    root.querySelector(".strip").classList.toggle("icononly", !options.show_button_text);
    for (const role of ["heat", "air"]) {
      const button = root.querySelector(`button.${role}`);
      button.hidden = !options[`show_${role}`];
      button.querySelector("svg").style.display = options.show_button_icons ? "" : "none";
      button.querySelector("span").hidden = !options.show_button_text;
    }
    root.querySelectorAll(".tag").forEach(el => { el.hidden = !options.show_temperature_labels; });
    root.querySelectorAll(".readout svg").forEach(el => { el.style.display = options.seven_segment ? "" : "none"; });
    root.querySelectorAll(".plain").forEach(el => { el.hidden = options.seven_segment; });
    const row = root.querySelector(".trackrow");
    this._range.hidden = !options.show_temperature_slider;
    row.hidden = this._range.hidden && !options.show_temperature_buttons;
    row.classList.toggle("buttons-only", this._range.hidden);
    row.querySelectorAll("button").forEach(el => { el.hidden = !options.show_temperature_buttons; });
  }

  _renderFace({ current, target, displayUnit, connected, limits, blocked }) {
    const root = this.shadowRoot;
    const options = this._layout;
    const device = this._hass?.devices?.[options.device];
    root.querySelector(".nametag").textContent = device?.name_by_user || device?.name || "Volcano Hybrid";
    root.querySelector(".panel").classList.toggle("dimming",
      options.dim_target && connected && this._state("heat")?.state === "OFF");
    const slider = this._range;
    // The configured range only constrains the slider. Keep the physical
    // device limits on the buttons, the number dialog and the preset grid.
    const min = limits && Math.max(limits.min, Math.round(convert(options.slider_min, "C", displayUnit)));
    const max = limits && Math.min(limits.max, Math.round(convert(options.slider_max, "C", displayUnit)));
    slider.disabled = blocked || min >= max || Boolean(this._hold);
    if (this._rangeDraft && (slider.disabled || !this._validTargetRequest(this._rangeDraft.context))) {
      this._discardRange();
    }
    const value = this._rangeDraft?.value ?? target;
    if (limits && min < max) {
      if (slider.min !== String(min)) slider.min = min;
      if (slider.max !== String(max)) slider.max = max;
      const bounded = Math.max(min, Math.min(max, Math.round(value)));
      if (slider.valueAsNumber !== bounded) slider.value = bounded;
      slider.style.setProperty("--pct", `${(bounded - min) * 100 / (max - min)}%`);
      slider.title = `${min}–${max} °${displayUnit}`;
      slider.setAttribute("aria-valuetext", `${bounded} °${displayUnit}`);
    } else {
      slider.value = slider.min || 0;
      slider.style.setProperty("--pct", "0%");
      slider.title = "Temperature slider unavailable";
      slider.removeAttribute("aria-valuetext");
    }
    root.querySelectorAll(".t-unit").forEach(el => { el.textContent = displayUnit ? `°${displayUnit}` : ""; });
    if (!options.seven_segment) {
      for (const [selector, degrees] of [[".data", current], [".target-edit", value]]) {
        root.querySelector(`${selector} .plain`).textContent = degrees == null ? "–––" : Math.round(degrees);
      }
    }
    return value;
  }
}

class VolcanoHybridCardEditor extends HTMLElement {
  static mini = false;
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
  }
  setConfig(config) {
    this._config = cardConfig(config, this.constructor.mini);
    if (this._formError) this._formError.textContent = "";
    this._render();
  }
  set hass(hass) { this._hass = hass; this._render(); }
  _render() {
    if (!this._hass || !this._config) return;
    const mini = this.constructor.mini;
    const defaults = mini ? { ...DEFAULT_OPTIONS, ...MINI_DEFAULTS } : DEFAULT_OPTIONS;
    const colours = mini ? MINI_COLOURS : COLOURS;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.schema = [
        { name: "device", required: true, selector: { device: { filter: { integration: DOMAIN } } } },
        ...(mini ? [
          ...Object.keys(MINI_OPTIONS).map(name => ({ name, selector: { boolean: {} } })),
          ...["slider_min", "slider_max"].map(name => ({
            name, selector: { number: { min: 40, max: 230, step: 1, unit_of_measurement: "°C", mode: "box" } },
          })),
        ] : []),
        { name: "temperature_acceleration", selector: { number: { min: 0, max: 300, step: 1, unit_of_measurement: "%", mode: "slider" } } },
        ...Object.keys(EXTRA_OPTIONS).map(name => ({ name, selector: { boolean: {} } })),
        { name: "pump_duration", selector: { number: { ...PUMP_SECONDS, unit_of_measurement: "s", mode: "box" } } },
        { name: "collapse_extras", selector: { boolean: {} } },
        { name: "stop_all_entities", selector: { entity: { multiple: true, filter: { domain: ["script", "automation"] } } } },
      ];
      this._form.computeLabel = schema => ({ device: "Volcano device", temperature_acceleration: "Temperature button acceleration",
        ...MINI_OPTIONS, slider_min: "Slider minimum", slider_max: "Slider maximum",
        pump_duration: "Default pump duration",
        ...EXTRA_OPTIONS, collapse_extras: "Collapse extra controls", stop_all_entities: "Related scripts and automations" })[schema.name] || schema.name;
      this._form.computeHelper = schema => ({
        slider_max: "Set both limits in °C. The slider follows the Volcano’s unit. The buttons still use the full range.",
        show_status: "Errors and warnings always appear.",
        temperature_acceleration: "Higher values speed up + and − sooner when held. Use 0% for a steady speed. Default is 100%.",
        show_auto_standby: "Dim the display when idle or disconnecting. The Volcano’s auto shutoff is separate.",
        pump_duration: "Starting value for the timed air pump. You can change it on the card.",
        show_connection_diagnostics: "Show Bluetooth retries, next retry time and the last connection failure.",
        collapse_extras: "Tap Extra controls to show the settings below the panel.",
        show_temperature_presets: "170–230 °C in 5 °C steps, or 338–446 °F in 9 °F steps.",
        stop_all_entities: "Stop all cancels runs of the selected scripts and automations before turning off heat and air. Automations stay enabled and Bluetooth stays connected.",
      })[schema.name];
      this._form.addEventListener("value-changed", event => {
        event.stopPropagation();
        const values = event.detail.value;
        const updates = Object.fromEntries(this._form.schema.filter(field => Object.hasOwn(values, field.name)).map(field =>
          [field.name, values[field.name] ?? defaults[field.name]]));
        const next = { ...this._config, ...updates };
        // HA sends the whole form for a single change. Keep untouched Mini
        // defaults out of YAML and preserve values the user wrote explicitly.
        if (mini) {
          for (const [key, fallback] of Object.entries(MINI_DEFAULTS)) {
            if (!(key in this._config) && next[key] === fallback) delete next[key];
          }
        }
        if (mini && next.show_button_icons === false && next.show_button_text === false) {
          // Switching off the last visible label switches the other one on.
          next[this._config.show_button_icons === false ? "show_button_icons" : "show_button_text"] = true;
        }
        try {
          this._config = cardConfig(next, mini);
          this._formError.textContent = "";
        } catch (error) {
          this._formError.textContent = error.message;
          return;
        }
        this._render();
        this._changed();
      });
      this._formError = document.createElement("div");
      this._formError.setAttribute("role", "alert");
      this.shadowRoot.append(this._form, this._formError);
      const style = document.createElement("style");
      style.textContent = `:host { display:block; color:var(--primary-text-color); }
        p { font-size:14px; line-height:1.5; color:var(--secondary-text-color); }
        [role=alert] { color:var(--error-color,#d43b30); }
        [role=alert]:empty { display:none; }
        details { border-top:1px solid var(--divider-color,#ddd); padding:12px 0; }
        summary { cursor:pointer; font-weight:500; }
        .colours { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px 20px; padding-top:16px; }
        label { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:14px; }
        input { width:42px; height:32px; flex-shrink:0; padding:2px; border:1px solid var(--divider-color,#ccc); border-radius:6px; background:none; cursor:pointer; }
        button { display:block; margin:12px 0; padding:10px 16px; border:1px solid var(--divider-color,#ccc); border-radius:8px; background:none; color:var(--primary-color,#03a9f4); font:inherit; cursor:pointer; }
        .script-buttons-editor, .preset-editor { margin:16px 0; padding:16px; border:1px solid var(--divider-color,#ddd); border-radius:12px; }
        [hidden] { display:none !important; }
        h3 { margin:0; font-size:16px; font-weight:500; }
        .script-buttons-editor p, .preset-editor p { margin:8px 0 14px; }
        .script-buttons-editor input { width:18px; height:18px; accent-color:var(--primary-color,#03a9f4); }
        .script-select-all { justify-content:flex-start; padding:8px 0 14px; }
        .script-editor-row { display:flex; align-items:center; gap:8px; padding:10px 0; border-top:1px solid var(--divider-color,#ddd); }
        .script-editor-row label { justify-content:flex-start; min-width:0; flex:1; cursor:pointer; }
        .script-editor-copy { display:flex; flex-direction:column; gap:3px; min-width:0; overflow-wrap:anywhere; }
        .script-editor-id { font-size:11px; color:var(--secondary-text-color); }
        .script-editor-row button { flex-shrink:0; margin:0; padding:0; width:36px; height:36px; font-size:20px; }
        .script-editor-row button:disabled { opacity:.3; cursor:default; }
        .preset-editor-row { display:flex; align-items:center; flex-wrap:wrap; gap:10px; padding:8px 0; border-top:1px solid var(--divider-color,#ddd); }
        .preset-editor input[type=checkbox] { width:18px; height:18px; accent-color:var(--primary-color,#03a9f4); }
        .preset-editor-row label { justify-content:flex-start; gap:8px; white-space:nowrap; cursor:pointer; }
        .preset-editor-row input[type=text] { box-sizing:border-box; flex:1 1 100px; min-width:0; height:36px; padding:6px 8px;
          color:var(--primary-text-color); font:inherit; cursor:text; }
        .preset-select-all { justify-content:flex-start; padding:8px 0 14px; }
        button:focus-visible, input:focus-visible { outline:2px solid var(--primary-color,#03a9f4); outline-offset:2px; }
        @media(max-width:450px) { .colours { grid-template-columns:1fr; } }`;
      this.shadowRoot.append(style);
      const note = document.createElement("p");
      note.textContent = "Switch between °C and °F on the Volcano’s device page under Configuration → Device temperature unit.";
      this.shadowRoot.append(note);
      this._scriptEditor = document.createElement("section");
      this._scriptEditor.className = "script-buttons-editor";
      this._scriptEditor.innerHTML = '<h3>Script buttons</h3><p>Use the arrows to reorder buttons. Hiding a button won’t remove the script from Stop all.</p><label class="script-select-all"><input type="checkbox">Select all</label><div class="script-editor-list"></div><p class="script-editor-empty">Choose scripts under Related scripts and automations.</p>';
      this._scriptEditor.querySelector(".script-select-all input").addEventListener("change", event => {
        this._updateScriptButtons(items => items.map(item => ({ ...item, show: event.target.checked })));
      });
      this._scriptEditorNodes = new Map();
      this.shadowRoot.append(this._scriptEditor);
      this._presetEditor = document.createElement("section");
      this._presetEditor.className = "preset-editor";
      this._presetEditor.innerHTML = '<h3>Temperature presets</h3><p>Choose the presets to show. The card uses your Volcano’s temperature unit.</p><label class="preset-select-all"><input type="checkbox">Select all</label><div class="preset-editor-list"></div>';
      this._presetEditor.querySelector(".preset-select-all input").addEventListener("change", event => {
        this._updatePresets(items => items.map(item => ({ ...item, show: event.target.checked })));
      });
      for (const temperature of PRESET_TEMPERATURES) {
        const row = document.createElement("div"); row.className = "preset-editor-row"; row.dataset.celsius = String(temperature);
        row.innerHTML = '<label><input type="checkbox"><span></span></label><input type="text" maxlength="60" placeholder="Name (optional)">';
        const label = `${temperature} °C / ${convert(temperature, "C", "F")} °F`;
        row.querySelector("label span").textContent = label;
        row.querySelector('input[type="text"]').setAttribute("aria-label", `Name for ${label} preset`);
        row.querySelector('input[type="checkbox"]').addEventListener("change", event => {
          this._updatePresets(items => items.map(item => item.temperature === temperature ? { ...item, show: event.target.checked } : item));
        });
        row.querySelector('input[type="text"]').addEventListener("input", event => {
          this._updatePresets(items => items.map(item => item.temperature === temperature ? { ...item, name: event.target.value } : item));
        });
        this._presetEditor.querySelector(".preset-editor-list").append(row);
      }
      this.shadowRoot.append(this._presetEditor);
      const groups = {};
      for (const [key, [group, label]] of Object.entries(colours)) {
        if (!groups[group]) {
          const details = document.createElement("details");
          const summary = document.createElement("summary");
          summary.textContent = `${group === "Buttons" ? "Button" : group} colours`;
          const grid = document.createElement("div");
          grid.className = "colours";
          details.append(summary, grid);
          this.shadowRoot.append(details);
          groups[group] = grid;
        }
        const row = document.createElement("label");
        row.append(document.createTextNode(label));
        const input = document.createElement("input");
        input.type = "color";
        input.name = key;
        input.addEventListener("input", () => {
          this._config = { ...this._config, colors: { ...this._config.colors, [key]: input.value } };
          this._changed();
        });
        row.append(input);
        groups[group].append(row);
      }
      const reset = document.createElement("button");
      reset.type = "button"; reset.className = "reset-colours";
      reset.textContent = "Reset colours";
      reset.addEventListener("click", () => {
        const { colors, ...config } = this._config;
        this._config = config;
        this._render();
        this._changed();
      });
      this.shadowRoot.append(reset);
    }
    this._form.hass = this._hass;
    this._form.data = { ...defaults, ...this._config };
    this._renderScriptEditor();
    this._renderPresetEditor();
    for (const [key, [, , fallback]] of Object.entries(colours)) {
      this.shadowRoot.querySelector(`input[name="${key}"]`).value = this._config.colors?.[key] || fallback;
    }
  }
  _updatePresets(update) {
    this._config = cardConfig({ ...this._config, temperature_presets: update(temperaturePresets(this._config)) }, this.constructor.mini);
    this._render(); this._changed();
  }

  _renderPresetEditor() {
    this._presetEditor.hidden = !this._config.show_temperature_presets;
    const items = temperaturePresets(this._config);
    const all = this._presetEditor.querySelector(".preset-select-all input");
    all.checked = items.every(item => item.show);
    all.indeterminate = items.some(item => item.show) && !all.checked;
    const list = this._presetEditor.querySelector(".preset-editor-list");
    items.forEach((item, index) => {
      const row = list.querySelector(`[data-celsius="${item.temperature}"]`);
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
      row.querySelector('input[type="checkbox"]').checked = item.show;
      const input = row.querySelector('input[type="text"]');
      if (input.value !== (item.name || "")) input.value = item.name || "";
    });
  }

  _updateScriptButtons(update) {
    this._config = cardConfig({ ...this._config, script_buttons: update(scriptButtons(this._config)) }, this.constructor.mini);
    this._render(); this._changed();
  }

  _renderScriptEditor() {
    this._scriptEditor.hidden = !this._config.show_script_buttons;
    const items = scriptButtons(this._config);
    const all = this._scriptEditor.querySelector(".script-select-all input");
    all.checked = items.length > 0 && items.every(item => item.show);
    all.indeterminate = items.some(item => item.show) && !all.checked;
    all.disabled = !items.length;
    this._scriptEditor.querySelector(".script-editor-empty").hidden = Boolean(items.length);
    const list = this._scriptEditor.querySelector(".script-editor-list");
    const ids = new Set(items.map(item => item.entity));
    for (const [entity, row] of this._scriptEditorNodes) {
      if (!ids.has(entity)) { row.remove(); this._scriptEditorNodes.delete(entity); }
    }
    items.forEach(({ entity, show }, index) => {
      let row = this._scriptEditorNodes.get(entity);
      if (!row) {
        row = document.createElement("div"); row.className = "script-editor-row"; row.dataset.entity = entity;
        row.innerHTML = '<label><input type="checkbox"><span class="script-editor-copy"><span class="script-editor-name"></span><span class="script-editor-id"></span></span></label><button type="button" class="move-up">↑</button><button type="button" class="move-down">↓</button>';
        row.querySelector("input").addEventListener("change", event => {
          this._updateScriptButtons(items => items.map(item => item.entity === entity ? { ...item, show: event.target.checked } : item));
        });
        for (const [direction, delta] of [["up", -1], ["down", 1]]) {
          row.querySelector(`.move-${direction}`).addEventListener("click", event => {
            this._updateScriptButtons(items => {
              const from = items.findIndex(item => item.entity === entity), to = from + delta;
              if (from >= 0 && to >= 0 && to < items.length) [items[from], items[to]] = [items[to], items[from]];
              return items;
            });
            if (!event.currentTarget.disabled) event.currentTarget.focus();
            else row.querySelector("input").focus();
          });
        }
        this._scriptEditorNodes.set(entity, row);
      }
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
      const name = this._hass.states[entity]?.attributes.friendly_name || entity;
      row.querySelector(".script-editor-name").textContent = name;
      row.querySelector(".script-editor-id").textContent = entity;
      row.querySelector("input").checked = show;
      row.querySelector("input").setAttribute("aria-label", `Show ${name}`);
      for (const direction of ["up", "down"]) {
        const button = row.querySelector(`.move-${direction}`);
        button.disabled = direction === "up" ? index === 0 : index === items.length - 1;
        button.setAttribute("aria-label", `Move ${name} ${direction}`);
        button.title = `Move ${direction}`;
      }
    });
  }

  _changed() {
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: this._config }, bubbles: true, composed: true }));
  }
}

class VolcanoMiniCardEditor extends VolcanoHybridCardEditor {
  static mini = true;
}

function registerCard(type, name, description, card, editor) {
  if (!customElements.get(type)) customElements.define(type, card);
  if (!customElements.get(`${type}-editor`)) customElements.define(`${type}-editor`, editor);
  window.customCards = window.customCards || [];
  if (!window.customCards.some(item => item.type === type)) window.customCards.push({
    type, name, description, preview: true,
    documentationURL: "https://github.com/Chuffnugget/volcano_integration#" +
      (card.mini ? "volcano-mini" : "hybrid-dashboard-card"),
  });
}

registerCard("volcano-hybrid-card", "Volcano Hybrid",
  "Select your Volcano Hybrid to add its controls to the dashboard.", VolcanoHybridCard, VolcanoHybridCardEditor);
registerCard("volcano-mini-card", "Volcano Mini",
  "Control Bluetooth, heat, air and temperature in a compact panel.", VolcanoMiniCard, VolcanoMiniCardEditor);
