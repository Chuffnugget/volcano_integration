const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");
const { mountMini } = require("./browser.cjs");

test("the same resource registers both card types once", async ({ page }) => {
  const result = await page.evaluate(async () => {
    await import("/card.js?v=reload");
    const Mini = customElements.get("volcano-mini-card");
    const names = window.customCards.map(c => c.type).sort();
    const links = window.customCards.map(c => new URL(c.documentationURL).hash).sort();
    return { names, links, stub: Mini.getStubConfig(demo.hass) };
  });
  assert.deepEqual(result.names, ["volcano-hybrid-card", "volcano-mini-card"]);
  assert.deepEqual(result.links, ["#hybrid-dashboard-card", "#volcano-mini"]);
  assert.equal(result.stub.device, "volcano-one");
  const card = await mountMini(page);
  for (const selector of ["button.power", "button.heat", "button.air", ".mini-range", "button.decrease", "button.increase"]) {
    assert.ok(await card.locator(selector).isVisible(), selector);
  }
  assert.equal(await card.locator(".tag:visible").count(), 2);
  assert.equal(await card.locator("g.target path").first().evaluate(el => getComputedStyle(el).stroke), "none");
  assert.equal(await card.locator(".extras").isVisible(), false);
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("Mini editor round trips layout, colours and unrelated YAML through the live preview", async ({ page }) => {
  const card = await mountMini(page);
  const result = await page.evaluate(async () => {
    customElements.define("ha-form", class extends HTMLElement {});
    const editor = await demo.card.constructor.getConfigElement();
    editor.setConfig({
      type: "custom:volcano-mini-card", device: "volcano-one", grid_options: { columns: 6 },
      colors: { bluetooth_connected: "#abc123" }, show_button_icons: false,
    });
    editor.hass = demo.hass;
    document.querySelector("main").append(editor);
    const form = editor.shadowRoot.querySelector("ha-form");
    const defaults = structuredClone(form.data);
    editor.addEventListener("config-changed", event => {
      editor.setConfig(event.detail.config);
      demo.card.setConfig(event.detail.config);
    });
    const value = { ...form.data, show_button_text: false, show_temperature_labels: false,
      slider_min: 170, slider_max: 210, show_temperature_buttons: false };
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value } }));
    const input = editor.shadowRoot.querySelector("input[name=slider_fill]");
    input.value = "#336699";
    input.dispatchEvent(new Event("input"));
    const changed = structuredClone(demo.card._config);
    editor.shadowRoot.querySelector(".reset-colours").click();
    return { name: editor.localName, fields: form.schema.map(f => f.name),
      colours: [...editor.shadowRoot.querySelectorAll("input[type=color]")].map(n => n.name),
      defaults, changed, reset: demo.card._config };
  });
  assert.equal(result.name, "volcano-mini-card-editor");
  for (const field of ["show_device_name", "show_bluetooth", "show_heat", "show_air", "show_button_icons",
    "show_button_text", "show_temperature_labels", "show_status", "show_temperature_slider",
    "show_temperature_buttons", "slider_min", "slider_max", "dim_target", "seven_segment",
    "temperature_acceleration", "show_auto_standby", "stop_all_entities"]) {
    assert.ok(result.fields.includes(field), field);
  }
  for (const colour of ["slider_fill", "slider_track", "slider_thumb", "slider_thumb_border",
    "temperature_labels", "temperature_divider", "bluetooth_connected", "bluetooth_disconnected"]) {
    assert.ok(result.colours.includes(colour), colour);
  }
  assert.equal(result.defaults.slider_min, 40);
  assert.equal(result.defaults.slider_max, 230);
  assert.equal(result.defaults.temperature_acceleration, 100);
  assert.deepEqual(result.changed.colors, { bluetooth_connected: "#abc123", slider_fill: "#336699" });
  assert.equal(result.changed.show_button_icons, true);
  assert.equal("show_bluetooth" in result.changed, false);
  assert.equal("seven_segment" in result.changed, false);
  assert.equal(result.reset.colors, undefined);
  assert.deepEqual(result.reset.grid_options, { columns: 6 });
  assert.equal(result.reset.type, "custom:volcano-mini-card");
  assert.equal(await card.locator(".tag:visible").count(), 0);
  assert.equal(await card.locator(".increase").isVisible(), false);
  assert.equal(await card.locator(".mini-range").getAttribute("min"), "170");
  assert.equal(await card.locator(".mini-range").getAttribute("max"), "210");
});

test("Mini rejects invalid ranges, unlabelled controls and unsafe colour values", async ({ page }) => {
  await mountMini(page);
  const accepted = await page.evaluate(() => [
    { slider_min: 39 }, { slider_max: 231 }, { slider_min: 180, slider_max: 180 },
    { slider_min: 200, slider_max: 170 }, { slider_min: "170" }, { slider_max: 190.5 },
    { show_temperature_slider: "false" }, { dim_target: 0 }, { seven_segment: "true" },
    { show_button_icons: false, show_button_text: false }, { colors: { slider_fill: "url(x)" } },
  ].filter(options => {
    try { demo.card.setConfig({ device: "volcano-one", ...options }); return true; }
    catch { return false; }
  }));
  assert.deepEqual(accepted, []);
});

test("a compact Mini still accepts direct target entry and respects the Volcano unit", async ({ page }) => {
  const card = await mountMini(page, { show_bluetooth: false, show_heat: false, show_air: false,
    show_temperature_slider: false, show_temperature_buttons: false, seven_segment: false });
  await page.evaluate(() => demo.setDeviceUnit("F"));
  assert.equal(await card.locator(".trackrow").isVisible(), false);
  assert.equal(await card.locator("button.power:visible,button.heat:visible,button.air:visible").count(), 0);
  await card.locator(".target-edit").click();
  await card.locator("#temperature-entry").fill("365");
  await card.locator("#temperature-entry").press("Enter");
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
    { entity_id: "number.renamed_target", value: 185 },
  ]);
  assert.match(await card.locator(".temperatures").textContent(), /365/);
});

test("Mini Bluetooth and output buttons stay bound to the selected device", async ({ page, switchToSecondDevice }) => {
  const card = await mountMini(page, { show_button_text: false });
  await switchToSecondDevice();
  // The fixture normally reports command confirmations on the first Volcano.
  await page.evaluate(() => { for (const key of Object.keys(demo.ids)) demo.ids[key] += "_2"; });
  for (const role of ["heat", "air", "power"]) await card.locator("button." + role).click();
  assert.ok(await card.locator("button.heat").isDisabled());
  await card.locator("button.power").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => [c.service, c.data.device_id])), [
    ["heat_on", "volcano-two"], ["pump_on", "volcano-two"],
    ["disconnect", "volcano-two"], ["connect", "volcano-two"],
  ]);
});

test("Mini offers a way to stop a hidden heater or pump, even with extras collapsed", async ({ page }) => {
  const card = await mountMini(page, {
    show_air: false, show_heat: false, show_stop_all: true, collapse_extras: true,
  });
  const stop = card.locator(".stop-outputs");
  assert.equal(await stop.isVisible(), false);
  for (const role of ["heat", "air"]) {
    await page.evaluate(role => demo.update(role, "ON"), role);
    assert.ok(await stop.isVisible());
    await stop.click();
    await stop.waitFor({ state: "hidden" });
  }
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all", "stop_all"]);
});

test("a timed run with Air hidden can be stopped before the first pump report", async ({ page }) => {
  const card = await mountMini(page, { show_air: false, show_timed_pump: true });
  await page.evaluate(() => { demo.pauseServices = ["run_pump"]; });
  await card.locator(".run-pump").click();
  const stop = card.locator(".stop-outputs");
  assert.ok(await stop.isVisible());
  await stop.click();
  await page.evaluate(() => demo.resumeServices.run_pump());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump", "stop_all"]);
});

test("hiding status messages keeps the setup prompt visible", async ({ page }) => {
  const card = await mountMini(page, { device: "", show_status: false });
  const status = card.locator(".status");
  assert.ok(await status.isVisible());
  assert.match(await status.textContent(), /Select your Volcano device/);
});

test("hiding status messages keeps errors visible", async ({ page }) => {
  const card = await mountMini(page, { show_status: false });
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  assert.equal(await card.locator(".status").isVisible(), false);
  await page.evaluate(() => { demo.failure = "Device out of range"; });
  await card.locator("button.power").click();
  assert.ok(await card.locator(".status").isVisible());
  assert.match(await card.locator(".status").textContent(), /Device out of range/);
});

test("a hidden Bluetooth button leaves a registry retry without connecting or disconnecting", async ({ page }) => {
  const card = await mountMini(page, { show_bluetooth: false, show_status: false });
  const retry = card.locator(".retry-controls");
  assert.ok(await retry.isHidden());
  await page.evaluate(() => { demo.registryFailure = true; demo.registryChanged(); });
  await retry.waitFor();
  assert.ok(await card.locator(".power").isHidden());
  assert.ok(await card.locator(".increase").isDisabled());
  await page.evaluate(() => { demo.registryFailure = false; demo.update("current", "190"); });
  await retry.click();
  await retry.waitFor({ state: "hidden" });
  assert.ok(await card.locator(".increase").isEnabled());
  assert.ok(await card.locator(".power").isHidden());
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

for (const state of ["starting", "running"]) {
  test(`Mini can stop only the ${state} timed pump when Air is hidden`, async ({ page }) => {
    const card = await mountMini(page, { show_air: false, show_timed_pump: true });
    await page.evaluate(() => { demo.update("heat", "ON"); demo.pauseServices = ["run_pump"]; });
    await card.locator(".run-pump").click();
    if (state === "running") await page.evaluate(() => demo.update("air", "ON"));
    assert.doesNotMatch(await card.locator(".pump-note").textContent(), /Use AIR/);
    await card.locator(".stop-pump").click();
    await page.evaluate(() => demo.resumeServices.run_pump());
    await card.locator(".run-pump").waitFor();
    assert.equal(await card.locator(".heat").getAttribute("aria-pressed"), "true");
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump", "pump_off"]);
  });
}

for (const missingStatus of [false, true]) {
  test(`failed shutdown keeps both stop controls ${missingStatus ? "after losing Pump Status" : "before the first ON"}`, async ({ page }) => {
    const card = await mountMini(page, { show_air: false, show_timed_pump: true, show_bluetooth: false });
    await page.evaluate(() => {
      demo.pauseServices = ["run_pump"];
      demo.failures = { stop_all: "Shutdown rejected" };
    });
    await card.locator(".run-pump").click();
    if (missingStatus) {
      await page.evaluate(() => {
        demo.update("air", "ON");
        demo.registry.find(item => item.entity_id === demo.ids.air).disabled_by = "user";
        demo.registryChanged();
      });
      await page.waitForFunction(() => !demo.card._loading);
    }
    await card.locator(".stop-outputs").click();
    assert.match(await card.locator(".status").textContent(), /Shutdown rejected/);
    assert.ok(await card.locator(".stop-outputs").isVisible());
    assert.ok(await card.locator(".run-pump").isHidden());
    assert.ok(await card.locator(".stop-pump").isVisible());
    await card.locator(".stop-pump").click();
    await page.evaluate(() => demo.resumeServices.run_pump());
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump", "stop_all", "pump_off"]);
  });
}

test("releasing Stop pump after a manual restart cannot stop the new run", async ({ page }) => {
  const card = await mountMini(page, { show_air: false, show_timed_pump: true });
  await page.evaluate(() => { demo.pauseServices = ["run_pump"]; });
  await card.locator(".run-pump").click();
  await page.evaluate(() => demo.update("air", "ON"));
  await card.locator(".stop-pump").hover();
  await page.mouse.down();
  await page.evaluate(() => {
    demo.update("air", "OFF");
    demo.update("air", "ON");
    demo.resumeServices.run_pump();
  });
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump"]);
});

test("Mini shares optional controls and Stop all includes hidden scripts", async ({ page, enableScriptButtons }) => {
  const card = await mountMini(page);
  await enableScriptButtons({ type: "custom:volcano-mini-card", collapse_extras: true,
    show_temperature_presets: true, show_brightness: true, show_auto_shutoff: true, show_auto_standby: true,
    show_vibration: true, show_timed_pump: true, show_connection_diagnostics: true, show_stop_all: true,
    script_buttons: [{ entity: "script.cool", show: false }, { entity: "script.cleanup" }] });
  assert.equal(await card.locator(".extras").isVisible(), false);
  await card.locator(".extras-toggle").click();
  for (const row of ["presets", "brightness", "shutoff", "standby", "vibration", "pump", "diagnostics", "scripts", "stop"]) {
    assert.ok(await card.locator("." + row + "-row").isVisible(), row);
  }
  assert.deepEqual(await card.locator(".script-run").evaluateAll(nodes => nodes.map(n => n.dataset.entity)),
    ["script.cleanup", "script.session"]);
  await card.locator(".stop-all").click();
  assert.deepEqual(await page.evaluate(() => demo.calls[0].data.entity_id),
    ["script.session", "automation.timer", "script.cool", "script.cleanup"]);
});

test("Mini keeps long device names, labels and both digit styles inside a phone-width card", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  const card = await mountMini(page, { show_device_name: true });
  const name = "<b>Kitchen Volcano</b> " + "x".repeat(80);
  await page.evaluate(name => {
    demo.hass.devices["volcano-one"].name_by_user = name;
    demo.setDeviceUnit("F");
  }, name);
  assert.equal(await card.locator(".nametag").textContent(), name);
  assert.equal(await card.locator(".nametag b").count(), 0);
  for (const seven_segment of [true, false]) {
    await page.evaluate(seven_segment => demo.card.setConfig({ ...demo.card._config, seven_segment }), seven_segment);
    await page.waitForFunction(() => !demo.card._loading);
    const overflow = await card.locator("ha-card,.strip,.trackrow,.lcd,.nametag").evaluateAll(nodes =>
      nodes.filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.className || n.localName));
    assert.deepEqual(overflow, []);
  }
});

test("a held Mini + accelerates and releases on its displayed target", async ({ page }) => {
  const card = await mountMini(page);
  await page.clock.install();
  const button = card.locator("button.increase");
  const values = [];
  for (const temperature_acceleration of [0, 300]) {
    await page.evaluate(temperature_acceleration => {
      demo.update("target", "80");
      demo.card.setConfig({ device: "volcano-one", temperature_acceleration });
    }, temperature_acceleration);
    const box = await button.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.clock.runFor(2500);
    await page.mouse.up();
    await page.clock.runFor(500);
    const target = Number(await card.locator("g.target").getAttribute("data-value"));
    assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), target);
    values.push(target);
  }
  assert.ok(values[0] > 81 && values[1] > values[0]);
});
