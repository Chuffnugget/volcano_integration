const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

const pump = { show_timed_pump: true };
const display = { show_auto_standby: true };

test("the editor enables diagnostics and timed air without sending any commands", async ({ page, button, openEditor }) => {
  assert.ok(await button("run-pump").isHidden());
  assert.ok(await page.locator(".diagnostics-row").isHidden());
  await openEditor();
  const defaults = await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    const { pump_duration, show_timed_pump, show_connection_diagnostics } = form.data;
    const value = { ...form.data, show_timed_pump: true, pump_duration: 12, show_connection_diagnostics: true };
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value } }));
    return [pump_duration, show_timed_pump, show_connection_diagnostics];
  });
  assert.deepEqual(defaults, [5, false, false]);
  assert.equal(await page.locator(".pump-duration").inputValue(), "12");
  assert.ok(await page.locator(".diagnostics-row").isVisible());
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("retry details work while disconnected and clear when the connection recovers", async ({ page, button, enableExtras }) => {
  await page.setViewportSize({ width: 320, height: 850 });
  await enableExtras({ show_connection_diagnostics: true });
  const reason = "<b>Connection failed</b> " + "x".repeat(120);
  const next = await page.evaluate(reason => {
    const retry = new Date(Date.now() + 10000);
    demo.update("connection", "DISCONNECTED", {
      connection_requested: true, retry_count: 2, next_retry_at: retry.toISOString(), last_failure_reason: reason,
    });
    return retry.toLocaleTimeString();
  }, reason);
  assert.equal(await page.locator(".retry-count").textContent(), "2");
  assert.equal(await page.locator(".next-retry").textContent(), next);
  assert.equal(await page.locator(".last-failure").textContent(), reason);
  assert.ok(await page.locator(".diagnostics-row").evaluate(row => row.scrollWidth <= row.clientWidth));
  assert.match(await button("power").getAttribute("aria-label"), /Cancel/);
  await page.evaluate(() => demo.update("connection", "CONNECTED", { retry_count: 0, next_retry_at: undefined }));
  assert.equal(await page.locator(".retry-count").textContent(), "0");
  assert.equal(await page.locator(".next-retry").textContent(), "—");
  assert.equal(await page.locator(".last-failure").textContent(), reason);
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("display actions use the selected Volcano and leave the brightness presets unchanged", async ({
  page, button, enableExtras, switchToSecondDevice,
}) => {
  await enableExtras(display);
  assert.ok(await button("dim-now").isDisabled());
  assert.ok(await button("wake-display").isDisabled());
  await page.evaluate(() => {
    demo.update("auto_standby", "on");
    demo.update("standby_status", "Idle");
    demo.update("connection", "DISCONNECTED");
  });
  assert.ok(await button("wake-display").isDisabled());
  await page.evaluate(() => demo.update("connection", "CONNECTED"));
  for (const [role, state] of [["air", "ON"], ["heat", "unknown"]]) {
    await page.evaluate(([role, state]) => demo.update(role, state), [role, state]);
    assert.ok(await button("dim-now").isDisabled());
    assert.ok(await button("wake-display").isEnabled());
    await page.evaluate(role => demo.update(role, "OFF"), role);
  }
  await switchToSecondDevice();
  await button("dim-now").click();
  // A service response alone must not change the displayed device status.
  assert.equal(await page.locator(".standby-state").textContent(), "Idle");
  await button("wake-display").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "volcano_integration", service: "enter_standby", data: { device_id: "volcano-two" } },
    { domain: "volcano_integration", service: "wake_display", data: { device_id: "volcano-two" } },
  ]);
});

test("a slow display command can be interrupted by AIR off", async ({ page, button, enableExtras }) => {
  await enableExtras(display);
  await page.evaluate(() => {
    demo.update("auto_standby", "on");
    demo.pauseServices = ["enter_standby"];
  });
  await button("dim-now").click();
  await page.evaluate(() => demo.update("air", "ON"));
  assert.ok(await button("wake-display").isDisabled());
  await button("air").click();
  await page.evaluate(() => demo.resumeServices.enter_standby());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["enter_standby", "pump_off"]);
});

test("timed air uses whole seconds and rejects invalid YAML as well as invalid edits", async ({
  page, button, enableExtras, switchToSecondDevice,
}) => {
  await enableExtras(pump);
  const input = page.locator(".pump-duration");
  assert.equal(await input.inputValue(), "5");
  for (const value of [0, 1.5, 301, ""]) {
    await assert.rejects(page.evaluate(value => demo.card.setConfig({ device: "volcano-one", pump_duration: value }), value), /pump_duration/);
    await input.fill(String(value));
    assert.ok(await button("run-pump").isDisabled());
  }
  for (const seconds of [1, 300]) {
    await input.fill(String(seconds));
    await button("run-pump").click();
  }
  await switchToSecondDevice();
  assert.equal(await input.inputValue(), "5");
  await button("run-pump").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "volcano_integration", service: "run_pump", data: { device_id: "volcano-one", seconds: 1 } },
    { domain: "volcano_integration", service: "run_pump", data: { device_id: "volcano-one", seconds: 300 } },
    { domain: "volcano_integration", service: "run_pump", data: { device_id: "volcano-two", seconds: 5 } },
  ]);
});

test("timed air requires both pump commands and a confirmed idle pump", async ({ page, button, enableExtras }) => {
  await enableExtras(pump);
  for (const [role, state] of [["airOn", "unavailable"], ["airOff", "unavailable"], ["connection", "DISCONNECTED"], ["air", "unknown"], ["air", "ON"]]) {
    const original = await page.evaluate(([role, state]) => {
      const original = demo.hass.states[demo.ids[role]].state;
      demo.update(role, state);
      return original;
    }, [role, state]);
    assert.ok(await button("run-pump").isDisabled());
    await page.evaluate(([role, original]) => demo.update(role, original), [role, original]);
  }
  await page.evaluate(() => {
    demo.registry.find(entry => entry.entity_id === demo.ids.airOff).disabled_by = "user";
    demo.registryChanged();
  });
  await page.waitForFunction(() => !demo.card._loading);
  assert.ok(await button("run-pump").isDisabled());
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

for (const [control, command] of [["air", "pump_off"], ["stop-all", "stop_all"], ["power", "disconnect"]]) {
  test(`${control} can interrupt timed air without waiting for the timer`, async ({ page, button, enableExtras }) => {
    await enableExtras(pump);
    await page.evaluate(() => { demo.pauseServices = ["run_pump"]; });
    await button("run-pump").click();
    assert.ok(await button("run-pump").isDisabled());
    assert.equal(await button("air").getAttribute("aria-pressed"), "false");
    await page.evaluate(() => demo.update("air", "ON"));
    await button(control).click();
    await page.evaluate(() => demo.resumeServices.run_pump());
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["run_pump", command]);
    assert.equal(await button("air").getAttribute("aria-pressed"), "false");
  });
}

for (const state of ["starting", "running", "status disabled", "Bluetooth status missing"]) {
  test(`Stop pump remains available alongside AIR while ${state}`, async ({ page, button, enableExtras }) => {
    await enableExtras({ ...pump, show_stop_all: false, show_bluetooth: false });
    await page.evaluate(() => {
      demo.update("heat", "ON");
      demo.pauseServices = ["run_pump"];
    });
    await button("run-pump").click();
    if (state !== "starting") await page.evaluate(() => demo.update("air", "ON"));
    if (state === "Bluetooth status missing") await page.evaluate(() => demo.update("connection", "unavailable"));
    if (state === "status disabled") {
      await page.evaluate(() => {
        demo.registry.find(item => item.entity_id === demo.ids.air).disabled_by = "user";
        demo.registryChanged();
      });
      await page.waitForFunction(() => !demo.card._loading);
    }
    assert.ok(await button("stop-pump").isVisible());
    await button("stop-pump").click();
    await page.evaluate(() => demo.resumeServices.run_pump());
    assert.equal(await page.evaluate(() => demo.hass.states[demo.ids.heat].state), "ON");
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump", "pump_off"]);
  });
}

test("collapsing the timer still leaves a stop before the first ON", async ({ page, button, enableExtras }) => {
  await enableExtras({ ...pump, show_stop_all: false, collapse_extras: true });
  await page.evaluate(() => { demo.pauseServices = ["run_pump"]; });
  await button("extras-toggle").click();
  await button("run-pump").click();
  await button("extras-toggle").click();
  assert.ok(await button("stop-outputs").isVisible());
  await button("stop-outputs").click();
  assert.ok(await button("stop-outputs").isHidden());
  await page.evaluate(() => demo.resumeServices.run_pump());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["run_pump", "stop_all"]);
});

test("a late pump error from an old Bluetooth link cannot interrupt a new run", async ({ page, button, enableExtras }) => {
  await enableExtras(pump);
  await page.evaluate(() => {
    const original = demo.hass.callService;
    demo.hass.callService = (...args) => {
      demo.hass.callService = original;
      return new Promise((_, reject) => { demo.failRun = reject; });
    };
  });
  await button("run-pump").click();
  await page.evaluate(() => {
    demo.update("connection", "DISCONNECTED");
    demo.update("connection", "CONNECTED");
    demo.pauseServices = ["run_pump"];
  });
  await button("run-pump").click();
  await page.evaluate(() => demo.failRun(new Error("old failure")));
  assert.ok(await button("run-pump").isDisabled());
  assert.equal(await page.locator(".status").textContent(), "");
  await page.evaluate(() => demo.resumeServices.run_pump());
  assert.ok(await button("run-pump").isEnabled());
});

for (const control of ["run-pump", "dim-now", "wake-display"]) {
  test(`saving auto shutoff on blur asks for a fresh ${control} press`, async ({ page, button, enableExtras }) => {
    await enableExtras({ ...display, ...pump });
    await page.evaluate(() => {
      demo.update("auto_standby", "on");
      demo.pauseServices = ["set_value"];
    });
    await page.locator("#shutoff").fill("135");
    await button(control).click();
    const status = page.locator(".status");
    assert.match(await status.textContent(), /auto shutoff/i);
    await page.evaluate(() => demo.resumeServices.set_value());
    assert.match(await status.textContent(), /again/i);
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["set_value"]);
    await button(control).click();
    assert.equal(await status.textContent(), "");
    assert.equal(await page.evaluate(() => demo.calls.length), 2);
  });

  test(`${control} ignores a press begun before reconnect and reports current errors`, async ({
    page, button, enableExtras, holdButton,
  }) => {
    await enableExtras({ ...display, ...pump });
    await page.evaluate(() => demo.update("auto_standby", "on"));
    await button(control).scrollIntoViewIfNeeded();
    await holdButton(control);
    await page.evaluate(() => {
      demo.update("connection", "DISCONNECTED");
      demo.update("connection", "CONNECTED");
      demo.failure = "Service unavailable";
    });
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
    await button(control).click();
    assert.match(await page.locator(".status").textContent(), /Service unavailable/);
    assert.ok(await button(control).isEnabled());
  });
}
