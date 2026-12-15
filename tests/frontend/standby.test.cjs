const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

const standby = { show_auto_standby: true };
const slider = (page, name) => page.getByRole("slider", { name, exact: true });

for (const input of ["Home", "click"]) {
  test(`${input} selects zero before the first active brightness reading`, async ({ page, enableExtras }) => {
    await enableExtras(standby);
    await page.evaluate(() => {
      demo.update("connection", "DISCONNECTED");
      demo.update("active_brightness", "unknown");
    });
    const active = slider(page, "Active brightness");
    if (input === "Home") await active.press("Home");
    else await active.click({ position: { x: 1, y: 10 } });
    assert.equal(await active.getAttribute("aria-valuetext"), "0%");
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
      { entity_id: "number.renamed_active_brightness", value: 0 },
    ]);
  });
}

test("a missing Bluetooth Status sensor leaves the standby countdown visible", async ({ page, enableExtras }) => {
  await enableExtras(standby);
  await page.evaluate(() => {
    demo.update("auto_standby", "on");
    demo.update("standby_status", "Idle", { standby_at: new Date(Date.now() + 120000).toISOString() });
    demo.registry.find(entry => entry.entity_id === demo.ids.connection).disabled_by = "user";
    demo.registryChanged();
  });
  await page.waitForFunction(() => !demo.card._loading);
  assert.match(await page.locator(".status").textContent(), /Bluetooth Status/);
  assert.match(await page.locator(".standby-state").textContent(), /^Standby in /);
});

test("a standby preference survives Bluetooth loss during an auto shutoff save", async ({
  page, button, enableExtras,
}) => {
  await enableExtras(standby);
  await page.evaluate(() => { demo.pauseServices = ["set_value"]; });
  await page.locator("volcano-hybrid-card #shutoff").fill("90");
  await button("standby-toggle").click();
  await page.evaluate(() => {
    demo.update("connection", "DISCONNECTED");
    demo.resumeServices.set_value();
  });
  assert.equal(await button("standby-toggle").getAttribute("aria-checked"), "true");
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
    { entity_id: "number.renamed_shutoff", value: 90 },
    { entity_id: "switch.renamed_auto_standby" },
  ]);
});

test("a failed timer save reports the error while still saving a local preference", async ({
  page, button, enableExtras,
}) => {
  await enableExtras(standby);
  await page.evaluate(() => {
    const call = demo.hass.callService;
    demo.hass.callService = (...args) => args[2].entity_id === demo.ids.shutoff
      ? new Promise((_, reject) => { demo.rejectTimer = reject; }) : call(...args);
  });
  await page.locator("volcano-hybrid-card #shutoff").fill("90");
  await button("standby_delay-increase").click();
  await page.evaluate(() => {
    demo.update("connection", "DISCONNECTED");
    demo.rejectTimer(new Error("Auto shutoff failed"));
  });
  assert.equal(await slider(page, "Standby delay").inputValue(), "6");
  assert.match(await page.locator(".status").textContent(), /Auto shutoff failed/);
});

test("showing Auto Standby in the editor leaves auto shutoff and the device alone", async ({
  page, openEditor,
}) => {
  await openEditor();
  const config = await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    const initial = form.data.show_auto_standby;
    const value = { ...form.data, show_auto_standby: true };
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value } }));
    return { initial, saved: editedConfig.show_auto_standby };
  });
  assert.deepEqual(config, { initial: false, saved: true });
  assert.ok(await page.getByRole("switch", { name: "Auto Standby" }).isVisible());
  assert.ok(await page.locator("volcano-hybrid-card #shutoff").isHidden());
  assert.equal(await page.locator(".standby-state").textContent(), "Disabled");
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("standby settings use their own entities while Bluetooth is offline", async ({
  page, button, enableExtras, switchToSecondDevice,
}) => {
  await enableExtras(standby);
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  await switchToSecondDevice();
  assert.ok(await slider(page, "Display brightness").isDisabled());
  assert.ok(await page.locator("volcano-hybrid-card #shutoff").isDisabled());
  await button("standby-toggle").click();
  assert.equal(await button("standby-toggle").getAttribute("aria-checked"), "true");
  assert.match(await page.locator(".standby-state").textContent(), /disconnected/);
  await button("active_brightness-increase").click();
  await slider(page, "Standby brightness").press("Home");
  await slider(page, "Standby delay").press("Home");
  assert.equal(await button("standby_brightness-decrease").isDisabled(), true);
  assert.equal(await slider(page, "Standby delay").getAttribute("aria-valuetext"), "Immediate");
  await button("standby-toggle").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "switch", service: "turn_on", data: { entity_id: "switch.renamed_auto_standby_2" } },
    { domain: "number", service: "set_value", data: { entity_id: "number.renamed_active_brightness_2", value: 81 } },
    { domain: "number", service: "set_value", data: { entity_id: "number.renamed_standby_brightness_2", value: 0 } },
    { domain: "number", service: "set_value", data: { entity_id: "number.renamed_standby_delay_2", value: 0 } },
    { domain: "switch", service: "turn_off", data: { entity_id: "switch.renamed_auto_standby_2" } },
  ]);
});

test("standby delay stays in minutes when HA displays auto shutoff in hours", async ({
  page, button, enableExtras,
}) => {
  await enableExtras(standby);
  await page.evaluate(() => {
    demo.update("shutoff", "2", { unit_of_measurement: "h", native_value: 120,
      native_min_value: 30, native_max_value: 360, native_step: 1, native_unit_of_measurement: "min" });
    demo.pauseServices = ["set_value"];
  });
  const shutoff = page.locator("volcano-hybrid-card #shutoff");
  await shutoff.fill("3");
  await button("standby_delay-increase").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data)), [
    { entity_id: "number.renamed_shutoff", value: 3 },
  ]);
  await page.evaluate(() => {
    demo.pauseServices = [];
    demo.update("shutoff", "3", { native_value: 180 });
    demo.resumeServices.set_value();
  });
  await slider(page, "Standby delay").press("End");
  assert.deepEqual(await page.evaluate(() => demo.calls.slice(1).map(call => call.data)), [
    { entity_id: "number.renamed_standby_delay", value: 6 },
    { entity_id: "number.renamed_standby_delay", value: 60 },
  ]);
  assert.ok(await button("standby_delay-increase").isDisabled());
  assert.equal(await shutoff.inputValue(), "3");
});

test("standby drag previews survive HA updates but never target a different device", async ({
  page, enableExtras, switchToSecondDevice,
}) => {
  await enableExtras(standby);
  const idle = slider(page, "Standby brightness");
  const box = await idle.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.evaluate(() => demo.update("current", "179"));
  assert.equal(await idle.inputValue(), "50");
  assert.equal(await page.locator(".standby_brightness-value").textContent(), "50%");
  await switchToSecondDevice();
  await page.mouse.move(box.x + box.width / 4, box.y + box.height / 2);
  await page.mouse.up();
  assert.equal(await idle.inputValue(), "10");
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("active brightness can be chosen before the first reading and waits for HA confirmation", async ({
  page, button, enableExtras,
}) => {
  await enableExtras(standby);
  await page.evaluate(() => {
    demo.confirm = false;
    demo.update("connection", "DISCONNECTED");
    demo.update("active_brightness", "unknown");
  });
  const active = slider(page, "Active brightness");
  assert.equal(await active.getAttribute("aria-valuetext"), "Not set");
  await active.press("End");
  assert.ok(await button("standby-toggle").isDisabled());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.data)), [
    { entity_id: "number.renamed_active_brightness", value: 100 },
  ]);
  await page.evaluate(() => demo.update("active_brightness", "100.0"));
  assert.ok(await button("standby-toggle").isEnabled());
  assert.ok(await button("active_brightness-increase").isDisabled());
  assert.equal(await active.inputValue(), "100");
});

test("the standby countdown follows HA's deadline and never changes the display on its own", async ({
  page, enableExtras, button,
}) => {
  await enableExtras({ ...standby, collapse_extras: true });
  await page.clock.install({ time: new Date("2026-12-10T16:00:00Z") });
  await page.clock.pauseAt(new Date("2026-12-10T16:00:01Z"));
  await page.evaluate(() => {
    demo.update("auto_standby", "on");
    demo.update("standby_status", "Idle", { standby_at: "2026-12-10T16:01:03Z" });
  });
  const status = page.locator(".standby-state");
  await button("extras-toggle").click();
  assert.equal(await status.textContent(), "Standby in 1:02");
  await page.clock.runFor(3000);
  assert.equal(await status.textContent(), "Standby in 0:59");
  await button("extras-toggle").click();
  assert.equal(await page.evaluate(() => demo.card._standbyTimer), null);
  await page.clock.runFor(60000);
  await button("extras-toggle").click();
  assert.equal(await status.textContent(), "Idle");
  await page.evaluate(() => demo.update("standby_status", "Standby"));
  assert.equal(await status.textContent(), "Standby");
  await page.evaluate(() => demo.update("standby_status", "Idle", { standby_at: new Date(Date.now() + 10000).toISOString() }));
  await page.evaluate(() => demo.card.remove());
  await page.clock.runFor(1000);
  assert.equal(await page.evaluate(() => demo.card._standbyTimer), null);
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("an unavailable standby sensor can report a brightness failure without blocking device controls", async ({
  page, button, enableExtras,
}) => {
  await page.setViewportSize({ width: 320, height: 850 });
  await enableExtras(standby);
  await page.evaluate(() => {
    demo.update("standby_status", "unavailable", { error: "No brightness confirmation. Check the display." });
    demo.update("standby_delay", "unavailable");
  });
  assert.match(await page.locator(".standby-state").textContent(), /No brightness confirmation/);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.ok(await slider(page, "Standby delay").isDisabled());
  assert.ok(await page.locator("volcano-hybrid-card #shutoff").isEnabled());
  assert.ok(await button("heat").isEnabled());
});
