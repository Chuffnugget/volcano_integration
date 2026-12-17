const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

test("changing devices cancels a pending tap on the target", async ({
  page, button, holdButton, switchToSecondDevice, temperatureDialog,
}) => {
  await holdButton("target-edit");
  await switchToSecondDevice();
  await page.mouse.up();
  assert.equal(await temperatureDialog().isVisible(), false);
  await button("target-edit").press("Enter");
  assert.equal(await temperatureDialog().isVisible(), true);
});

for (const change of ["Stop all", "reconnect", "target rename", "unrelated refresh"]) {
  test(`preset press across ${change}`, async ({ page, button, enablePresets, holdButton, presetButton }) => {
    await page.setViewportSize({ width: 440, height: 1500 });
    await enablePresets({ show_stop_all: true });
    await holdButton('temperature-preset[data-celsius="230"]');
    if (change === "Stop all") {
      await button("stop-all").press("Enter");
      await page.waitForFunction(() => !demo.card._stopping);
    } else if (change === "reconnect") {
      await page.evaluate(() => {
        demo.update("connection", "DISCONNECTED");
        demo.update("target", "170");
        demo.update("connection", "CONNECTED");
      });
    } else {
      await page.evaluate(change => {
        if (change === "target rename") {
          const old = demo.ids.target;
          demo.ids.target = "number.new_target";
          demo.registry.find(e => e.entity_id === old).entity_id = demo.ids.target;
          demo.hass.states[demo.ids.target] = demo.hass.states[old];
          delete demo.hass.states[old];
        }
        demo.registryChanged();
      }, change);
      await page.waitForFunction(() => !demo.card._loading);
    }
    await page.mouse.up();
    const expected = change === "Stop all" ? ["stop_all"] : change === "unrelated refresh" ? ["set_value"] : [];
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), expected);
    if (change !== "unrelated refresh") await presetButton(230).click();
    assert.equal(await page.evaluate(() => demo.hass.states[demo.ids.target].state), "230");
  });
}

const refreshChanges = ["unrelated", "renamed", "failed", "unit", "panel", "Stop all", "timeout"];
for (const [input, change] of refreshChanges.flatMap(change => [["pointer", change], ["Space", change]])) {
  test(`preset ${input} released during a pending registry lookup: ${change}`, async ({
    page, button, enablePresets, holdButton, presetButton,
  }) => {
    await page.setViewportSize({ width: 440, height: 1500 });
    if (change === "timeout") await page.clock.install();
    await enablePresets({ show_stop_all: true });
    if (input === "Space") {
      await presetButton(185).focus();
      await page.keyboard.down("Space");
    } else await holdButton('temperature-preset[data-celsius="185"]');
    await page.evaluate(() => {
      demo.hass.callWS = () => new Promise((resolve, reject) => {
        demo.finishLookup = failed => failed ? reject(new Error("Offline")) : resolve(demo.registry);
      });
      demo.registryChanged();
    });
    await page.waitForFunction(() => demo.finishLookup !== undefined);
    if (input === "Space") await page.keyboard.up("Space");
    else await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
    assert.ok(await presetButton(190).isDisabled());
    assert.ok(await presetButton(185).isDisabled());
    if (change === "Stop all") await button("stop-all").press("Enter");
    if (change === "timeout") await page.clock.runFor(5100);
    await page.evaluate(change => {
      if (change === "renamed") {
        demo.registry.find(entry => entry.entity_id === demo.ids.target).entity_id = "number.other";
        demo.hass.states["number.other"] = demo.hass.states[demo.ids.target];
      }
      if (change === "unit") demo.setDeviceUnit("F");
      if (change === "panel") demo.update("target", "175");
      demo.finishLookup(change === "failed");
    }, change);
    await page.waitForFunction(() => !demo.card._loading);
    const calls = await page.evaluate(() => demo.calls);
    if (change === "unrelated") {
      assert.deepEqual(calls, [{
        domain: "number", service: "set_value", data: { entity_id: "number.renamed_target", value: 185 },
      }]);
    } else {
      assert.deepEqual(calls.map(call => call.service), change === "Stop all" ? ["stop_all"] : []);
    }
  });
}

test("a preset queued during a registry lookup survives confirmation of the previous target", async ({
  page, button, enablePresets, presetButton,
}) => {
  await enablePresets();
  await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
  await button("increase").click();
  await presetButton(185).focus();
  await page.keyboard.down("Space");
  await page.evaluate(() => {
    demo.hass.callWS = () => new Promise(resolve => { demo.finishLookup = () => resolve(demo.registry); });
    demo.registryChanged();
  });
  await page.keyboard.up("Space");
  await page.evaluate(() => { demo.pauseServices = []; demo.resumeServices.set_value(); });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.value)), [181]);
  await page.evaluate(() => demo.finishLookup());
  await page.waitForFunction(() => !demo.card._loading);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.value)), [181, 185]);
});

for (const deviceUnit of ["C", "F"]) {
  for (const entityUnit of ["C", "F"]) {
    test(`presets and typed targets use ${deviceUnit} with an HA entity in ${entityUnit}`, async ({
      page, button, stateText, enablePresets, presetButton, temperatureInput, temperatureDialog,
    }) => {
      await enablePresets();
      await page.evaluate(({ deviceUnit, entityUnit }) => {
        demo.setDeviceUnit(deviceUnit);
        demo.hass.config.unit_system.temperature = deviceUnit === "C" ? "°F" : "°C";
        const f = entityUnit === "F";
        demo.update("target", f ? "356" : "180", { unit_of_measurement: `°${entityUnit}`, min: f ? 104 : 40, max: f ? 446 : 230 });
      }, { deviceUnit, entityUnit });
      assert.equal(await presetButton(185).locator(".preset-value").textContent(), deviceUnit === "F" ? "365 °F" : "185 °C");
      await presetButton(185).click();
      assert.deepEqual(await page.evaluate(() => demo.calls[0]), {
        domain: "number", service: "set_value", data: { entity_id: "number.renamed_target", value: entityUnit === "F" ? 365 : 185 },
      });
      assert.equal(await presetButton(185).getAttribute("aria-pressed"), "true");
      await button("target-edit").click();
      assert.equal(await temperatureInput().inputValue(), deviceUnit === "F" ? "365" : "185");
      assert.equal(await temperatureInput().getAttribute("min"), deviceUnit === "F" ? "104" : "40");
      assert.equal(await temperatureInput().getAttribute("max"), deviceUnit === "F" ? "446" : "230");
      await temperatureInput().fill(deviceUnit === "F" ? "361" : "191");
      await temperatureInput().press("Enter");
      assert.equal(await temperatureDialog().isVisible(), false);
      const expected = deviceUnit === "F" ? (entityUnit === "F" ? 361 : 182.7778) : (entityUnit === "F" ? 375.8 : 191);
      assert.equal(await page.evaluate(() => demo.calls[1].data.value), expected);
      assert.match(await stateText(), new RegExp(`Target temperature: ${deviceUnit === "F" ? 361 : 191} degrees`));
      assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    });
  }
}

test("presets step by 5 °C or 9 °F while buttons step by one degree", async ({
  page, button, stateText, enablePresets, presetButton,
}) => {
  await enablePresets();
  assert.deepEqual(await page.locator("volcano-hybrid-card .preset-value").allTextContents(), Array.from({ length: 13 }, (_, i) => `${170 + i * 5} °C`));
  await presetButton(230).click();
  assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), 230);
  assert.equal(await button("increase").isDisabled(), true);
  await page.evaluate(() => demo.setDeviceUnit("F"));
  assert.deepEqual(await page.locator("volcano-hybrid-card .preset-value").allTextContents(), Array.from({ length: 13 }, (_, i) => `${338 + i * 9} °F`));
  await presetButton(170).click();
  assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), 170);
  await button("increase").click();
  assert.match(await stateText(), /Target temperature: 339 degrees Fahrenheit/);
  assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), 170.5556);
});

test("blank, fractional and out-of-range targets send no command", async ({
  page, button, temperatureInput, temperatureDialog,
}) => {
  await button("target-edit").click();
  for (const value of ["", "170.6", "39", "231", "240"]) {
    await temperatureInput().fill(value);
    await temperatureDialog().locator('button[type="submit"]').click();
    assert.equal(await temperatureDialog().isVisible(), true);
    assert.match(await page.locator("volcano-hybrid-card .temperature-entry-error").textContent(), /whole number from 40 to 230 °C/);
  }
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
  await temperatureInput().fill("40");
  await temperatureInput().press("Enter");
  assert.equal(await page.evaluate(() => demo.calls[0].data.value), 40);
  await page.evaluate(() => demo.setDeviceUnit("F"));
  await button("target-edit").click();
  await temperatureInput().fill("447");
  await temperatureInput().press("Enter");
  assert.match(await page.locator("volcano-hybrid-card .temperature-entry-error").textContent(), /104 to 446 °F/);
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
});

test("drafts survive updates and can be cancelled", async ({ page, button, temperatureInput, temperatureDialog }) => {
  await button("target-edit").click();
  await temperatureInput().fill("205");
  await page.evaluate(() => { demo.update("current", "181"); demo.update("target", "190"); });
  assert.equal(await temperatureInput().inputValue(), "205");
  await button("temperature-cancel").click();
  assert.equal(await temperatureDialog().isVisible(), false);
  assert.equal(await button("target-edit").evaluate(el => el.getRootNode().activeElement === el), true);
  await button("target-edit").click();
  assert.equal(await temperatureInput().inputValue(), "190");
  await page.keyboard.press("Escape");
  assert.equal(await temperatureDialog().isVisible(), false);
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

for (const change of ["unit", "entity_unit", "disconnect", "device", "remove"]) {
  test(`a ${change} change cancels typed entry without reinterpreting the value`, async ({
    page, button, temperatureInput,
  }) => {
    await button("target-edit").click();
    await temperatureInput().fill("200");
    await page.evaluate(change => {
      if (change === "unit") demo.setDeviceUnit("F");
      if (change === "entity_unit") demo.update("target", "356", { unit_of_measurement: "°F", min: 104, max: 446 });
      if (change === "disconnect") demo.update("connection", "DISCONNECTED");
      if (change === "device") demo.card.setConfig({ device: "volcano-two" });
      if (change === "remove") demo.card.remove();
      demo.card._submitTemperatureEntry();
    }, change);
    assert.equal(await page.evaluate(() => demo.card.shadowRoot.querySelector("dialog").open), false);
    assert.equal(await page.evaluate(() => demo.calls.length), 0);
  });
}

test("only the latest typed or preset target is sent next", async ({
  page, button, stateText, enablePresets, presetButton, temperatureInput,
}) => {
  await enablePresets();
  await page.evaluate(() => { demo.pause = true; });
  await presetButton(190).click();
  await presetButton(205).click();
  await button("target-edit").click();
  await temperatureInput().fill("212");
  await temperatureInput().press("Enter");
  assert.match(await stateText(), /Target temperature: 212 degrees Celsius/);
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await page.evaluate(() => { demo.pause = false; demo.resume(); });
  await page.waitForFunction(() => demo.calls.length === 2 && !demo.card._busy);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [190, 212]);
  await page.evaluate(() => { demo.failure = "Bluetooth write failed"; });
  await presetButton(230).click();
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Bluetooth write failed/);
  assert.match(await stateText(), /Target temperature: 212 degrees Celsius/);
});

test("entry and presets follow device availability and limits", async ({
  page, button, enablePresets, presetButton, temperatureInput,
}) => {
  await enablePresets();
  await page.evaluate(() => demo.setDeviceUnit(null));
  assert.equal(await button("target-edit").isDisabled(), true);
  assert.equal(await presetButton(185).isDisabled(), true);
  await page.evaluate(() => demo.update("target", "180", { temperature_unit_fallback: "C", max: 200 }));
  assert.equal(await presetButton(185).isDisabled(), false);
  assert.equal(await presetButton(205).isDisabled(), true);
  await button("target-edit").click();
  assert.equal(await temperatureInput().getAttribute("max"), "200");
  await page.keyboard.press("Escape");
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  assert.equal(await button("target-edit").isDisabled(), true);
  assert.equal(await presetButton(185).isDisabled(), true);
});

test("invalid preset YAML is rejected", async ({ page }) => {
  const result = await page.evaluate(() => {
    const invalid = [null, "180", [180], [null], [{ temperature: 240 }], [{ temperature: 165 }],
      [{ temperature: 172 }], [{ temperature: 180.5 }], [{ temperature: "180" }],
      [{ temperature: 180, unit: "F" }], [{ temperature: 180, show: "false" }], [{ temperature: 180, name: 5 }],
      [{ temperature: 180 }, { temperature: 180 }]];
    const rejected = invalid.filter(temperature_presets => {
      try { demo.card.setConfig({ device: "volcano-one", temperature_presets }); return false; } catch { return true; }
    }).length;
    let collapseRejected = false;
    try { demo.card.setConfig({ device: "volcano-one", collapse_extras: "true" }); } catch { collapseRejected = true; }
    return { rejected, collapseRejected };
  });
  assert.deepEqual(result, { rejected: 13, collapseRejected: true });
});

test("preset names, visibility and collapse settings survive a YAML round trip", async ({
  page, openEditor, enablePresets, presetButton,
}) => {
  await enablePresets({ temperature_presets: [{ temperature: 195, name: "Finish" }, { temperature: 180 }] });
  await openEditor();
  const row = temperature => page.locator(`volcano-hybrid-card-editor .preset-editor-row[data-celsius="${temperature}"]`);
  const all = page.locator("volcano-hybrid-card-editor .preset-select-all input");
  for (const [celsius, fahrenheit] of [[170, 338], [180, 356], [230, 446]]) {
    const label = `${celsius} °C / ${fahrenheit} °F`;
    assert.equal(await row(celsius).locator("label").textContent(), label);
    assert.ok(await row(celsius).getByRole("checkbox", { name: label }).isVisible());
    assert.ok(await row(celsius).getByRole("textbox", { name: `Name for ${label} preset` }).isVisible());
  }
  assert.deepEqual(await page.locator("volcano-hybrid-card .preset-value").allTextContents(), ["195 °C", "180 °C"]);
  assert.equal(await all.evaluate(el => el.indeterminate), true);
  await row(180).locator('input[type="text"]').fill("Start");
  assert.equal(await presetButton(180).locator(".preset-name").textContent(), "Start");
  await row(195).locator('input[type="checkbox"]').uncheck();
  assert.equal(await presetButton(195).count(), 0);
  await all.check();
  assert.equal(await page.locator("volcano-hybrid-card .temperature-preset").count(), 13);
  await all.uncheck();
  assert.equal(await page.locator("volcano-hybrid-card .presets-empty").isVisible(), true);
  await row(180).locator('input[type="checkbox"]').check();
  assert.equal(await presetButton(180).locator(".preset-name").textContent(), "Start");
  await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { ...form.data, collapse_extras: true } } }));
  });
  assert.equal(await page.evaluate(() => editedConfig.collapse_extras), true);
  assert.deepEqual(await page.evaluate(() => editedConfig.colors), { icons: "#aabbcc" });
  assert.deepEqual(await page.evaluate(() => editedConfig.grid_options), { columns: 6 });
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("collapsed controls show the running script count", async ({
  page, button, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons({ collapse_extras: true, show_temperature_presets: true, show_stop_all: true });
  assert.equal(await page.locator("volcano-hybrid-card .extras").isVisible(), false);
  assert.equal(await button("extras-toggle").getAttribute("aria-expanded"), "false");
  assert.equal(await page.evaluate(() => demo.card.getCardSize()), 4);
  await button("extras-toggle").click();
  assert.equal(await page.locator("volcano-hybrid-card .extras").isVisible(), true);
  await scriptButton("script.session").click();
  await page.evaluate(() => demo.update("current", "181"));
  assert.equal(await button("extras-toggle").getAttribute("aria-expanded"), "true");
  await button("extras-toggle").click();
  assert.match(await button("extras-toggle").textContent(), /1 script running/);
  assert.equal(await page.evaluate(() => demo.hass.states["script.session"].state), "on");
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await button("extras-toggle").focus(); await page.keyboard.press("Enter");
  await scriptButton("script.session").click();
  assert.equal(await button("extras-toggle").textContent(), "Extra controls");
  await page.evaluate(() => demo.card.setConfig({ device: "volcano-one", collapse_extras: true }));
  assert.equal(await button("extras-toggle").isVisible(), false);
  assert.equal(await page.locator("volcano-hybrid-card .extras").isVisible(), false);
});

test("presets, editor and target dialog fit the screen", async ({
  page, button, enableScriptButtons, openEditor, temperatureDialog,
}) => {
  await enableScriptButtons({ show_brightness: true, show_auto_shutoff: true, show_vibration: true, show_stop_all: true,
    show_temperature_presets: true, collapse_extras: true, temperature_presets: [
      { temperature: 170, name: "Warm up" }, { temperature: 185, name: "Session" }, { temperature: 200 }, { temperature: 215 }, { temperature: 230 },
    ] });
  await page.evaluate(() => { demo.hass.states["script.session"].state = "on"; demo.card.hass = demo.hass; });
  await button("extras-toggle").click();
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await page.setViewportSize({ width: 360, height: 1000 });
  await page.evaluate(() => demo.setDeviceUnit("F"));
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await openEditor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await button("target-edit").click();
  const bounds = await temperatureDialog().boundingBox();
  assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= 360);
  assert.ok(bounds.y >= 0 && bounds.y + bounds.height <= 1000);
  await page.keyboard.press("Escape");
});

test("preset names render as plain text", async ({ page, enablePresets, presetButton }) => {
  const name = '<img src=x onerror="window.badPreset=true">';
  await enablePresets({ temperature_presets: [{ temperature: 180, name }] });
  assert.ok((await presetButton(180).textContent()).includes(name));
  assert.equal(await presetButton(180).locator("img").count(), 0);
  assert.equal(await page.evaluate(() => Boolean(window.badPreset)), false);
});
