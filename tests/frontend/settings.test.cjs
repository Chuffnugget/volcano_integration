const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

test("invalid shutoff values stay unavailable until a valid whole minute arrives", async ({ page, enableExtras }) => {
  await enableExtras();
  const timer = page.locator("volcano-hybrid-card #shutoff");
  for (const value of ["1092", "29", "30.5"]) {
    await page.evaluate(value => demo.update("shutoff", value), value);
    assert.equal(await timer.inputValue(), "");
    assert.equal(await timer.isDisabled(), true);
  }
  await page.evaluate(() => demo.update("shutoff", "30"));
  assert.equal(await timer.inputValue(), "30");
  assert.equal(await timer.isEnabled(), true);
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

for (const [control, target] of [
  ["brightness-decrease", "number.renamed_brightness_2"],
  ["brightness-increase", "number.renamed_brightness_2"],
  ["vibration-toggle", "switch.renamed_vibration_2"],
  ['temperature-preset[data-celsius="190"]', "number.renamed_target_2"],
  ["stop-all", "volcano-two"],
]) {
  test(`${control} ignores a press begun on another device`, async ({
    page, button, holdButton, switchToSecondDevice, enableExtras,
  }) => {
    await enableExtras({ show_temperature_presets: true, temperature_presets: [{ temperature: 190 }] });
    await holdButton(control);
    await switchToSecondDevice();
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
    await button(control).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(({ data }) => data.device_id ?? data.entity_id)), [target]);
  });
}

test("brightness drag cannot carry a change over to a different device", async ({
  page, switchToSecondDevice, enableExtras,
}) => {
  await enableExtras();
  const slider = page.locator("volcano-hybrid-card #brightness");
  const box = await slider.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  assert.notEqual(await slider.inputValue(), "80");
  await switchToSecondDevice();
  await page.mouse.move(box.x + box.width / 4, box.y + box.height / 2);
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  assert.equal(await slider.inputValue(), "80");
  await slider.press("ArrowRight");
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data)), [
    { entity_id: "number.renamed_brightness_2", value: 81 },
  ]);
});

test("optional controls appear below the panel when enabled", async ({ page, enableExtras }) => {
  assert.equal(await page.locator("volcano-hybrid-card .extras").isVisible(), false);
  for (const [option, row] of [["brightness", "brightness"], ["auto_shutoff", "shutoff"], ["vibration", "vibration"], ["stop_all", "stop"]]) {
    await page.evaluate(option => demo.card.setConfig({ device: "volcano-one", [`show_${option}`]: true }), option);
    assert.equal(await page.locator(`volcano-hybrid-card .${row}-row`).isVisible(), true);
    assert.equal(await page.locator("volcano-hybrid-card .extra-row:visible").count(), 1);
  }
  await enableExtras();
  const panel = await page.locator("volcano-hybrid-card .panel").boundingBox();
  const extras = await page.locator("volcano-hybrid-card .extras").boundingBox();
  assert.ok(extras.y >= panel.y + panel.height);
  assert.equal(await page.evaluate(() => demo.card.getCardSize()), 7);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("brightness saves on release and respects both limits", async ({ page, button, enableExtras }) => {
  await enableExtras();
  const slider = page.locator("volcano-hybrid-card #brightness");
  await slider.evaluate(input => { input.value = "42"; input.dispatchEvent(new Event("input")); });
  await page.evaluate(() => demo.update("current", "181"));
  assert.equal(await slider.inputValue(), "42");
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
  assert.equal(await page.locator("volcano-hybrid-card .brightness-value").textContent(), "42%");
  await slider.dispatchEvent("change");
  await button("brightness-increase").click();
  await button("brightness-decrease").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data)), [
    { entity_id: "number.renamed_brightness", value: 42 }, { entity_id: "number.renamed_brightness", value: 43 }, { entity_id: "number.renamed_brightness", value: 42 },
  ]);
  await page.evaluate(() => demo.update("brightness", "0"));
  assert.equal(await button("brightness-decrease").isDisabled(), true);
  assert.equal(await slider.isDisabled(), false);
  await page.evaluate(() => demo.update("brightness", "100"));
  assert.equal(await button("brightness-increase").isDisabled(), true);
});

test("auto shutoff follows HA after editing back to the original value", async ({ page, enableExtras }) => {
  await enableExtras();
  const input = page.locator("volcano-hybrid-card #shutoff");
  await input.fill("123");
  await input.press("Backspace");
  await input.press("0");
  await input.press("Tab");
  await page.evaluate(() => demo.update("shutoff", "180"));
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  assert.equal(await input.inputValue(), "180");
});

for (const change of ["unrelated", "submitted during lookup", "rebound", "edited elsewhere", "failed"]) {
  test(`auto shutoff draft across a registry lookup: ${change}`, async ({ page, enableExtras }) => {
    await enableExtras();
    const timer = page.locator("#shutoff");
    await timer.fill("185");
    await page.evaluate(() => {
      demo.hass.callWS = () => new Promise((resolve, reject) => {
        demo.finishLookup = failed => failed ? reject(new Error("Offline")) : resolve(demo.registry);
      });
      demo.registryChanged();
    });
    await page.waitForFunction(() => Boolean(demo.finishLookup));
    assert.equal(await timer.inputValue(), "185");
    assert.ok(await timer.evaluate(input => input.matches(":focus")));
    if (change !== "unrelated") await page.keyboard.press("Enter");
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
    await page.evaluate(change => {
      if (change === "rebound") {
        demo.registry.find(entry => entry.entity_id === demo.ids.shutoff).entity_id = "number.another";
        demo.hass.states["number.another"] = demo.hass.states[demo.ids.shutoff];
      }
      if (change === "edited elsewhere") demo.update("shutoff", "150");
      demo.finishLookup(change === "failed");
    }, change);
    await page.waitForFunction(() => !demo.card._loading);
    if (change === "unrelated") {
      assert.equal(await timer.inputValue(), "185");
      assert.deepEqual(await page.evaluate(() => demo.calls), []);
      await page.keyboard.press("Enter");
    }
    const saved = change === "unrelated" || change === "submitted during lookup";
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), saved
      ? [{ entity_id: "number.renamed_shutoff", value: 185 }] : []);
    assert.equal(await timer.inputValue(), saved ? "185" : change === "edited elsewhere" ? "150" : "120");
  });
}

test("brightness follows HA after dragging back to the starting value", async ({ page, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => demo.update("brightness", "50"));
  const slider = page.locator("volcano-hybrid-card #brightness");
  const box = await slider.boundingBox();
  const x = box.x + box.width / 2, y = box.y + box.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x - 40, y);
  assert.notEqual(await slider.inputValue(), "50");
  await page.mouse.move(x, y);
  await page.mouse.up();
  await page.evaluate(() => demo.update("brightness", "24"));
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  assert.equal(await slider.inputValue(), "24");
  assert.equal(await page.locator("volcano-hybrid-card .brightness-value").textContent(), "24%");
});

for (const ending of ["touchCancel", "touchEnd"]) {
  test(`brightness ${ending} after a timer edit only sends committed values`, async ({ page, enableExtras }) => {
    await enableExtras();
    const session = await page.context().newCDPSession(page);
    await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
    await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
    await page.locator("volcano-hybrid-card #shutoff").fill("135");
    const slider = page.locator("volcano-hybrid-card #brightness");
    const box = await slider.boundingBox();
    const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
    const preview = await slider.inputValue();
    assert.notEqual(preview, "80");
    await session.send("Input.dispatchTouchEvent", { type: ending, touchPoints: [] });
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.value)), [135]);
    await page.evaluate(() => { demo.pauseServices = []; demo.resumeServices.set_value(); });
    const cancel = ending === "touchCancel";
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.value)), cancel ? [135] : [135, Number(preview)]);
    assert.equal(await slider.inputValue(), cancel ? "80" : preview);
  });
}

test("timer edits survive updates and respect unit limits", async ({ page, enableExtras }) => {
  await enableExtras();
  const input = page.locator("volcano-hybrid-card #shutoff");
  await input.fill("90");
  await page.evaluate(() => demo.update("current", "181"));
  assert.equal(await input.inputValue(), "90");
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
  await input.press("Tab");
  assert.deepEqual(await page.evaluate(() => demo.calls[0]), { domain: "number", service: "set_value", data: { entity_id: "number.renamed_shutoff", value: 90 } });
  for (const value of ["0", "361", "90.5", ""]) {
    await input.fill(value); await input.press("Tab");
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Choose auto shutoff/);
  }
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await page.evaluate(() => demo.update("shutoff", "3600", { min: 1800, max: 21600, step: 60, unit_of_measurement: "s" }));
  assert.equal(await input.inputValue(), "60");
  await input.fill("90"); await input.press("Enter");
  assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), 5400);
  assert.equal(await page.locator("volcano-hybrid-card .shutoff-unit").textContent(), "min");
});

test("vibration waits for confirmation and reports errors", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => { demo.confirm = false; });
  const toggle = button("vibration-toggle");
  await toggle.click();
  assert.deepEqual(await page.evaluate(() => demo.calls[0]), { domain: "switch", service: "turn_on", data: { entity_id: "switch.renamed_vibration" } });
  assert.equal(await toggle.getAttribute("aria-checked"), "false");
  assert.equal(await toggle.isDisabled(), true);
  await page.evaluate(() => demo.update("vibration", "on"));
  assert.equal(await toggle.getAttribute("aria-checked"), "true");
  await page.evaluate(() => { demo.failure = "Permission denied"; });
  await toggle.click();
  assert.equal(await toggle.getAttribute("aria-checked"), "true");
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Permission denied/);
});

for (const [role, control, service, confirmed, latest] of [
  ["brightness", "brightness-increase", "set_value", "81", "92"],
  ["standby_delay", "standby_delay-decrease", "set_value", "299", "220"],
  ["vibration", "vibration-toggle", "turn_on", "on", "off"],
]) {
  test(`${role} keeps the latest edit after early confirmation`, async ({ page, button, enableExtras }) => {
    await enableExtras({ show_auto_standby: true });
    await page.clock.install();
    await page.evaluate(service => { demo.pauseServices = [service]; demo.confirm = false; }, service);
    await button(control).click();
    await page.evaluate(([role, confirmed, latest]) => {
      demo.update(role, confirmed);
      demo.update(role, latest);
    }, [role, confirmed, latest]);
    assert.equal(await button(control).isDisabled(), true);
    await page.evaluate(service => demo.resumeServices[service](), service);
    assert.equal(await button(control).isEnabled(), true);
    if (role === "vibration") assert.equal(await button(control).getAttribute("aria-checked"), "false");
    else assert.equal(await page.locator(`volcano-hybrid-card #${role}`).inputValue(), latest);
    await page.clock.runFor(5100);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
  });
}

test("early confirmation in native minutes releases a queued edit after the timer reply", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("shutoff", "2", { unit_of_measurement: "h", native_value: 120, native_min_value: 30,
      native_max_value: 360, native_step: 1, native_unit_of_measurement: "min" });
    demo.pauseServices = ["set_value"];
    demo.confirm = false;
  });
  const timer = page.locator("volcano-hybrid-card #shutoff");
  await timer.fill("123");
  await button("vibration-toggle").click();
  await page.evaluate(() => {
    demo.update("shutoff", "2", { native_value: 123 });
    demo.update("shutoff", "2", { native_value: 130 });
  });
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await page.evaluate(() => demo.resumeServices.set_value());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "turn_on"]);
  assert.equal(await timer.inputValue(), "130");
  await page.evaluate(() => demo.update("vibration", "on"));
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("early confirmation cannot hide a rejected brightness write", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.hass.callService = async () => {
      demo.update("brightness", "81");
      throw new Error("Brightness rejected");
    };
  });
  await button("brightness-increase").click();
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Brightness rejected/);
  assert.equal(await button("brightness-increase").isEnabled(), true);
});

test("missing settings leave the main controls usable", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => {
    for (const role of ["brightness", "shutoff", "vibration"]) demo.registry.find(entry => entry.entity_id === demo.ids[role]).disabled_by = "user";
    demo.registryChanged();
  });
  await page.waitForFunction(() => !demo.card._loading);
  assert.equal(await button("increase").isDisabled(), false);
  assert.equal(await button("heat").isDisabled(), false);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  assert.equal(await button("vibration-toggle").isDisabled(), true);
  assert.equal(await page.locator("volcano-hybrid-card #shutoff").isDisabled(), true);
  assert.equal(await page.locator("volcano-hybrid-card #brightness").isDisabled(), true);
  assert.equal(await page.locator("volcano-hybrid-card .brightness-value").textContent(), "Unavailable");
});

for (const [action, role, value] of [
  ["increase", "target", 181], ["decrease", "target", 179],
  ['temperature-preset[data-celsius="190"]', "target", 190],
  ["brightness-increase", "brightness"], ["vibration-toggle", "vibration"], ["target-edit"],
]) {
  test(`${action} works on the first press after editing the timer`, async ({ page, button, enableExtras }) => {
    await enableExtras({ show_temperature_presets: true, temperature_presets: [{ temperature: 190 }] });
    await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
    await page.locator("volcano-hybrid-card #shutoff").fill("135");
    await button(action).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data.entity_id)), ["number.renamed_shutoff"]);
    await page.evaluate(() => { demo.pauseServices = []; demo.confirm = false; demo.resumeServices.set_value(); });
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    await page.evaluate(() => { demo.confirm = true; demo.update("shutoff", "135"); });
    if (!role) {
      assert.equal(await page.locator("volcano-hybrid-card .temperature-dialog").isVisible(), true);
      assert.equal(await page.evaluate(() => demo.calls.length), 1);
      return;
    }
    const calls = await page.evaluate(() => demo.calls);
    assert.equal(calls.length, 2);
    assert.equal(calls[1].data.entity_id, await page.evaluate(role => demo.ids[role], role));
    if (value != null) assert.equal(calls[1].data.value, value);
  });
}

for (const action of ["increase", "preset", "preset across refresh", "typed target"]) {
  test(`a newer target cancels an unsent ${action} while saving auto shutoff`, async ({
    page, button, enableExtras, holdButton, presetButton, stateText, temperatureInput,
  }) => {
    await page.setViewportSize({ width: 440, height: 1500 });
    await enableExtras({ show_temperature_presets: true });
    await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
    await page.locator("#shutoff").fill("135");
    if (action === "preset across refresh") {
      await holdButton('temperature-preset[data-celsius="230"]');
      await page.evaluate(() => {
        demo.hass.callWS = () => new Promise(resolve => { demo.finishLookup = () => resolve(demo.registry); });
        demo.registryChanged();
      });
      await page.mouse.up();
      await page.evaluate(() => demo.finishLookup());
      await page.waitForFunction(() => !demo.card._loading);
    } else if (action === "typed target") {
      await button("target-edit").click();
      await temperatureInput().fill("230");
      await temperatureInput().press("Enter");
    } else if (action === "preset") await presetButton(230).click();
    else await button("increase").click();
    assert.match(await stateText(), /Target temperature: (181|230)/);
    await page.evaluate(() => {
      demo.update("target", "165");
      demo.pauseServices = [];
      demo.resumeServices.set_value();
    });
    await page.waitForFunction(() => !demo.card._savingShutoff());
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
      { entity_id: "number.renamed_shutoff", value: 135 },
    ]);
    assert.match(await stateText(), /Target temperature: 165/);
    await button("increase").click();
    assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), 166);
  });
}

for (const action of ["increase", "vibration-toggle"]) {
  test(`disabling the timer during a save cancels the pending ${action} press`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras();
    await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
    await page.locator("volcano-hybrid-card #shutoff").fill("135");
    await button(action).click();
    await page.evaluate(() => {
      demo.registry.find(entry => entry.entity_id === demo.ids.shutoff).disabled_by = "user";
      demo.registryChanged();
    });
    await page.waitForFunction(() => !demo.card._entities.shutoff);
    await page.evaluate(() => { demo.pauseServices = []; demo.resumeServices.set_value(); });
    assert.equal(await button("brightness-increase").isEnabled(), true);
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
  });

  test(`a rejected timer save cancels the pending ${action} press`, async ({ page, button, enableExtras }) => {
    await enableExtras();
    await page.evaluate(() => {
      demo.hass.callService = (domain, service, data) => {
        demo.calls.push({ domain, service, data });
        return new Promise((_, reject) => { demo.rejectTimer = reject; });
      };
    });
    await page.locator("volcano-hybrid-card #shutoff").fill("135");
    await button(action).click();
    await page.evaluate(() => demo.rejectTimer(new Error("Timer rejected")));
    await page.evaluate(() => demo.update("shutoff", "135"));
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    assert.equal(await button(action).isEnabled(), true);
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Timer rejected/);
  });
}

for (const [action, service] of [["heat", "heat_off"], ["air", "pump_off"], ["power", "disconnect"]]) {
  for (const input of ["mouse", "touch"]) {
    test(`${input} ${service} survives auto shutoff saving on blur`, async ({
      page, button, iconLit, holdButton, enableExtras,
    }) => {
      await enableExtras();
      await page.evaluate(() => {
        demo.update("heat", "ON");
        demo.update("air", "ON");
        demo.pauseServices = ["set_value"];
      });
      await page.locator("volcano-hybrid-card #shutoff").fill("135");
      if (input === "mouse") {
        await holdButton(action);
        await page.mouse.up();
      } else {
        const session = await page.context().newCDPSession(page);
        await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
        const box = await button(action).boundingBox();
        const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
        await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
        await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
        await page.waitForFunction(() => demo.calls.length > 0);
      }
      assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", service]);
      await page.evaluate(() => demo.resumeServices.set_value());
      assert.equal(await iconLit("heat"), action === "air");
      assert.equal(await iconLit("air"), action === "heat");
      assert.equal(await page.evaluate(() => demo.card._connected()), action !== "power");
    });
  }
}

for (const width of [820, 360]) {
  test(`extra controls fit at ${width}px`, async ({ page, enableExtras }) => {
    await page.setViewportSize({ width, height: 800 });
    await enableExtras();
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const controls = page.locator("volcano-hybrid-card .extras :is(button, input):visible");
    const bounds = await page.locator("volcano-hybrid-card").boundingBox();
    const boxes = await controls.evaluateAll(nodes => nodes.map(el => el.getBoundingClientRect().toJSON()));
    assert.ok(boxes.length > 0);
    for (const box of boxes) {
      assert.ok(box.left >= bounds.x && box.right <= bounds.x + bounds.width, JSON.stringify(box));
    }
  });
}

test("brightness controls use the configured card colours", async ({ page, button, enableExtras }) => {
  await enableExtras({ colors: { button_text: "#225588", active_text: "#996633" } });
  const text = await button("brightness-increase").evaluate(el => getComputedStyle(el).color);
  const value = page.locator("volcano-hybrid-card .brightness-value");
  assert.equal(text, "rgb(34, 85, 136)");
  assert.equal(await value.evaluate(el => getComputedStyle(el).color), "rgb(153, 102, 51)");
});

for (const unit of ["C", "F"]) {
  test(`RTL keeps °${unit} on screen and the brightness slider aligned`, async ({ page, enableExtras }) => {
    await enableExtras();
    await page.evaluate(unit => {
      document.documentElement.dir = "rtl";
      demo.setDeviceUnit(unit);
      demo.update("brightness", "40");
    }, unit);
    const face = page.locator("volcano-hybrid-card .face");
    const labels = face.locator(".unit");
    assert.equal(await labels.count(), 2);
    const screen = await face.locator('rect[fill="url(#screen)"]').boundingBox();
    for (const label of await labels.all()) {
      const box = await label.boundingBox();
      assert.equal(await label.evaluate(el => getComputedStyle(el).direction), "ltr");
      assert.ok(box.x >= screen.x && box.x + box.width <= screen.x + screen.width);
    }
    const slider = page.locator("volcano-hybrid-card #brightness");
    assert.equal(await slider.inputValue(), "40");
    const box = await slider.boundingBox();
    await page.mouse.click(box.x + 7 + (box.width - 14) * 0.8, box.y + box.height / 2);
    assert.equal(await slider.inputValue(), "80");
    assert.deepEqual(await page.evaluate(() => demo.calls), [
      { domain: "number", service: "set_value", data: { entity_id: "number.renamed_brightness", value: 80 } },
    ]);
    assert.equal(await slider.evaluate(el => getComputedStyle(el.closest(".extras")).direction), "rtl");
  });
}

for (const [unit, factor] of [["h", 1 / 60], ["d", 1 / 1440], ["ms", 60000], ["µs", 60000000]]) {
  test(`narrow timers in ${unit} preserve whole minutes`, async ({ page, enableExtras }) => {
    await enableExtras();
    await page.setViewportSize({ width: 320, height: 850 });
    await page.evaluate(unit => {
      demo.update("shutoff", "2", { unit_of_measurement: unit, native_value: 121, native_min_value: 30,
        native_max_value: 360, native_step: 1, native_unit_of_measurement: "min" });
      demo.confirm = false;
    }, unit);
    const input = page.locator("volcano-hybrid-card #shutoff");
    assert.equal(await input.evaluate(el => el.validity.valid && el.scrollWidth <= el.clientWidth + 1), true);
    assert.equal(await input.inputValue(), "121");
    assert.equal(await page.locator(".shutoff-unit").textContent(), "min");
    await input.fill("122");
    await input.press("Enter");
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    assert.ok(Math.abs(await page.evaluate(() => demo.calls[0].data.value) - 122 * factor) < 1e-10);
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting/);
    await page.evaluate(() => demo.update("shutoff", "2", { native_value: 122 }));
    assert.equal(await input.inputValue(), "122");
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    await input.press("ArrowUp");
    assert.ok(Math.abs(await page.evaluate(() => demo.calls[1].data.value) - 123 * factor) < 1e-10);
  });
}

test("hour-based shutoff confirmation rejects a value one minute short", async ({ page, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("shutoff", "2", { min: 0, max: 6, step: 1, unit_of_measurement: "h",
      native_value: 120, native_min_value: 30, native_max_value: 360, native_step: 1, native_unit_of_measurement: "min" });
    demo.confirm = false;
  });
  const input = page.locator("volcano-hybrid-card #shutoff");
  assert.equal(await input.getAttribute("min"), "30");
  assert.equal(await input.getAttribute("max"), "360");
  assert.equal(await input.getAttribute("step"), "1");
  await input.fill("123"); await input.press("Enter");
  assert.equal(await page.evaluate(() => demo.calls[0].data.value), 2.05);
  await page.evaluate(() => demo.update("shutoff", "2", { native_value: 122 }));
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for auto shutoff status/);
  await page.evaluate(() => demo.update("shutoff", "2", { native_value: 123 }));
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  assert.equal(await input.inputValue(), "123");
});

for (const symbol of ["μs", "µs"]) {
  test(`shutoff in ${symbol} keeps whole-minute steps and confirms the native value`, async ({
    page, enableExtras,
  }) => {
    await enableExtras();
    await page.evaluate(unit => {
      demo.update("shutoff", "7200000000", { min: 1800000000, max: 21600000000, step: 1, unit_of_measurement: unit,
        native_value: 120, native_min_value: 30, native_max_value: 360, native_step: 1, native_unit_of_measurement: "min" });
      demo.confirm = false;
    }, symbol);
    const input = page.locator("volcano-hybrid-card #shutoff");
    assert.equal(await input.getAttribute("step"), "1");
    await input.fill("120.25"); await input.press("Enter");
    assert.equal(await page.evaluate(() => demo.calls.length), 0);
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /30 to 360 min, in steps of 1/);
    await input.fill("123"); await input.press("Enter");
    assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "number", service: "set_value",
      data: { entity_id: "number.renamed_shutoff", value: 7380000000 } }]);
    await page.evaluate(() => demo.update("shutoff", "7320000000", { native_value: 122 }));
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for auto shutoff status/);
    await page.evaluate(() => demo.update("shutoff", "7380000000", { native_value: 123 }));
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    assert.equal(await input.inputValue(), "123");
  });
}
