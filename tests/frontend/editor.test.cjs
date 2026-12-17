const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

test("changing device configuration cannot send a command to the previous device", async ({ page, button }) => {
  await page.evaluate(() => {
    for (const [id, state] of Object.entries(demo.hass.states)) demo.hass.states[`${id}_2`] = structuredClone(state);
    demo.card.setConfig({ device: "volcano-two" });
  });
  await button("increase").click();
  assert.equal(await page.evaluate(() => demo.calls[0].data.entity_id), "number.renamed_target_2");
});

function reuseEntityId(role) {
  const old = demo.ids[role];
  const owner = demo.registry.find(entry => entry.entity_id === old);
  const other = demo.registry.find(entry => entry.entity_id === old + "_2");
  owner.entity_id = old + "_new";
  other.entity_id = old;
  demo.hass.states[owner.entity_id] = structuredClone(demo.hass.states[old]);
  demo.hass.callWS = () => new Promise(resolve => { demo.finishRefresh = () => resolve(demo.registry); });
  demo.registryChanged();
}

test("a reused entity ID cannot receive writes while the registry is refreshing", async ({
  page, button, enableExtras,
}) => {
  await enableExtras({ show_auto_standby: true });
  await page.evaluate(() => demo.update("heat", "ON"));
  await page.evaluate(reuseEntityId, "target");
  await page.evaluate(() => demo.update("target", "70"));
  for (const name of ["increase", "brightness-increase", "vibration-toggle", "standby-toggle", "air"]) {
    assert.equal(await button(name).isDisabled(), true, name);
  }
  for (const name of ["heat", "power", "stop-all"]) assert.equal(await button(name).isEnabled(), true, name);
  await button("heat").click();
  await page.evaluate(() => demo.finishRefresh());
  await button("increase").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
    { device_id: "volcano-one" }, { entity_id: "number.renamed_target_new", value: 181 },
  ]);
});

for (const [key, role] of [["increase", "target"], ["standby-toggle", "auto_standby"]]) {
  test(`a queued ${role} edit cannot follow a reused ID after a timer save`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras({ show_auto_standby: true });
    await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
    await page.locator("#shutoff").fill("95");
    await button(key).click();
    await page.evaluate(reuseEntityId, role);
    await page.evaluate(() => { demo.pauseServices = []; demo.resumeServices.set_value(); });
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    await page.evaluate(() => demo.finishRefresh());
    await page.waitForFunction(() => !demo.card._loading);
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.entity_id)), ["number.renamed_shutoff"]);
    assert.equal(await button(key).isEnabled(), true);
  });
}

test("the registry can retry without loading a second copy of the card", async ({ page, button }) => {
  await page.evaluate(async () => {
    demo.registryFailure = true;
    demo.registryChanged();
    await import("/card.js?v=another-resource");
  });
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Could not load device controls/);
  await page.evaluate(() => { demo.registryFailure = false; });
  await button("power").click();
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  assert.equal(await page.evaluate(() => window.customCards.filter(card => card.type === "volcano-hybrid-card").length), 1);
});

test("a failed registry refresh leaves Stop all and Power available", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.registryFailure = true;
    demo.registryChanged();
  });
  await page.waitForFunction(() => demo.card._registryError);
  for (const action of ["heat", "air", "increase", "decrease", "target-edit", "vibration-toggle", "brightness-increase"]) {
    assert.equal(await button(action).isDisabled(), true, action);
  }
  assert.equal(await page.locator("volcano-hybrid-card #shutoff").isDisabled(), true);
  assert.equal(await button("power").getAttribute("aria-label"), "Retry loading device controls");
  await button("stop-all").click();
  await button("power").click();
  assert.equal(await button("heat").isDisabled(), true);
  await page.evaluate(() => { demo.registryFailure = false; });
  await button("power").click();
  assert.equal(await button("heat").isEnabled(), true);
  await button("air").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["stop_all", "pump_on"]);
});

test("registry updates follow entity renames and disabled entities", async ({ page, button }) => {
  await page.evaluate(() => {
    const target = demo.registry.find(entry => entry.entity_id === demo.ids.target);
    demo.hass.states["number.new_name"] = demo.hass.states[demo.ids.target];
    target.entity_id = "number.new_name";
    demo.registryChanged();
  });
  await button("increase").click();
  assert.equal(await page.evaluate(() => demo.calls[0].data.entity_id), "number.new_name");
  await page.evaluate(() => { demo.registry[0].disabled_by = "user"; demo.registryChanged(); });
  await page.waitForFunction(() => demo.card.shadowRoot.querySelector(".status").textContent.includes("Current Temperature"));
});

test("missing controls name the affected entities and clear when they return", async ({ page }) => {
  const status = page.locator("volcano-hybrid-card .status");
  const disable = async roles => {
    await page.evaluate(roles => {
      const disabled = roles.map(role => demo.ids[role]);
      for (const entry of demo.registry) entry.disabled_by = disabled.includes(entry.entity_id) ? "user" : null;
      demo.registryChanged();
    }, roles);
    await page.waitForFunction(() => !demo.card._loading);
  };
  await disable(["air", "brightness"]);
  assert.equal(await status.textContent(), "Check that Pump Status is enabled on the Volcano’s device page.");
  await disable(["target", "connection", "vibration"]);
  assert.equal(await status.textContent(), "Check that Heater Temperature Setpoint and Bluetooth Status are enabled on the Volcano’s device page.");
  await disable(["current", "target", "heat", "air", "connection"]);
  assert.match(await status.textContent(), /No controls found.*Volcano Hybrid/);
  await disable([]);
  assert.equal(await status.textContent(), "");
});

test("remounting cleans registry listeners and reconnects them once", async ({ page }) => {
  assert.equal(await page.evaluate(() => demo.subscriptions), 1);
  await page.evaluate(() => demo.card.remove());
  assert.equal(await page.evaluate(() => demo.subscriptions), 0);
  await page.evaluate(() => document.querySelector("main").append(demo.card));
  assert.equal(await page.evaluate(() => demo.subscriptions), 1);
});

test("both editors accept the same whole acceleration percentages as YAML", async ({ page }) => {
  const fields = await page.evaluate(() => ["hybrid", "mini"].map(type => {
    const editor = document.createElement(`volcano-${type}-card-editor`);
    editor.setConfig({ device: "volcano-one", temperature_acceleration: 75 });
    editor.hass = demo.hass;
    const form = editor.shadowRoot.querySelector("ha-form");
    const field = form.schema.find(f => f.name === "temperature_acceleration");
    return [field.selector.number.step, form.data.temperature_acceleration];
  }));
  assert.deepEqual(fields, [[1, 75], [1, 75]]);
});

test("visual editor needs only a device, and preserves unrelated card options", async ({ page }) => {
  const result = await page.evaluate(async () => {
    let loadedForm = false;
    window.loadCardHelpers = async () => ({ createCardElement: () => ({ constructor: { getConfigElement: async () => {
      loadedForm = true;
      customElements.define("ha-form", class extends HTMLElement {});
    } } }) });
    const editor = await customElements.get("volcano-hybrid-card").getConfigElement();
    editor.setConfig({ type: "custom:volcano-hybrid-card", device: "volcano-one", temperature_unit: "F", colors: { current_temperature: "#abcdef" }, grid_options: { columns: 12 } });
    editor.hass = demo.hass;
    const form = editor.shadowRoot.querySelector("ha-form");
    let changed;
    editor.addEventListener("config-changed", event => { changed = event.detail.config; });
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { device: "volcano-two", temperature_unit: "F" } } }));
    return { loadedForm, schema: form.schema, changed, stub: customElements.get("volcano-hybrid-card").getStubConfig(demo.hass) };
  });
  assert.equal(result.schema[0].selector.device.filter.integration, "volcano_integration");
  assert.deepEqual(result.schema.find(field => field.name === "show_auto_standby").selector, { boolean: {} });
  assert.equal(result.loadedForm, true);
  assert.deepEqual(result.stub, { device: "volcano-one" });
  assert.equal(result.changed.device, "volcano-two");
  assert.deepEqual(result.changed.grid_options, { columns: 12 });
  assert.deepEqual(result.changed.colors, { current_temperature: "#abcdef" });
  assert.equal(result.changed.temperature_unit, undefined);
});

test("colour changes and resets preserve other card options", async ({ page }) => {
  const result = await page.evaluate(() => {
    const editor = document.createElement("volcano-hybrid-card-editor");
    const original = { device: "volcano-one", grid_options: { columns: 12 } };
    editor.setConfig(original); editor.hass = demo.hass;
    document.querySelector("main").append(editor);
    let changed;
    editor.addEventListener("config-changed", event => {
      changed = event.detail.config; demo.card.setConfig(changed); editor.setConfig(changed);
    });
    const input = editor.shadowRoot.querySelector('input[name="current_temperature"]');
    input.value = "#33ccff";
    input.dispatchEvent(new Event("input"));
    const fill = getComputedStyle(demo.card.shadowRoot.querySelector("g.current")).fill;
    const sameInput = input === editor.shadowRoot.querySelector('input[name="current_temperature"]');
    const count = editor.shadowRoot.querySelectorAll('input[type="color"]').length;
    editor.shadowRoot.querySelector(".reset-colours").click();
    return { fill, sameInput, count, changed, reset: input.value, defaultFill: getComputedStyle(demo.card.shadowRoot.querySelector("g.current")).fill };
  });
  assert.equal(result.fill, "rgb(51, 204, 255)");
  assert.equal(result.sameInput, true);
  assert.equal(result.count, 28);
  assert.deepEqual(result.changed, { device: "volcano-one", grid_options: { columns: 12 } });
  assert.equal(result.reset, "#ff850c");
  assert.equal(result.defaultFill, "rgb(255, 133, 12)");
});

test("colour overrides apply across the card and reject invalid values", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  const result = await page.evaluate(() => {
    demo.card.setConfig({ device: "volcano-one", colors: {
      screen_top: "#123456", button_background: "#223344", icons: "#55aaff", status_text: "#bbccdd",
    } });
    const root = demo.card.shadowRoot;
    const values = [getComputedStyle(root.querySelector("stop")).stopColor, getComputedStyle(root.querySelector(".key")).fill,
      getComputedStyle(root.querySelector(".bluetooth-icon")).stroke, getComputedStyle(root.querySelector(".status")).color];
    const errors = [];
    for (const colors of ["red", [], { current_temperature: "url(https://example.com)" }, { invalid: "#112233" }]) {
      try { demo.card.setConfig({ device: "volcano-one", colors }); } catch { errors.push(true); }
    }
    return { values, errors };
  });
  assert.deepEqual(result.values, ["rgb(18, 52, 86)", "rgb(34, 51, 68)", "rgb(85, 170, 255)", "rgb(187, 204, 221)"]);
  assert.equal(result.errors.length, 4);
});

test("YAML validates acceleration, switches and workflow targets", async ({ page }) => {
  const result = await page.evaluate(() => {
    const invalid = [{ temperature_acceleration: -1 }, { temperature_acceleration: 301 }, { temperature_acceleration: "100" },
      { temperature_acceleration: 1.5 }, { show_vibration: "false" }, { stop_all_entities: "script.test" },
      { stop_all_entities: ["all"] }, { stop_all_entities: ["switch.test"] }, { stop_all_entities: [null] }];
    const rejected = invalid.filter(config => {
      try { demo.card.setConfig({ device: "volcano-one", ...config }); return false; } catch { return true; }
    }).length;
    const selected = Array.from({ length: 100 }, (_, i) => `script.workflow_${i}`);
    const config = { device: "volcano-one", temperature_acceleration: 0, stop_all_entities: [...selected, selected[0]] };
    demo.card.setConfig(config);
    return { rejected, count: demo.card._config.stop_all_entities.length, original: config.stop_all_entities.length };
  });
  assert.deepEqual(result, { rejected: 9, count: 100, original: 101 });
});

test("the visual editor preserves YAML options and colours", async ({ page }) => {
  const result = await page.evaluate(() => {
    const editor = document.createElement("volcano-hybrid-card-editor");
    editor.setConfig({ device: "volcano-one", colors: { icons: "#aabbcc" }, grid_options: { columns: 6 } }); editor.hass = demo.hass;
    const form = editor.shadowRoot.querySelector("ha-form");
    const defaults = structuredClone(form.data);
    let changed;
    editor.addEventListener("config-changed", event => { changed = event.detail.config; });
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { ...form.data,
      show_stop_all: true, show_brightness: true, temperature_acceleration: 200, stop_all_entities: ["script.bag", "automation.timer"] } } }));
    editor.setConfig(changed);
    return { defaults, changed, data: form.data, selector: form.schema.at(-1).selector,
      helper: form.computeHelper({ name: "stop_all_entities" }) };
  });
  assert.equal(result.defaults.temperature_acceleration, 100);
  assert.equal(result.defaults.show_stop_all, false);
  assert.deepEqual(result.defaults.stop_all_entities, []);
  assert.equal(result.changed.temperature_acceleration, 200);
  assert.equal(result.data.show_brightness, true);
  assert.deepEqual(result.changed.colors, { icons: "#aabbcc" });
  assert.deepEqual(result.changed.grid_options, { columns: 6 });
  assert.deepEqual(result.selector.entity, { multiple: true, filter: { domain: ["script", "automation"] } });
  assert.match(result.helper, /Stop all.*scripts and automations.*before turning off heat and air/);
  assert.match(result.helper, /Automations stay enabled and Bluetooth stays connected/);
});

test("the editor explains device units and hidden scripts", async ({ page }) => {
  const hints = await page.evaluate(() => {
    const editor = document.createElement("volcano-hybrid-card-editor");
    editor.setConfig({ device: "volcano-one", show_script_buttons: true, show_temperature_presets: true });
    editor.hass = demo.hass;
    const root = editor.shadowRoot;
    const form = root.querySelector("ha-form");
    return {
      unit: root.querySelector("p").textContent,
      range: form.computeHelper({ name: "show_temperature_presets" }),
      scripts: root.querySelector(".script-buttons-editor p").textContent,
      empty: root.querySelector(".script-editor-empty").textContent,
      selector: form.computeLabel({ name: "stop_all_entities" }),
    };
  });
  assert.match(hints.unit, /device page.*Configuration → Device temperature unit/);
  assert.match(hints.range, /170–230 °C.*338–446 °F/);
  assert.match(hints.scripts, /Hiding a button won’t remove the script from Stop all/);
  assert.ok(hints.empty.includes(hints.selector));
});
