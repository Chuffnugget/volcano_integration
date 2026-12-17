const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");
const { mountMini } = require("./browser.cjs");

const target = card => card.locator("g.target").getAttribute("data-value").then(Number);
const writes = page => page.evaluate(() => demo.calls.filter(call => call.service === "set_value").map(call => call.data));

async function drag(page, card) {
  const box = await card.locator(".mini-range").boundingBox();
  const move = fraction => page.mouse.move(box.x + fraction * box.width, box.y + box.height / 2);
  await move(0.4);
  await page.mouse.down();
  await move(0.8);
  await move(0.5);
}

test("dragging previews the value across HA updates and sends one write on release", async ({ page }) => {
  const card = await mountMini(page, { slider_min: 170, slider_max: 210 });
  await drag(page, card);
  await page.evaluate(() => demo.update("current", "182"));
  assert.equal(await target(card), 190);
  assert.deepEqual(await writes(page), []);
  await page.mouse.up();
  assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: 190 }]);
  assert.equal(await target(card), 190);
});

test("a touch drag commits once and scrolling over the slider leaves the target alone", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 680 });
  const client = await page.context().newCDPSession(page);
  await client.send("Emulation.setTouchEmulationEnabled", { enabled: true });
  const card = await mountMini(page, { slider_min: 170, slider_max: 210 });
  const box = await card.locator(".mini-range").boundingBox();
  const touch = (type, fraction, offset = 0) => client.send("Input.dispatchTouchEvent", {
    type, touchPoints: type === "touchEnd" ? [] : [{
      x: box.x + box.width * fraction, y: box.y + box.height / 2 + offset,
    }],
  });
  await touch("touchStart", 0.25);
  await touch("touchMove", 0.75);
  await touch("touchMove", 0.5);
  assert.equal(await target(card), 190);
  assert.deepEqual(await writes(page), []);
  await touch("touchEnd");
  await touch("touchStart", 0.7);
  await touch("touchMove", 0.7, -55);
  await touch("touchEnd");
  assert.equal(await target(card), 190);
  assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: 190 }]);
  // A scroll ends in pointercancel without pointerup. The next assistive
  // change has neither a pointerdown nor a keydown.
  await card.locator(".mini-range").evaluate(slider => {
    slider.value = 195;
    slider.dispatchEvent(new Event("input"));
    slider.dispatchEvent(new Event("change"));
  });
  assert.deepEqual((await writes(page)).map(x => x.value), [190, 195]);
});

test("returning the thumb to its start leaves the display following the device", async ({ page }) => {
  const card = await mountMini(page, { slider_min: 170, slider_max: 190 });
  await drag(page, card);
  await page.mouse.up();
  await page.evaluate(() => demo.update("target", "184"));
  assert.deepEqual(await writes(page), []);
  assert.equal(await target(card), 184);
  assert.equal(await card.locator(".mini-range").inputValue(), "184");
});

test("Mini slider limits do not clamp other controls or a reading from the panel", async ({ page }) => {
  const card = await mountMini(page, { slider_min: 170, slider_max: 210 });
  await page.evaluate(() => demo.update("target", "225"));
  assert.equal(await target(card), 225);
  assert.equal(await card.locator(".mini-range").inputValue(), "210");
  assert.deepEqual(await writes(page), []);
  await card.locator(".increase").click();
  assert.equal(await target(card), 226);
  assert.ok(await card.locator(".mini-range").isEnabled());
  await card.locator(".mini-range").press("Home");
  assert.equal(await target(card), 170);
  await card.locator(".mini-range").press("End");
  assert.equal(await target(card), 210);
  assert.deepEqual((await writes(page)).map(x => x.value), [226, 170, 210]);
});

for (const [initial, edge, key, value] of [[225, 0.999, "End", 210], [155, 0.001, "Home", 170]]) {
  test(`a clamped thumb can select ${value} °C by drag, tap or keyboard`, async ({ page }) => {
    const card = await mountMini(page, { slider_min: 170, slider_max: 210 });
    const slider = card.locator(".mini-range");
    const box = await slider.boundingBox();
    const x = box.x + box.width * edge, y = box.y + box.height / 2;
    for (const method of ["drag", "tap", "key"]) {
      await page.evaluate(temp => demo.update("target", String(temp)), initial);
      assert.equal(await target(card), initial);
      if (method === "key") await slider.press(key);
      else if (method === "tap") await page.mouse.click(x, y);
      else {
        await drag(page, card);
        await page.mouse.move(x, y);
        assert.deepEqual(await writes(page), []);
        await page.mouse.up();
      }
      assert.equal(await target(card), value, method);
    }
    assert.deepEqual((await writes(page)).map(x => x.value), [value, value, value]);
  });
}

for (const [sourceUnit, min, max, initial, expected] of [
  ["°C", 40, 230, 180, 180.5556],
  ["°F", 104, 446, 356, 357],
  ["K", 313.15, 503.15, 453.15, 453.7056],
]) {
  test(`one Fahrenheit slider step when HA uses ${sourceUnit}`, async ({ page }) => {
    const card = await mountMini(page, { slider_min: 170, slider_max: 210, seven_segment: false });
    await page.evaluate(({ sourceUnit, min, max, initial }) => {
      demo.update("target", String(initial), { unit_of_measurement: sourceUnit, min, max });
      demo.setDeviceUnit("F");
    }, { sourceUnit, min, max, initial });
    const slider = card.locator(".mini-range");
    assert.equal(await slider.getAttribute("min"), "338");
    assert.equal(await slider.getAttribute("max"), "410");
    await slider.press("ArrowRight");
    assert.equal(await card.locator(".target-edit .plain").innerText(), "357");
    assert.equal(await slider.inputValue(), "357");
    assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: expected }]);
  });
}

for (const reason of ["new device", "unit change", "disconnect", "pointer cancel", "lost focus", "Escape", "registry refresh", "Stop all"]) {
  test(`discard a Mini slider drag after ${reason}`, async ({ page, switchToSecondDevice }) => {
    const card = await mountMini(page, { show_stop_all: true });
    await drag(page, card);
    assert.notEqual(await target(card), 180);
    if (reason === "new device") await switchToSecondDevice();
    if (reason === "unit change") await page.evaluate(() => demo.setDeviceUnit("F"));
    if (reason === "disconnect") {
      await page.evaluate(() => {
        demo.update("connection", "DISCONNECTED");
        demo.update("connection", "CONNECTED");
      });
    }
    if (reason === "pointer cancel") await card.locator(".mini-range").dispatchEvent("pointercancel");
    if (reason === "lost focus") await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    if (reason === "Escape") await page.keyboard.press("Escape");
    if (reason === "registry refresh") await page.evaluate(() => demo.registryChanged());
    if (reason === "Stop all") await card.locator(".stop-all").evaluate(b => b.click());
    await page.mouse.move(320, 180);
    await page.mouse.up();
    assert.deepEqual(await writes(page), []);
    assert.equal(await target(card), reason === "unit change" ? 356 : 180);
    assert.ok(await card.locator(".mini-range").isEnabled());
  });
}

test("a held slider key cannot follow a device change", async ({ page, switchToSecondDevice }) => {
  const card = await mountMini(page);
  await card.locator(".mini-range").focus();
  await page.keyboard.down("ArrowRight");
  await switchToSecondDevice();
  await page.keyboard.down("ArrowRight");
  await page.keyboard.up("ArrowRight");
  assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: 181 }]);
  await card.locator(".mini-range").press("ArrowRight");
  assert.equal((await writes(page)).at(-1).entity_id, "number.renamed_target_2");
});

test("releasing a drag while Mini is detached leaves the next assistive edit usable", async ({ page }) => {
  const card = await mountMini(page);
  await drag(page, card);
  await page.evaluate(() => demo.card.remove());
  await page.mouse.up();
  await page.evaluate(() => document.querySelector("main").append(demo.card));
  await page.waitForFunction(() => !demo.card._loading);
  assert.deepEqual(await writes(page), []);
  await card.locator(".mini-range").evaluate(slider => {
    slider.value = 192;
    slider.dispatchEvent(new Event("input"));
    slider.dispatchEvent(new Event("change"));
  });
  assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: 192 }]);
});

test("assistive input still works after cancelling a drag", async ({ page }) => {
  const card = await mountMini(page);
  await drag(page, card);
  await page.keyboard.press("Escape");
  await page.mouse.up();
  await card.locator(".mini-range").evaluate(slider => {
    slider.value = 195;
    slider.dispatchEvent(new Event("input"));
    slider.dispatchEvent(new Event("change"));
  });
  assert.deepEqual(await writes(page), [{ entity_id: "number.renamed_target", value: 195 }]);
});

test("an invalid slider range never writes a target or emits broken editor YAML", async ({ page }) => {
  await mountMini(page);
  const result = await page.evaluate(() => {
    const editor = document.createElement("volcano-mini-card-editor");
    editor.setConfig({ device: "volcano-one", slider_min: 170, slider_max: 210 });
    editor.hass = demo.hass;
    const events = [];
    editor.addEventListener("config-changed", event => events.push(event.detail.config));
    const form = editor.shadowRoot.querySelector("ha-form");
    const update = slider_min => form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { slider_min } } }));
    update(211);
    const alert = editor.shadowRoot.querySelector('[role="alert"]');
    const error = alert.textContent;
    editor.setConfig({ device: "volcano-one", slider_min: 165, slider_max: 210 });
    const reloaded = alert.textContent;
    update(211);
    update(190);
    return { events, error, reloaded, after: alert.textContent };
  });
  assert.match(result.error, /minimum/i);
  assert.equal(result.reloaded, "");
  assert.equal(result.after, "");
  assert.deepEqual(result.events, [{ device: "volcano-one", slider_min: 190, slider_max: 210 }]);
  assert.deepEqual(await writes(page), []);
});
