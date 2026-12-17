const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

for (const key of ["Space", "Enter"]) {
  test(`holding ${key} across a unit change needs a fresh temperature press`, async ({ page, button }) => {
    const increase = button("increase");
    await increase.focus();
    await page.keyboard.down(key);
    const before = key === "Enter" ? 1 : 0;
    assert.equal(await page.evaluate(() => demo.calls.length), before);
    await page.evaluate(() => demo.setDeviceUnit("F"));
    await page.keyboard.down(key);
    await page.keyboard.up(key);
    assert.equal(await page.evaluate(() => demo.calls.length), before);
    await increase.press(key);
    assert.equal(await page.evaluate(() => demo.calls.length), before + 1);
    assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), before ? 181.6667 : 180.5556);
  });
}

test("both temperature buttons use the resolved number and honour the bounds", async ({ page, button }) => {
  await button("increase").click();
  await button("decrease").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "number", service: "set_value", data: { entity_id: "number.renamed_target", value: 181 } },
    { domain: "number", service: "set_value", data: { entity_id: "number.renamed_target", value: 180 } },
  ]);
  await page.evaluate(() => demo.update("target", "230"));
  assert.equal(await button("increase").isDisabled(), true);
  await page.evaluate(() => demo.update("target", "40"));
  assert.equal(await button("decrease").isDisabled(), true);
});

test("the current sensor can supply the Celsius fallback without a usable target", async ({
  page, button, stateText,
}) => {
  await page.evaluate(() => {
    demo.setDeviceUnit(null);
    demo.hass.states[demo.ids.target] = { state: "unavailable", attributes: {} };
    demo.update("current", "347", { unit_of_measurement: "°F", temperature_unit_fallback: "C" });
  });
  assert.match(await stateText(), /Current temperature: 175. Target temperature: unavailable degrees Celsius/);
  assert.equal(await button("increase").isDisabled(), true);
  await page.evaluate(() => {
    demo.registry.find(entry => entry.entity_id === demo.ids.target).disabled_by = "user";
    demo.registryChanged();
  });
  await page.waitForFunction(() => !demo.card._loading);
  assert.match(await stateText(), /Current temperature: 175/);
  assert.equal(await button("target-edit").isDisabled(), true);
});

test("device Fahrenheit moves one displayed degree on every press", async ({ page, button, stateText }) => {
  await page.evaluate(() => demo.setDeviceUnit("F"));
  assert.match(await stateText(), /356 degrees Fahrenheit/);
  await button("increase").click();
  const call = await page.evaluate(() => demo.calls[0]);
  assert.equal(call.data.value, 180.5556);
  assert.match(await stateText(), /Target temperature: 357 degrees Fahrenheit/);
  assert.equal(await button("increase").isDisabled(), false);
  await button("decrease").click();
  await button("decrease").click();
  await button("increase").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [180.5556, 180, 179.4444, 180]);
  assert.match(await stateText(), /Target temperature: 356 degrees Fahrenheit/);
});

test("mixed units follow the Volcano’s display", async ({ page, stateText }) => {
  await page.evaluate(() => {
    demo.hass.config.unit_system.temperature = "°F";
    demo.update("current", "356", { unit_of_measurement: "°F" });
  });
  assert.match(await stateText(), /Current temperature: 180. Target temperature: 180 degrees Celsius/);
  await page.evaluate(() => demo.setDeviceUnit("F"));
  assert.match(await stateText(), /Current temperature: 356. Target temperature: 356 degrees Fahrenheit/);
});

test("Fahrenheit number entities receive Fahrenheit commands", async ({ page, button, stateText }) => {
  await page.evaluate(() => {
    demo.card.setConfig({ device: "volcano-one", temperature_unit: "F" });
    demo.setDeviceUnit("F");
    demo.update("target", "356", { unit_of_measurement: "°F", min: 104, max: 446, step: 1.8 });
  });
  await button("increase").click();
  assert.equal(await page.evaluate(() => demo.calls[0].data.value), 357);
  assert.match(await stateText(), /Target temperature: 357 degrees Fahrenheit/);
  assert.equal(await button("decrease").isDisabled(), false);
  await button("decrease").click();
  assert.equal(await page.evaluate(() => demo.calls[1].data.value), 356);
});

for (const [deviceUnit, initial, next, kelvin] of [["C", 180, 181, 454.15], ["F", 356, 357, 453.7056]]) {
  test(`Kelvin entity overrides keep the device's ${deviceUnit} display and step`, async ({
    page, button, stateText,
  }) => {
    await page.evaluate(deviceUnit => {
      demo.update("current", "453.15", { unit_of_measurement: "K", device_temperature_unit: deviceUnit });
      demo.update("target", "453.15", { unit_of_measurement: "K", device_temperature_unit: deviceUnit, min: 313, max: 504 });
    }, deviceUnit);
    assert.ok((await stateText()).includes(`Current temperature: ${initial}. Target temperature: ${initial} `));
    assert.equal(await button("target-edit").isDisabled(), false);
    await button("increase").click();
    assert.equal(await page.evaluate(() => demo.calls[0].data.value), kelvin);
    assert.ok((await stateText()).includes(`Target temperature: ${next} `));
    assert.equal(await button("decrease").isDisabled(), false);
    // HA rounds the entity bounds outwards to 313–504 K.
    await page.evaluate(() => demo.update("target", "503.15"));
    assert.equal(await button("increase").isDisabled(), true);
    assert.equal(await button("decrease").isEnabled(), true);
    await page.evaluate(() => demo.update("target", "313.15"));
    assert.equal(await button("decrease").isDisabled(), true);
    assert.equal(await button("increase").isEnabled(), true);
  });
}

test("implausible readings never wrap to three plausible digits", async ({ page, button, stateText }) => {
  const current = page.locator("volcano-hybrid-card g.current");
  for (const [value, unit] of [["1180", "°C"], ["573", "°F"], ["574", "K"]]) {
    await page.evaluate(([value, unit]) => demo.update("current", value, { unit_of_measurement: unit }), [value, unit]);
    assert.equal(await current.getAttribute("data-value"), "---");
    assert.match(await stateText(), /Current temperature: unavailable. Target temperature: 180/);
  }
  await page.evaluate(() => {
    demo.setDeviceUnit("F");
    demo.update("current", "300", { unit_of_measurement: "°C" });
    demo.update("target", "1180");
  });
  assert.equal(await current.getAttribute("data-value"), "572");
  assert.match(await stateText(), /Current temperature: 572. Target temperature: unavailable/);
  assert.equal(await button("increase").isDisabled(), true);
});

for (const [display, min, max] of [["C", 40, 230], ["F", 104, 446]]) {
  test(`rounded Kelvin endpoints keep ${display} controls available`, async ({ page, button, enableExtras }) => {
    await enableExtras({ show_temperature_presets: true });
    await page.evaluate(display => {
      demo.setDeviceUnit(display);
      demo.update("target", "313.1", { unit_of_measurement: "K", min: 313, max: 504 });
    }, display);
    const digits = () => page.locator("volcano-hybrid-card g.target").getAttribute("data-value");
    assert.equal((await digits()).trim(), String(min));
    assert.equal(await button("decrease").isDisabled(), true);
    assert.equal(await button("target-edit").isEnabled(), true);
    assert.equal(await button("temperature-preset").first().isEnabled(), true);
    await button("increase").click();
    assert.equal((await digits()).trim(), String(min + 1));
    await page.evaluate(() => demo.update("target", "503.2"));
    assert.equal((await digits()).trim(), String(max));
    assert.equal(await button("increase").isDisabled(), true);
    assert.equal(await button("decrease").isEnabled(), true);
    for (const outside of ["313.0", "503.3"]) {
      await page.evaluate(value => demo.update("target", value), outside);
      assert.equal(await digits(), "---");
    }
  });
}

test("invalid targets leave current temperature and OFF available", async ({
  page, button, stateText, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("current", "232");
    demo.update("heat", "ON");
    demo.update("air", "ON");
  });
  for (const [value, unit] of [["0", "°C"], ["230.1", "°C"], ["447", "°F"], ["313", "K"]]) {
    await page.evaluate(([value, unit]) => demo.update("target", value, { unit_of_measurement: unit }), [value, unit]);
    assert.match(await stateText(), /Current temperature: 232. Target temperature: unavailable/);
    assert.equal(await button("increase").isDisabled(), true);
    assert.equal(await button("decrease").isDisabled(), true);
    for (const key of ["heat", "air", "power", "stop-all"]) assert.equal(await button(key).isEnabled(), true);
  }
  await page.evaluate(() => {
    demo.setDeviceUnit("F");
    demo.update("target", "176.7", { unit_of_measurement: "°C" });
  });
  assert.match(await stateText(), /Target temperature: 350 degrees Fahrenheit/);
  assert.equal(await button("increase").isEnabled(), true);
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("target changes stay adjustable while feedback waits for the device", async ({ page, button, stateText }) => {
  await page.evaluate(() => { demo.confirm = false; });
  await button("increase").click();
  assert.equal(await button("increase").isDisabled(), false);
  assert.equal(await button("heat").isDisabled(), true);
  assert.match(await stateText(), /Target temperature: 181/);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "Setting target to 181 °C…");
  await page.evaluate(() => demo.update("target", "181"));
  await page.waitForFunction(() => !demo.card._targetRequest);
  assert.equal(await button("heat").isDisabled(), false);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

for (const [unit, action, readback, displayed, writes] of [
  ["C", "increase", "181", "175", [181, 176]],
  ["F", "decrease", "179.4", "347", [179.4444, 174.4444]],
]) {
  test(`after early confirmation the next °${unit} tap uses the latest target`, async ({ page, button }) => {
    await page.clock.install();
    await page.evaluate(unit => {
      demo.setDeviceUnit(unit);
      demo.pauseServices = ["set_value"];
      demo.confirm = false;
    }, unit);
    await button(action).click();
    await page.evaluate(readback => {
      // HA reports the write, then a panel edit, before returning the service call.
      demo.update("target", readback);
      demo.update("target", "175");
      demo.pauseServices = [];
      demo.resumeServices.set_value();
    }, readback);
    const target = await page.locator("volcano-hybrid-card g.target").getAttribute("data-value");
    await page.evaluate(() => { demo.confirm = true; });
    await button(action).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), writes);
    assert.equal(target, displayed);
    await page.clock.runFor(5100);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  });
}

test("early confirmation of the first tap preserves a queued temperature change", async ({ page, button }) => {
  await page.evaluate(() => { demo.pauseServices = ["set_value"]; demo.confirm = false; });
  await button("increase").click();
  await button("increase").click();
  await page.evaluate(() => {
    demo.update("target", "181");
    demo.update("target", "175");
  });
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await page.evaluate(() => { demo.pauseServices = []; demo.resumeServices.set_value(); });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [181, 182]);
  await page.evaluate(() => demo.update("target", "182"));
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("old card overrides are ignored and no card unit switch remains", async ({ page, button, stateText }) => {
  await page.evaluate(() => demo.card.setConfig({ device: "volcano-one", temperature_unit: "F" }));
  await page.waitForFunction(() => !demo.card.shadowRoot.querySelector("button.increase").disabled);
  assert.match(await stateText(), /180 degrees Celsius/);
  assert.equal(await button("units").count(), 0);
});

test("an unknown device unit disables temperature changes without guessing", async ({ page, button }) => {
  await page.evaluate(() => demo.setDeviceUnit(null));
  assert.equal(await button("increase").isDisabled(), true);
  assert.equal(await button("decrease").isDisabled(), true);
  assert.equal(await button("heat").isDisabled(), false);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /temperature unit unavailable/);
  assert.equal(await page.locator("volcano-hybrid-card .unit.current").textContent(), "");
});

test("Fahrenheit limits use the physical unit with a Celsius number entity", async ({ page, button, stateText }) => {
  await page.evaluate(() => { demo.setDeviceUnit("F"); demo.update("target", "229.4"); });
  await button("increase").click();
  assert.match(await stateText(), /446 degrees Fahrenheit/);
  assert.equal(await button("increase").isDisabled(), true);
  await page.evaluate(() => demo.update("target", "40.6"));
  await button("decrease").click();
  assert.match(await stateText(), /104 degrees Fahrenheit/);
  assert.equal(await button("decrease").isDisabled(), true);
});

test("explicit Celsius fallback enables controls until the device reports its unit", async ({
  page, button, stateText,
}) => {
  await page.evaluate(() => {
    demo.setDeviceUnit(null);
    demo.hass.config.unit_system.temperature = "°F";
    demo.update("target", "356", { unit_of_measurement: "°F", min: 104, max: 446, temperature_unit_fallback: "C" });
  });
  assert.match(await stateText(), /Target temperature: 180 degrees Celsius/);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Using °C until the Volcano reports its unit/);
  assert.equal(await button("increase").isDisabled(), false);
  assert.equal(await button("decrease").isDisabled(), false);
  await button("increase").click();
  assert.equal(await page.evaluate(() => demo.calls[0].data.value), 357.8);
  assert.match(await stateText(), /Target temperature: 181 degrees Celsius/);
  await page.evaluate(() => {
    demo.setDeviceUnit("F");
    demo.update("target", "356", { temperature_unit_fallback: null });
  });
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  assert.match(await stateText(), /Target temperature: 356 degrees Fahrenheit/);
  await button("increase").click();
  assert.equal(await page.evaluate(() => demo.calls[1].data.value), 357);
  assert.match(await stateText(), /Target temperature: 357 degrees Fahrenheit/);
});

test("temperature updates reuse the existing display segments", async ({ page }) => {
  const result = await page.evaluate(() => {
    const root = demo.card.shadowRoot;
    const current = [...root.querySelectorAll("g.current path")];
    const target = [...root.querySelectorAll("g.target path")];
    const originalTarget = root.querySelector("g.target").innerHTML;
    for (let value = 181; value <= 195; value++) demo.update("target", String(value));
    for (let value = 181; value <= 185; value++) demo.update("current", String(value));
    return {
      currentRetained: current.every((node, index) => node === root.querySelectorAll("g.current path")[index]),
      targetRetained: target.every((node, index) => node === root.querySelectorAll("g.target path")[index]),
      targetChanged: originalTarget !== root.querySelector("g.target").innerHTML,
      text: root.querySelector(".temperatures").textContent,
    };
  });
  assert.equal(result.currentRetained, true);
  assert.equal(result.targetRetained, true);
  assert.equal(result.targetChanged, true);
  assert.match(result.text, /Current temperature: 185. Target temperature: 195/);
});

for (const order of ["state first", "error first"]) {
  test(`temperature readback failure remains visible with ${order}`, async ({ page, button, stateText }) => {
    await page.evaluate(() => {
      demo.hass.callService = () => new Promise((_, reject) => {
        demo.failTarget = () => reject(new Error("Volcano could not confirm the target temperature setting"));
      });
    });
    await button("increase").click();
    if (order === "state first") await page.evaluate(() => demo.update("target", "unknown"));
    await page.evaluate(() => demo.failTarget());
    await page.waitForFunction(() => !demo.card._busy);
    if (order === "error first") await page.evaluate(() => demo.update("target", "unknown"));
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /could not confirm the target/);
    assert.equal(await button("increase").isDisabled(), true);
    assert.match(await stateText(), /Target temperature: unavailable/);
  });
}

test("a late temperature rejection cannot replace the status for a different target", async ({ page, button }) => {
  await page.evaluate(() => {
    demo.hass.callService = () => new Promise((_, reject) => {
      demo.failTarget = () => reject(new Error("Stale target"));
    });
  });
  await button("increase").click();
  await page.evaluate(() => {
    demo.hass.states["number.new_target"] = demo.hass.states[demo.ids.target];
    demo.registry.find(entry => entry.entity_id === demo.ids.target).entity_id = "number.new_target";
    demo.registryChanged();
  });
  await page.waitForFunction(() => demo.card._entities.target === "number.new_target");
  await page.evaluate(() => demo.failTarget());
  await page.waitForFunction(() => !demo.card._busy);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  assert.equal(await button("increase").isEnabled(), true);
});

test("an old service response cannot clear a new device's pending command", async ({ page, button }) => {
  await page.evaluate(() => { demo.pause = true; });
  await button("increase").click();
  await page.evaluate(() => {
    demo.resumeFirst = demo.resume;
    for (const [id, state] of Object.entries(demo.hass.states)) demo.hass.states[`${id}_2`] = structuredClone(state);
    demo.card.setConfig({ device: "volcano-two" });
  });
  await button("decrease").click();
  await page.evaluate(() => { demo.resumeSecond = demo.resume; demo.resumeFirst(); });
  assert.equal(await button("heat").isDisabled(), true);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "Setting target to 179 °C…");
  await page.evaluate(() => { demo.pause = false; demo.resumeSecond(); });
  await page.waitForFunction(() => !demo.card._busy && !demo.card._targetRequest);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data)), [
    { entity_id: "number.renamed_target", value: 181 },
    { entity_id: "number.renamed_target_2", value: 179 },
  ]);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});
