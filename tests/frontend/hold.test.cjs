const assert = require("node:assert/strict");
const { test } = require("./helpers.cjs");

test("releasing an accelerated hold sends the final target", async ({ page, holdButton }) => {
  await page.clock.install();
  await page.evaluate(() => {
    demo.update("target", "80");
    demo.card.setConfig({ device: "volcano-one", temperature_acceleration: 300 });
    const send = demo.hass.callService;
    demo.sentAt = [];
    demo.hass.callService = (...args) => { demo.sentAt.push(performance.now()); return send(...args); };
  });
  await holdButton("increase");
  await page.clock.runFor(4000);
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 100));
  const held = await page.evaluate(() => ({
    sentAt: demo.sentAt.slice(),
    selected: Number(demo.card.shadowRoot.querySelector(".temperatures").textContent.match(/Target temperature: (\d+)/)[1]),
  }));
  assert.ok(held.selected > 120, "the preview must keep accelerating between device writes");
  assert.ok(held.sentAt.length <= 15, `too many writes during a four-second hold: ${held.sentAt.length}`);
  held.sentAt.slice(1).forEach((time, index) => assert.ok(time - held.sentAt[index] >= 299));
  await page.mouse.up();
  await page.waitForFunction(() => !demo.card._targetRequest && !demo.card._busy);
  assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), held.selected);
  const count = await page.evaluate(() => demo.calls.length);
  await page.clock.runFor(1000);
  assert.equal(await page.evaluate(() => demo.calls.length), count);
});

for (const direction of ["increase", "decrease"]) {
  test(`mouse hold repeats ${direction} and release adds no extra step`, async ({ page, holdButton }) => {
    await page.clock.install();
    await holdButton(direction);
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    await page.evaluate(() => demo.update("current", "181"));
    await page.clock.runFor(900);
    const values = await page.evaluate(() => demo.calls.map(call => call.data.value));
    const selected = await page.locator("volcano-hybrid-card g.target").getAttribute("data-value");
    const step = direction === "increase" ? 1 : -1;
    assert.ok(values.length >= 2);
    assert.equal(values[0], 180 + step);
    values.slice(1).forEach((value, index) => assert.ok((value - values[index]) * step > 0));
    await page.mouse.up();
    await page.clock.runFor(2000);
    assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), Number(selected));
    assert.ok(await page.evaluate(() => demo.calls.length) <= values.length + 1);
    assert.equal(await page.locator("volcano-hybrid-card g.target").getAttribute("data-value"), selected);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  });
}

for (const deviceUnit of ["C", "F"]) {
  for (const direction of ["increase", "decrease"]) {
    test(`a long ${deviceUnit} ${direction} hold tolerates slow replies`, async ({ page, holdButton }) => {
      await page.clock.install();
      await page.evaluate(({ deviceUnit, direction }) => {
        demo.update("target", direction === "increase" ? "80" : "180");
        demo.setDeviceUnit(deviceUnit);
        demo.confirm = false;
        const send = demo.hass.callService;
        demo.hass.callService = async (...args) => {
          await send(...args);
          setTimeout(() => demo.update("target", String(Math.round(args[2].value * 10) / 10)), 2200);
        };
        demo.displayChanges = [];
        const target = demo.card.shadowRoot.querySelector("g.target");
        new MutationObserver(() => demo.displayChanges.push({ time: performance.now(), value: Number(target.dataset.value) }))
          .observe(target, { attributes: true, attributeFilter: ["data-value"] });
      }, { deviceUnit, direction });
      await holdButton(direction);
      await page.clock.runFor(6500);
      await page.clock.pauseAt(await page.evaluate(() => Date.now() + 100));
      const { changes, calls, selected } = await page.evaluate(() => ({
        changes: demo.displayChanges, calls: demo.calls.length,
        selected: Number(demo.card.shadowRoot.querySelector("g.target").dataset.value),
      }));
      assert.ok(changes.length > 60);
      assert.ok(calls <= 4, "slow confirmations must not create a backlog of commands");
      changes.slice(1).forEach((change, index) => {
        assert.equal(change.value - changes[index].value, direction === "increase" ? 1 : -1);
        assert.ok(change.time - changes[index].time <= (index === 0 ? 450 : 180), "device updates must not pause the preview");
      });
      await page.mouse.up();
      await page.clock.runFor(5000);
      assert.equal(Number(await page.locator("volcano-hybrid-card g.target").getAttribute("data-value")), selected);
      assert.equal(await page.evaluate(() => Boolean(demo.card._targetRequest || demo.card._busy || demo.card._pending)), false);
      assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    });
  }
}

test("a slow write queues only the last target", async ({ page, button, stateText, holdButton }) => {
  await page.clock.install();
  await page.evaluate(() => {
    demo.pause = true;
    const send = demo.hass.callService;
    demo.inFlight = 0; demo.maxInFlight = 0;
    demo.hass.callService = async (...args) => {
      demo.maxInFlight = Math.max(demo.maxInFlight, ++demo.inFlight);
      try { await send(...args); } finally { demo.inFlight--; }
    };
  });
  await holdButton("increase");
  await page.clock.runFor(1000);
  await page.mouse.up();
  const selected = await page.evaluate(() => demo.card._targetRequest.value);
  assert.ok(selected > 185);
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  assert.equal(await button("increase").isDisabled(), false);
  assert.equal(await button("heat").isDisabled(), true);
  assert.match(await stateText(), new RegExp(`Target temperature: ${selected}`));
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), `Setting target to ${selected} °C…`);
  await page.evaluate(() => { demo.pause = false; demo.resume(); });
  await page.waitForFunction(() => !demo.card._targetRequest && !demo.card._busy);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [181, selected]);
  assert.equal(await page.evaluate(() => demo.maxInFlight), 1);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("rapid taps can reverse a pending temperature change", async ({ page, button, stateText }) => {
  await page.evaluate(() => { demo.confirm = false; });
  await button("increase").click();
  await button("increase").click();
  await button("decrease").click();
  await button("decrease").click();
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  assert.match(await stateText(), /Target temperature: 180/);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "Setting target to 180 °C…");
  await page.evaluate(() => demo.update("target", "181"));
  await page.waitForFunction(() => demo.calls.length === 2);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [181, 180]);
  await page.evaluate(() => demo.update("target", "180"));
  await page.waitForFunction(() => !demo.card._targetRequest);
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("Fahrenheit hold previews whole degrees and converts the coalesced target once", async ({
  page, stateText, holdButton,
}) => {
  await page.clock.install();
  await page.evaluate(() => { demo.setDeviceUnit("F"); demo.pause = true; });
  await holdButton("increase");
  await page.clock.runFor(800);
  const selected = await page.evaluate(() => demo.card._targetRequest.value);
  assert.ok(selected >= 360);
  assert.match(await stateText(), new RegExp(`Target temperature: ${selected} degrees Fahrenheit`));
  await page.mouse.up();
  await page.evaluate(() => { demo.pause = false; demo.resume(); });
  await page.waitForFunction(() => !demo.card._targetRequest);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [180.5556, Number(((selected - 32) * 5 / 9).toFixed(4))]);
  assert.match(await stateText(), new RegExp(`Target temperature: ${selected} degrees Fahrenheit`));
});

for (const [direction, temperature, expected] of [["increase", "229", 230], ["decrease", "41", 40]]) {
  test(`holding ${direction} stops at the temperature limit`, async ({ page, button, holdButton }) => {
    await page.clock.install();
    await page.evaluate(value => demo.update("target", value), temperature);
    await holdButton(direction);
    await page.clock.runFor(3000);
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [expected]);
    assert.equal(await button(direction).isDisabled(), true);
    assert.equal(await page.evaluate(() => demo.card._hold), null);
  });
}

for (const ending of ["touchEnd", "touchCancel"]) {
  test(`real touch hold repeats and ${ending} stops it without a duplicate click`, async ({ page, button }) => {
    await page.clock.install();
    await page.setViewportSize({ width: 360, height: 720 });
    const session = await page.context().newCDPSession(page);
    await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
    const box = await button("increase").boundingBox();
    await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [{ x: box.x + box.width / 2, y: box.y + box.height / 2 }] });
    await page.clock.runFor(900);
    await page.clock.pauseAt(await page.evaluate(() => Date.now() + 100));
    const count = await page.evaluate(() => demo.calls.length);
    const selected = Number(await page.locator("volcano-hybrid-card g.target").getAttribute("data-value"));
    assert.ok(selected >= 185);
    assert.ok(count >= 2);
    await session.send("Input.dispatchTouchEvent", { type: ending, touchPoints: [] });
    await page.clock.runFor(2000);
    assert.ok(await page.evaluate(() => demo.calls.length) <= count + 1);
    assert.equal(await page.evaluate(() => demo.calls.at(-1).data.value), selected);
    assert.equal(Number(await page.locator("volcano-hybrid-card g.target").getAttribute("data-value")), selected);
    assert.equal(await page.evaluate(() => demo.card._hold), null);
    await session.detach();
  });
}

for (const interruption of ["blur", "hidden", "capture_lost", "pointer_cancel", "move_away"]) {
  test(`holding stops after ${interruption}`, async ({ page, holdButton }) => {
    await page.clock.install();
    await holdButton("increase");
    await page.clock.runFor(650);
    if (interruption === "move_away") await page.mouse.move(0, 0);
    else await page.evaluate(kind => {
      if (kind === "blur") window.dispatchEvent(new Event("blur"));
      if (kind === "hidden") {
        Object.defineProperty(document, "hidden", { value: true, configurable: true });
        document.dispatchEvent(new Event("visibilitychange"));
      }
      const hold = demo.card._hold;
      if (kind === "capture_lost") hold.button.releasePointerCapture(hold.pointerId);
      if (kind === "pointer_cancel") hold.button.dispatchEvent(new PointerEvent("pointercancel", { pointerId: hold.pointerId }));
    }, interruption);
    // A capture release is delivered on the next pointer event by Chromium.
    if (interruption === "capture_lost") await page.mouse.move(400, 10);
    const count = await page.evaluate(() => demo.calls.length);
    await page.clock.runFor(2000);
    await page.mouse.up();
    assert.equal(await page.evaluate(() => demo.calls.length), count);
    assert.equal(await page.evaluate(() => demo.card._hold), null);
  });
}

function renameTarget() {
  demo.hass.states["number.new_name"] = demo.hass.states[demo.ids.target];
  demo.registry.find(entry => entry.entity_id === demo.ids.target).entity_id = "number.new_name";
  demo.registryChanged();
}

for (const direction of ["increase", "decrease"]) {
  for (const change of ["unit change", "entity rename"]) {
    test(`${change} ends a held ${direction} between confirmed writes`, async ({ page, holdButton, button }) => {
      await page.clock.install();
      const from = direction === "increase" ? "C" : "F";
      await page.evaluate(unit => demo.setDeviceUnit(unit), from);
      await holdButton(direction);
      await page.clock.runFor(100);
      // The first step is confirmed before the repeat timer fires.
      assert.ok(await page.evaluate(() => demo.card._hold && !demo.card._targetRequest));
      if (change === "entity rename") await page.evaluate(renameTarget);
      else await page.evaluate(unit => demo.setDeviceUnit(unit), from === "C" ? "F" : "C");

      await page.clock.runFor(1100);
      await page.mouse.up();
      await page.clock.runFor(500);
      assert.equal(await page.evaluate(() => demo.calls.length), 1);
      await button(direction).click();
      assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.entity_id)), [
        "number.renamed_target", change === "entity rename" ? "number.new_name" : "number.renamed_target",
      ]);
    });
  }
}

for (const change of ["disconnect", "unit", "entity", "rename", "config", "remove", "connection"]) {
  test(`${change} cancels held and queued changes while an old command finishes`, async ({ page, holdButton }) => {
    await page.clock.install();
    await page.evaluate(() => { demo.pause = true; });
    await holdButton("increase");
    await page.clock.runFor(800);
    if (change === "rename") await page.evaluate(renameTarget);
    await page.evaluate(kind => {
      if (kind === "disconnect") demo.update("connection", "DISCONNECTED");
      if (kind === "unit") demo.setDeviceUnit("F");
      if (kind === "entity") {
        demo.registry.find(entry => entry.entity_id === demo.ids.target).disabled_by = "user";
        demo.registryChanged();
      }
      if (kind === "config") demo.card.setConfig({ device: "volcano-two" });
      if (kind === "remove") demo.card.remove();
      if (kind === "connection") {
        demo.hass.connection = { ...demo.hass.connection };
        demo.card.hass = demo.hass;
      }
    }, change);
    await page.clock.runFor(1000);
    await page.mouse.up();
    await page.evaluate(() => { demo.pause = false; demo.resume(); });
    await page.clock.runFor(6000);
    assert.equal(await page.evaluate(() => demo.calls.length), 1);
    assert.equal(await page.evaluate(() => Boolean(demo.card._hold || demo.card._targetRequest || demo.card._pending)), false);
    assert.equal(await page.locator("volcano-hybrid-card .status").count() > 0 ? await page.locator("volcano-hybrid-card .status").evaluate(el => el.classList.contains("error")) : false, false);
  });
}

for (const change of ["disconnect", "unit", "config", "remove", "stop_all"]) {
  test(`${change} cancels a scheduled hold write before it reaches the device`, async ({ page, holdButton }) => {
    await page.clock.install();
    await page.evaluate(() => demo.card.setConfig({ device: "volcano-one", show_stop_all: true }));
    await holdButton("increase");
    await page.clock.runFor(550);
    await page.evaluate(kind => {
      if (!demo.card._targetSendTimer) throw new Error("Expected a batched temperature write");
      demo.sentBeforeCancel = demo.calls.filter(call => call.domain === "number").length;
      if (kind === "disconnect") demo.update("connection", "DISCONNECTED");
      if (kind === "unit") demo.setDeviceUnit("F");
      if (kind === "config") demo.card.setConfig({ device: "volcano-two" });
      if (kind === "remove") demo.card.remove();
      if (kind === "stop_all") demo.card._stopAll();
    }, change);
    await page.mouse.up();
    await page.clock.runFor(2000);
    assert.equal(await page.evaluate(() => demo.calls.filter(call => call.domain === "number").length), await page.evaluate(() => demo.sentBeforeCancel));
    assert.equal(await page.evaluate(() => Boolean(demo.card._hold || demo.card._targetRequest || demo.card._targetSendTimer)), false);
  });
}

test("a failed temperature write stops repeating and restores the actual target", async ({
  page, stateText, holdButton,
}) => {
  await page.clock.install();
  await page.evaluate(() => { demo.failure = "Bluetooth write failed"; });
  await holdButton("increase");
  await page.clock.runFor(3000);
  await page.mouse.up();
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  assert.match(await stateText(), /Target temperature: 180/);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Bluetooth write failed/);
  assert.equal(await page.evaluate(() => Boolean(demo.card._hold || demo.card._targetRequest)), false);
});

test("unconfirmed temperature writes stop a hold and discard the unsent target", async ({
  page, stateText, holdButton,
}) => {
  await page.clock.install();
  await page.evaluate(() => { demo.confirm = false; });
  await holdButton("increase");
  await page.clock.runFor(6000);
  await page.mouse.up();
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  assert.match(await stateText(), /Target temperature: 180/);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation/);
  await page.evaluate(() => demo.update("target", "181"));
  await page.clock.runFor(2000);
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
});

test("power discards queued temperatures while waiting for target confirmation", async ({ page, button }) => {
  await page.evaluate(() => { demo.confirm = false; });
  await button("increase").click();
  await button("increase").click();
  await page.evaluate(() => { demo.confirm = true; });
  await button("power").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "disconnect"]);
  await page.evaluate(() => demo.update("target", "181"));
  assert.equal(await page.evaluate(() => Boolean(demo.card._targetRequest)), false);
});

test("keyboard temperature clicks adjust once and right clicks do not adjust", async ({ page, button }) => {
  await button("increase").focus();
  await page.keyboard.press("Enter");
  await button("decrease").focus();
  await page.keyboard.press("Space");
  await button("increase").click({ button: "right" });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.value)), [181, 180]);
});

test("hold acceleration defaults to 100% and can be turned off", async ({ page, holdButton }) => {
  await page.clock.install();
  const counts = [];
  for (const acceleration of [0, 100, 300, null]) {
    await page.evaluate(acceleration => {
      demo.calls.length = 0; demo.confirm = false;
      demo.card.setConfig({ device: "volcano-one", ...(acceleration === null ? {} : { temperature_acceleration: acceleration }) });
      demo.update("target", "100");
    }, acceleration);
    await page.waitForFunction(() => !demo.card._loading);
    await holdButton("increase");
    await page.clock.runFor(2400);
    counts.push(await page.evaluate(() => demo.card._targetRequest.value - 100));
    await page.mouse.up();
  }
  assert.ok(counts[0] >= 16 && counts[0] <= 20);
  assert.ok(counts[1] > counts[0]);
  assert.ok(counts[2] > counts[1]);
  assert.ok(Math.abs(counts[3] - counts[1]) <= 1);
});
