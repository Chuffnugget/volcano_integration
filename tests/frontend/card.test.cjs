const assert = require("node:assert/strict");
const { test, cardResets } = require("./helpers.cjs");
const { mountMini } = require("./browser.cjs");

test("renamed temperature entities keep the default display colours", async ({ page, stateText }) => {
  assert.match(await stateText(), /Current temperature: 180. Target temperature: 180 degrees Celsius/);
  assert.deepEqual(await page.locator("volcano-hybrid-card g.current").evaluate(el => getComputedStyle(el).fill), "rgb(255, 133, 12)");
  assert.equal(await page.locator("volcano-hybrid-card g.target").evaluate(el => getComputedStyle(el).fill), "rgb(244, 245, 240)");
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("heat and air toggle on and off for exactly the selected device", async ({ page, button, iconLit }) => {
  for (const role of ["heat", "air"]) {
    assert.equal(await iconLit(role), false);
    await button(role).click();
    assert.equal(await button(role).getAttribute("aria-pressed"), "true");
    assert.equal(await iconLit(role), true);
    await button(role).click();
    assert.equal(await button(role).getAttribute("aria-pressed"), "false");
    assert.equal(await iconLit(role), false);
  }
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => [call.service, call.data.device_id])), [
    ["heat_on", "volcano-one"], ["heat_off", "volcano-one"], ["pump_on", "volcano-one"], ["pump_off", "volcano-one"],
  ]);
});

for (const [role, key, stop, start] of [
  ["heat", "Enter", "heat_off", "heat_on"],
  ["air", "Space", "pump_off", "pump_on"],
  ["power", "Enter", "disconnect", "connect"],
]) {
  test(`releasing the mouse after a keyboard stop keeps ${role} off until a new click`, async ({
    page, button, holdButton,
  }) => {
    if (role !== "power") await page.evaluate(role => demo.update(role, "ON"), role);
    await holdButton(role);
    await page.keyboard.press(key);
    await page.waitForFunction(role => role === "power"
      ? demo.hass.states[demo.ids.connection].state === "DISCONNECTED"
      : demo.hass.states[demo.ids[role]].state === "OFF", role);
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), [stop]);
    await button(role).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), [stop, start]);
  });
}

test("a held mouse press cannot follow a keyboard stop to a second device", async ({
  page, holdButton, switchToSecondDevice,
}) => {
  await page.evaluate(() => demo.update("heat", "ON"));
  await holdButton("heat");
  await page.keyboard.press("Space");
  await switchToSecondDevice();
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => [call.service, call.data.device_id])), [
    ["heat_off", "volcano-one"],
  ]);
});

test("an assistive click works during a held mouse press and on its own", async ({
  page, button, holdButton,
}) => {
  await page.evaluate(() => demo.update("heat", "ON"));
  await holdButton("heat");
  await button("heat").evaluate(el => el.click());
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_off"]);
  await button("heat").evaluate(el => el.click());
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_off", "heat_on"]);
});

test("Space works once if the browser delivers the keys without a click", async ({ page, button }) => {
  await button("heat").evaluate(el => {
    el.focus();
    const key = type => el.dispatchEvent(new KeyboardEvent(type, { key: " ", cancelable: true }));
    key("keyup");
    key("keydown");
    key("keyup");
    key("keyup");
  });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_on"]);
  await button("heat").press("Space");
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_on", "heat_off"]);
});

test("a pointer click needs its own uncancelled press", async ({ page, button }) => {
  await button("heat").evaluate(el => {
    el.dispatchEvent(new PointerEvent("pointerdown", { pointerId: 7 }));
    el.dispatchEvent(new PointerEvent("click", { pointerId: 8, detail: 1 }));
    el.dispatchEvent(new PointerEvent("pointercancel", { pointerId: 7 }));
    el.dispatchEvent(new PointerEvent("click", { pointerId: 7, detail: 1 }));
  });
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  await button("heat").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_on"]);
});

test("releasing OFF after an external stop cannot restart heat or air", async ({ page, button, holdButton }) => {
  for (const role of ["heat", "air"]) {
    await page.evaluate(role => demo.update(role, "ON"), role);
    await holdButton(role);
    await page.evaluate(role => demo.update(role, "OFF"), role);
    await page.mouse.up();
    assert.equal(await button(role).getAttribute("aria-pressed"), "false");
  }
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

for (const layout of ["Hybrid", "Mini"]) {
  for (const input of ["mouse", "touch"]) {
    test(`${layout} ignores a ${input} press begun on disabled HEAT during Stop all`, async ({ page, enableExtras }) => {
      if (layout === "Mini") await mountMini(page, { show_stop_all: true });
      else await enableExtras();
      await page.evaluate(() => {
        demo.update("air", "ON");
        demo.pauseServices = ["stop_all"];
      });
      await page.locator(".stop-all").click();
      const heat = page.locator("button.heat");
      assert.ok(await heat.isDisabled());
      const box = await heat.boundingBox();
      const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
      const session = await page.context().newCDPSession(page);
      if (input === "touch") {
        await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
        await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
      } else {
        await page.mouse.move(point.x, point.y);
        await page.mouse.down();
      }
      await page.evaluate(() => demo.resumeServices.stop_all());
      await page.waitForFunction(() => !demo.card._stopping);
      assert.ok(await heat.isEnabled());
      if (input === "touch") {
        await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
      } else await page.mouse.up();
      assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all"]);
      await heat.press("Space");
      assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all", "heat_on"]);
    });
  }

  for (const role of ["heat", "air"]) {
    test(`${layout} discards an old ${role} stop after a physical restart`, async ({ page }) => {
      if (layout === "Mini") await mountMini(page);
      const control = page.locator(`button.${role}`);
      await page.evaluate(role => demo.update(role, "ON"), role);
      for (const input of ["mouse", "keyboard"]) {
        if (input === "mouse") { await control.hover(); await page.mouse.down(); }
        else { await control.focus(); await page.keyboard.down("Space"); }
        await page.evaluate(role => {
          demo.update(role, "OFF");
          demo.update(role, "ON");
        }, role);
        if (input === "mouse") await page.mouse.up();
        else await page.keyboard.up("Space");
        assert.deepEqual(await page.evaluate(() => demo.calls), []);
      }
      await control.click();
      assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), [role === "heat" ? "heat_off" : "pump_off"]);
    });
  }
}

test("a held start cannot survive a temporarily unavailable ON button", async ({ page, holdButton }) => {
  await holdButton("heat");
  await page.evaluate(() => {
    demo.update("heatOn", "unavailable");
    demo.update("heatOn", "unknown");
  });
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

for (const role of ["heat", "air"]) {
  test(`an unavailable ${role} start button still allows OFF`, async ({ page, button }) => {
    await page.evaluate(role => demo.update(`${role}On`, "unavailable"), role);
    assert.equal(await button(role).isDisabled(), true);
    await page.evaluate(role => demo.card._action(role), role);
    assert.equal(await page.evaluate(() => demo.calls.length), 0);
    await page.evaluate(role => demo.update(role, "ON"), role);
    await button(role).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), [role === "heat" ? "heat_off" : "pump_off"]);
    assert.equal(await button(role).isDisabled(), true);
    await page.evaluate(role => demo.update(`${role}On`, "unknown"), role);
    assert.equal(await button(role).isEnabled(), true);
  });
}

test("heat stays off on touch release until a fresh tap", async ({ page, button }) => {
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
  const box = await button("heat").boundingBox();
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await page.evaluate(() => demo.update("heat", "ON"));
  await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
  await page.evaluate(() => demo.update("heat", "OFF"));
  await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
  await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await page.waitForFunction(() => demo.calls.length > 0);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["heat_on"]);
});

test("a press cannot act on a different device or reverse a Bluetooth disconnect", async ({
  page, holdButton, switchToSecondDevice,
}) => {
  await holdButton("heat");
  await switchToSecondDevice();
  await page.mouse.up();
  await holdButton("power");
  await page.evaluate(() => {
    demo.hass.states[demo.ids.connection + "_2"].state = "DISCONNECTED";
    demo.card.hass = demo.hass;
  });
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("connection and output icons clear when Bluetooth drops", async ({ page, iconLit }) => {
  await page.evaluate(() => { demo.update("heat", "ON"); demo.update("air", "ON"); });
  assert.equal(await iconLit("bluetooth"), true);
  for (const state of ["CONNECTING", "DISCONNECTED", "unavailable", "unknown"]) {
    await page.evaluate(state => demo.update("connection", state, { connection_requested: true }), state);
    for (const role of ["bluetooth", "heat", "air"]) {
      assert.equal(await page.locator(`volcano-hybrid-card .${role}-icon`).evaluate(el => getComputedStyle(el).opacity), "0");
    }
  }
  await page.evaluate(() => demo.update("connection", "CONNECTED"));
  for (const role of ["bluetooth", "heat", "air"]) assert.equal(await iconLit(role), true);
  await page.evaluate(() => { demo.update("heat", "unknown"); demo.update("air", "unavailable"); });
  for (const role of ["heat", "air"]) assert.equal(await iconLit(role), false);
});

test("screen icons and the power button align on desktop and mobile", async ({ page }) => {
  for (const width of [820, 360]) {
    await page.setViewportSize({ width, height: 850 });
    const boxes = await page.evaluate(() => {
      const root = demo.card.shadowRoot;
      const box = selector => root.querySelector(selector).getBoundingClientRect().toJSON();
      return {
        icons: ["bluetooth", "power", "air", "heat"].map(role => box(`.${role}-icon`)),
        screen: box(".face > rect"), power: box("button.power"), current: box("g.current"),
      };
    });
    for (let i = 0; i < boxes.icons.length; i++) {
      const icon = boxes.icons[i];
      assert.ok(icon.top > boxes.screen.top && icon.bottom < boxes.screen.bottom);
      assert.ok(icon.left > boxes.screen.left && icon.right < boxes.current.left);
      if (i) assert.ok(icon.top > boxes.icons[i - 1].bottom);
    }
    const power = boxes.icons[1];
    assert.ok(boxes.power.left < power.left && boxes.power.right > power.right);
    assert.ok(boxes.power.top < power.top && boxes.power.bottom > power.bottom);
    // Click the visible symbol, rather than relying on the overlay's own centre.
    await page.mouse.click(power.x + power.width / 2, power.y + power.height / 2);
    assert.equal(await page.evaluate(() => demo.calls.at(-1).service), "disconnect");
    await page.evaluate(() => demo.update("connection", "CONNECTED"));
  }
});

test("status text is vertically centred for single and wrapped messages", async ({ page }) => {
  for (const width of [820, 360]) {
    await page.setViewportSize({ width, height: 850 });
    await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
    for (const longMessage of [false, true]) {
      if (longMessage) {
        await page.evaluate(() => { demo.registry[0].disabled_by = "user"; demo.registryChanged(); });
        await page.waitForFunction(() => demo.card.shadowRoot.querySelector(".status").textContent.includes("Current Temperature"));
      }
      const spacing = await page.locator("volcano-hybrid-card .status").evaluate(el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const text = range.getBoundingClientRect();
        const box = el.getBoundingClientRect();
        return { top: text.top - box.top, bottom: box.bottom - text.bottom, lines: range.getClientRects().length, overflow: el.scrollWidth > el.clientWidth };
      });
      assert.ok(Math.abs(spacing.top - spacing.bottom) <= 1, JSON.stringify(spacing));
      assert.equal(spacing.overflow, false);
      if (width === 360 && longMessage) assert.ok(spacing.lines > 1);
    }
    await page.evaluate(() => { demo.registry[0].disabled_by = null; demo.registryChanged(); });
    await page.waitForFunction(() => demo.card.shadowRoot.querySelector(".status").textContent.includes("disconnected"));
  }
});

test("Power can connect or cancel while the heater and pump are offline", async ({ page, button, stateText }) => {
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  for (const key of ["heat", "air", "increase", "decrease"]) assert.equal(await button(key).isDisabled(), true);
  assert.match(await stateText(), /Current temperature: unavailable. Target temperature: unavailable/);
  await button("power").click();
  assert.deepEqual(await page.evaluate(() => demo.calls[0]), {
    domain: "volcano_integration", service: "connect", data: { device_id: "volcano-one", wait_until_connected: false },
  });
  await button("power").click();
  assert.equal(await page.evaluate(() => demo.calls[1].service), "disconnect");
});

test("unknown readings stay blank and block startup", async ({ page, button, stateText }) => {
  await page.evaluate(() => { demo.update("current", "unknown"); demo.update("target", "unavailable"); demo.update("heat", "unknown"); });
  assert.match(await stateText(), /Current temperature: unavailable. Target temperature: unavailable/);
  assert.equal(await button("heat").isDisabled(), true);
  assert.equal(await button("increase").isDisabled(), true);
});

test("power cancels retries while the disconnected device is in backoff", async ({ page, button }) => {
  await page.evaluate(() => demo.update("connection", "DISCONNECTED", { connection_requested: true }));
  assert.match(await button("power").getAttribute("aria-label"), /Cancel/);
  await button("power").click();
  assert.equal(await page.evaluate(() => demo.calls[0].service), "disconnect");
  assert.equal(await button("power").getAttribute("aria-label"), "Connect Bluetooth");
});

test("power uses the shared shutdown action and keeps failures visible", async ({ page, button, iconLit }) => {
  await page.evaluate(() => {
    demo.update("heat", "ON"); demo.update("air", "ON");
    demo.failure = "Volcano did not confirm that heat and air are off. Bluetooth is still connected.";
  });
  assert.match(await button("power").getAttribute("aria-label"), /Turn off heat and air/);
  await button("power").click();
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /did not confirm/);
  assert.equal(await iconLit("bluetooth"), true);
  assert.equal(await iconLit("heat"), true);
  assert.equal(await iconLit("air"), true);
  await page.evaluate(() => { demo.failure = null; demo.pause = true; });
  await button("power").click();
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "Turning off heat and air…");
  await page.evaluate(() => demo.resume());
  await page.waitForFunction(() => !demo.card.shadowRoot.querySelector(".bluetooth-icon").classList.contains("active"));
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "volcano_integration", service: "disconnect", data: { device_id: "volcano-one" } },
    { domain: "volcano_integration", service: "disconnect", data: { device_id: "volcano-one" } },
  ]);
  assert.equal(await iconLit("bluetooth"), false);
});

for (const reset of cardResets) {
  for (const role of ["heat", "air"]) {
    test(`${role} OFF stays busy and reports failures after a ${reset}`, async ({ page, button, resetCard }) => {
      await page.evaluate(role => {
        demo.update(role, "ON");
        demo.hass.callService = (_, service) => new Promise((_, reject) => {
          demo.calls.push(service);
          demo.failOff = () => reject(new Error("Could not confirm OFF. Check the Volcano."));
        });
      }, role);
      await button(role).click();
      await resetCard(reset);
      const status = page.locator("volcano-hybrid-card .status");
      assert.match(await status.textContent(), /Sending/);
      assert.equal(await button(role).isDisabled(), true);
      await page.evaluate(() => demo.failOff());
      assert.match(await status.textContent(), /Could not confirm OFF/);
      assert.equal(await button(role).isEnabled(), true);
      assert.deepEqual(await page.evaluate(() => demo.calls), [role === "heat" ? "heat_off" : "pump_off"]);
    });
  }
  test(`a successful start still waits for its status after a ${reset}`, async ({ page, button, resetCard }) => {
    await page.evaluate(() => { demo.confirm = false; });
    await button("heat").click();
    await resetCard(reset);
    assert.equal(await button("heat").isDisabled(), true);
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for heat/);
    await page.evaluate(() => demo.update("heat", "ON"));
    assert.equal(await button("heat").isEnabled(), true);
  });
  test(`Disconnect stays busy and reports failures after a ${reset}`, async ({
    page, button, switchToSecondDevice, resetCard,
  }) => {
    await page.evaluate(() => {
      demo.hass.callService = () => new Promise((_, reject) => {
        demo.failDisconnect = () => reject(new Error("Outputs still on. Check the Volcano."));
      });
    });
    await button("power").click();
    await resetCard(reset);
    const status = page.locator("volcano-hybrid-card .status");
    assert.match(await status.textContent(), /Turning off heat and air/);
    for (const key of ["power", "heat", "air", "increase"]) assert.equal(await button(key).isDisabled(), true);
    await page.evaluate(() => demo.failDisconnect());
    assert.match(await status.textContent(), /Outputs still on/);
    assert.equal(await button("power").isEnabled(), true);
    await page.evaluate(() => demo.card.setConfig({ ...demo.card._config, colors: {} }));
    assert.match(await status.textContent(), /Outputs still on/);
    await switchToSecondDevice();
    assert.equal(await status.textContent(), "");
  });
}

test("a missing control hint leaves power progress and Bluetooth status visible", async ({ page, button }) => {
  await page.evaluate(() => {
    demo.registry[0].disabled_by = "user";
    demo.registryChanged();
    demo.pauseServices = ["disconnect"];
  });
  const status = page.locator("volcano-hybrid-card .status");
  assert.match(await status.textContent(), /Current Temperature/);
  await button("power").click();
  assert.match(await status.textContent(), /Turning off heat and air/);
  await page.evaluate(() => demo.resumeServices.disconnect());
  assert.match(await status.textContent(), /Bluetooth disconnected.*Current Temperature/);
  await page.evaluate(() => demo.update("connection", "CONNECTING"));
  assert.match(await status.textContent(), /Connecting/);
});

test("failed commands surface their error without pretending the heater turned on", async ({
  page, button, iconLit,
}) => {
  await page.evaluate(() => { demo.failure = "Bluetooth write failed"; });
  await button("heat").click();
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Bluetooth write failed/);
  assert.equal(await button("heat").getAttribute("aria-pressed"), "false");
  assert.equal(await iconLit("heat"), false);
});

test("heat waits for confirmation before accepting another press", async ({ page, button, iconLit }) => {
  await page.evaluate(() => { demo.confirm = false; });
  await button("heat").click();
  assert.equal(await button("heat").isDisabled(), true);
  assert.equal(await button("heat").getAttribute("aria-pressed"), "false");
  assert.equal(await iconLit("heat"), false);
  await page.evaluate(() => demo.update("heat", "ON"));
  assert.equal(await button("heat").isDisabled(), false);
  assert.equal(await button("heat").getAttribute("aria-pressed"), "true");
  assert.equal(await iconLit("heat"), true);
});

test("disconnect clears a pending command after a timeout", async ({ page, button }) => {
  await page.clock.install();
  await page.evaluate(() => { demo.confirm = false; });
  await button("air").click();
  await page.clock.runFor(5100);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation/);
  assert.equal(await button("air").getAttribute("aria-pressed"), "false");
  await button("heat").click();
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Bluetooth disconnected/);
});

test("phone layout stays within the viewport and keyboard controls work", async ({ page, button }) => {
  await page.setViewportSize({ width: 360, height: 720 });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await button("heat").focus();
  await page.keyboard.press("Enter");
  assert.equal(await button("heat").getAttribute("aria-pressed"), "true");
});

for (const air of ["pump_on", "pump_off"]) {
  test(`a slow ${air} leaves heater OFF and Disconnect available`, async ({ page, button }) => {
    await page.evaluate(air => {
      demo.update("heat", "ON");
      demo.update("air", air === "pump_on" ? "OFF" : "ON");
      demo.pauseServices = [air, "heat_off"];
    }, air);
    await button("air").click();
    assert.equal(await button("heat").isEnabled(), true);
    await button("heat").click();
    for (const name of ["heat", "air", "increase"]) assert.equal(await button(name).isDisabled(), true);
    assert.equal(await button("power").isEnabled(), true);
    await button("power").click();
    await page.evaluate(air => {
      // Both earlier replies arrive after Disconnect has already stopped the device.
      demo.confirm = false;
      demo.resumeServices[air]();
      demo.resumeServices.heat_off();
    }, air);
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), [air, "heat_off", "disconnect"]);
    assert.match(await page.locator(".status").textContent(), /Bluetooth disconnected/);
  });
}

test("separate OFF confirmations can arrive in either order", async ({ page, button }) => {
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.update("air", "ON");
    demo.confirm = false;
  });
  await button("heat").click();
  assert.equal(await button("air").isEnabled(), true);
  await button("air").click();
  await page.evaluate(() => demo.update("air", "OFF"));
  assert.equal(await button("air").isDisabled(), true);
  assert.equal(await button("heat").isDisabled(), true);
  assert.equal(await button("power").isEnabled(), true);
  assert.match(await page.locator(".status").textContent(), /Waiting for heat/);
  await page.evaluate(() => demo.update("heat", "OFF"));
  assert.equal(await button("heat").isEnabled(), true);
  assert.equal(await button("air").isEnabled(), true);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["heat_off", "pump_off"]);
});

test("OFF takes priority over a pending temperature change", async ({ page, button, iconLit }) => {
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.pauseServices = ["set_value", "heat_off"];
  });
  await button("increase").click();
  assert.equal(await button("air").isDisabled(), true);
  assert.equal(await button("power").isEnabled(), true);
  assert.equal(await button("heat").isEnabled(), true);
  await button("heat").click();
  await page.evaluate(() => demo.resumeServices.set_value());
  assert.equal(await button("heat").isDisabled(), true);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Sending/);
  await page.evaluate(() => demo.resumeServices.heat_off());
  assert.equal(await iconLit("heat"), false);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "heat_off"]);
});
