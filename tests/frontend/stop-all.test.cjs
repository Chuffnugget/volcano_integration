const assert = require("node:assert/strict");
const { createServer } = require("node:http");
const { test, cardResets } = require("./helpers.cjs");

for (const fault of ["registry failure", "disabled Bluetooth Status", "unavailable Bluetooth Status"]) {
  test(`the default card can turn off both outputs with ${fault}`, async ({ page, button }) => {
    const stop = button("stop-outputs");
    assert.equal(await stop.isVisible(), false);
    await page.evaluate(fault => {
      demo.update("heat", "ON");
      demo.update("air", "ON");
      if (fault === "registry failure") demo.registryFailure = true;
      else if (fault === "disabled Bluetooth Status") {
        demo.registry.find(entry => entry.entity_id === demo.ids.connection).disabled_by = "user";
      } else demo.update("connection", "unavailable");
      demo.registryChanged();
    }, fault);
    await page.waitForFunction(() => !demo.card._loading);
    assert.equal(await stop.isVisible(), true);
    assert.equal(await button("heat").isDisabled(), true);
    await stop.click();
    assert.deepEqual(await page.evaluate(() => demo.calls), [
      { domain: "volcano_integration", service: "stop_all", data: { device_id: "volcano-one" } },
    ]);
    if (fault === "registry failure") {
      await page.evaluate(() => { demo.registryFailure = false; });
      await button("power").click();
    }
    assert.equal(await stop.isVisible(), false);
  });
}

test("an expanded Stop all with no scripts already provides device-only shutdown", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => { demo.registryFailure = true; demo.registryChanged(); });
  await page.waitForFunction(() => demo.card._registryError);
  assert.equal(await button("stop-outputs").isVisible(), false);
  await button("stop-all").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["stop_all"]);
});

test("a failed initial lookup offers a device-only stop even with scripts configured", async ({ page, button }) => {
  await page.evaluate(() => {
    demo.registryFailure = true;
    demo.failure = "Could not confirm OFF";
    demo.card.setConfig({ device: "volcano-one", show_stop_all: true, collapse_extras: true,
      stop_all_entities: ["script.bag"] });
  });
  await page.waitForFunction(() => demo.card._registryError);
  assert.equal(await button("stop-all").isVisible(), false);
  await button("stop-outputs").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "volcano_integration", service: "stop_all", data: { device_id: "volcano-one" } },
  ]);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Could not confirm OFF/);
  assert.equal(await button("stop-outputs").isEnabled(), true);
});

for (const [role, other, service] of [["heat", "air", "heat_on"], ["air", "heat", "pump_on"]]) {
  test(`releasing a held ${role} button after Stop all cannot start it`, async ({
    page, button, holdButton, enableExtras,
  }) => {
    await page.setViewportSize({ width: 1000, height: 1400 });
    await enableExtras();
    await page.evaluate(other => demo.update(other, "ON"), other);
    await holdButton(role);
    await button("stop-all").press("Enter");
    await page.waitForFunction(() => !demo.card._stopping);
    assert.equal(await button(other).getAttribute("aria-pressed"), "false");
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all"]);
    await button(role).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all", service]);
  });

  test(`a panel shutdown cancels an old ${role} start`, async ({ page, holdButton, button }) => {
    await holdButton(role);
    await page.evaluate(role => {
      demo.update(role, "ON");
      demo.update(role, "OFF");
    }, role);
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
    await button(role).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), [service]);
  });

  test(`reconnecting Bluetooth cancels a held ${role} start`, async ({ page, holdButton }) => {
    await holdButton(role);
    await page.evaluate(() => {
      demo.update("connection", "DISCONNECTED");
      demo.update("connection", "CONNECTED");
    });
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
  });
}

for (const control of ["air", "run-pump", 'script-run[data-entity="script.session"]']) {
  test(`a press on disabled ${control} cannot start it after shutdown`, async ({
    page, button, holdButton, enableScriptButtons,
  }) => {
    await page.setViewportSize({ width: 820, height: 1400 });
    await enableScriptButtons({ show_stop_all: true, show_timed_pump: true });
    await page.evaluate(() => { demo.pauseServices = ["stop_all"]; });
    await button("stop-all").click();
    assert.ok(await button(control).isDisabled());
    await holdButton(control);
    await page.evaluate(() => demo.resumeServices.stop_all());
    await page.waitForFunction(() => !demo.card._stopping);
    assert.ok(await button(control).isEnabled());
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all"]);
  });
}

test("Stop all can interrupt other controls without forgetting a pending Disconnect", async ({
  page, button, iconLit, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("heat", "ON");
    const service = demo.hass.callService;
    demo.hass.callService = (...args) => args[1] === "disconnect"
      ? new Promise((_, reject) => { demo.failDisconnect = () => reject(new Error("Disconnect failed")); })
      : service(...args);
  });
  await button("power").click();
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.equal(await iconLit("heat"), false);
  assert.equal(await button("heat").isDisabled(), true);
  await page.evaluate(() => demo.failDisconnect());
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Disconnect failed/);
  assert.equal(await button("power").isEnabled(), true);
});

for (const draft of ["140", "17"]) {
  test(`Stop all stays under the pointer when auto shutoff ${draft} is submitted on blur`, async ({
    page, button, iconLit, holdButton, enableExtras,
  }) => {
    await enableExtras();
    await page.evaluate(() => {
      demo.update("heat", "ON");
      demo.update("air", "ON");
      demo.pauseServices = ["set_value"];
    });
    await page.locator("volcano-hybrid-card #shutoff").fill(draft);
    const before = await button("stop-all").boundingBox();
    await holdButton("stop-all");
    assert.deepEqual(await button("stop-all").boundingBox(), before);
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)),
      draft === "140" ? ["set_value", "stop_all"] : ["stop_all"]);
    assert.equal(await iconLit("heat"), false);
    assert.equal(await iconLit("air"), false);
  });
}

test("touching Stop all during a shutoff edit sends the stop once", async ({
  page, button, iconLit, enableExtras,
}) => {
  await enableExtras();
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.pauseServices = ["set_value"];
  });
  await page.locator("volcano-hybrid-card #shutoff").fill("140");
  const box = await button("stop-all").boundingBox();
  const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await session.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
  await session.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
  await page.waitForFunction(() => demo.calls.some(call => call.service === "stop_all"), null, { timeout: 2500 });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "stop_all"]);
  assert.equal(await iconLit("heat"), false);
});

test("Stop all sends only the selected workflows", async ({ page, button, enableExtras }) => {
  await enableExtras({ stop_all_entities: ["script.bag", "automation.timer", "script.cool", "script.bag"] });
  await page.evaluate(() => {
    for (const id of ["script.bag", "automation.timer", "script.cool", "script.unrelated"]) demo.hass.states[id] = { state: "on", attributes: {} };
    demo.update("heat", "ON"); demo.update("air", "ON");
  });
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.deepEqual(await page.evaluate(() => demo.calls), [
    { domain: "volcano_integration", service: "stop_all", data: { device_id: "volcano-one",
      entity_id: ["script.bag", "automation.timer", "script.cool"] } },
  ]);
  assert.equal(await page.evaluate(() => demo.hass.states["script.unrelated"].state), "on");
  assert.equal(await page.evaluate(() => demo.hass.states[demo.ids.connection].state), "CONNECTED");
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("Stop all sends missing targets to HA and displays aggregated backend failures", async ({
  page, button, enableExtras,
}) => {
  await enableExtras({ stop_all_entities: ["script.denied", "automation.timer", "script.missing"] });
  await page.evaluate(() => {
    demo.hass.states["script.denied"] = { state: "on", attributes: {} };
    demo.hass.states["automation.timer"] = { state: "on", attributes: {} };
    demo.failures = { stop_all: "script.denied: Permission denied; script.missing: unavailable; Heat: Bluetooth failed" };
    demo.update("heat", "ON"); demo.update("air", "ON");
  });
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "volcano_integration", service: "stop_all",
    data: { device_id: "volcano-one", entity_id: ["script.denied", "automation.timer", "script.missing"] } }]);
  const status = await page.locator("volcano-hybrid-card .status").textContent();
  assert.match(status, /Could not stop everything/);
  assert.match(status, /script.denied: Permission denied/);
  assert.match(status, /script.missing: unavailable/);
  assert.match(status, /Heat: Bluetooth failed/);
  assert.equal(await button("stop-all").isDisabled(), false);
});

test("a disabled sensor cannot hide Stop all progress or a failed shutdown", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.registry.find(entry => entry.entity_id === demo.ids.current).disabled_by = "user";
    demo.registryChanged();
    demo.hass.callService = () => new Promise((_, reject) => {
      demo.rejectStop = () => reject(new Error("Air OFF was not confirmed. Check the Volcano."));
    });
  });
  const status = page.locator("volcano-hybrid-card .status");
  assert.match(await status.textContent(), /Current Temperature is enabled/);
  await button("stop-all").click();
  assert.match(await status.textContent(), /Stopping/);
  await page.evaluate(() => demo.rejectStop());
  assert.match(await status.textContent(), /Could not stop everything.*Air OFF was not confirmed/);
  assert.equal(await button("stop-all").isEnabled(), true);
});

test("a confirmed Stop all does not time out waiting for a disabled status sensor", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.clock.install();
  await page.evaluate(() => {
    demo.registry.find(entry => entry.entity_id === demo.ids.heat).disabled_by = "user";
    demo.registryChanged();
    demo.update("air", "ON");
  });
  await button("stop-all").click();
  await page.clock.runFor(5100);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["stop_all"]);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Heat Status is enabled/);
  assert.equal(await button("stop-all").isEnabled(), true);
});

for (const change of ["disable", "remove", "rename"]) {
  test(`Stop all follows a status sensor ${change} while waiting for confirmation`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(() => {
      demo.update("heat", "ON"); demo.update("air", "ON");
      demo.pauseServices = ["stop_all"]; demo.confirm = false;
    });
    await button("stop-all").click();
    await page.evaluate(change => {
      const index = demo.registry.findIndex(entry => entry.entity_id === demo.ids.heat);
      if (change === "disable") demo.registry[index].disabled_by = "user";
      if (change === "remove") demo.registry.splice(index, 1);
      if (change === "rename") {
        // Confirmation from the old sensor must not override the replacement.
        demo.update("heat", "OFF");
        demo.registry[index].entity_id = "sensor.moved_heat";
        demo.hass.states["sensor.moved_heat"] = { state: "ON", attributes: {} };
      }
      delete demo.hass.states[demo.ids.heat];
      demo.registryChanged();
      demo.resumeServices.stop_all();
    }, change);
    const status = page.locator("volcano-hybrid-card .status");
    assert.match(await status.textContent(), /Waiting for heat and air/);
    await page.evaluate(() => demo.update("air", "OFF"));
    if (change === "rename") {
      assert.match(await status.textContent(), /Waiting for heat and air/);
      await page.evaluate(() => { demo.hass.states["sensor.moved_heat"].state = "OFF"; demo.card.hass = demo.hass; });
    }
    assert.equal(await button("stop-all").isEnabled(), true);
    await page.clock.runFor(5100);
    assert.doesNotMatch(await status.textContent(), /No status confirmation/);
  });
}

test("Stop all discards queued temperatures without waiting for a write", async ({
  page, button, holdButton, enableExtras,
}) => {
  await enableExtras();
  await page.clock.install();
  await page.evaluate(() => { demo.pauseServices = ["set_value", "stop_all"]; });
  await holdButton("increase");
  await page.clock.runFor(900);
  await page.mouse.up();
  await button("stop-all").click();
  assert.equal(await page.evaluate(() => Boolean(demo.card._targetRequest || demo.card._hold)), false);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "stop_all"]);
  assert.equal(await button("stop-all").isDisabled(), true);
  await page.evaluate(() => demo.resumeServices.set_value());
  await page.waitForFunction(() => demo.hass.states[demo.ids.target].state === "181");
  assert.equal(await button("stop-all").isDisabled(), true);
  await page.evaluate(() => demo.resumeServices.stop_all());
  await page.waitForFunction(() => !demo.card._stopping);
  await page.clock.runFor(6000);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["set_value", "stop_all"]);
  assert.deepEqual(await page.evaluate(() => demo.calls[1].data), { device_id: "volcano-one" });
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

test("Stop all waits for heat/air status and reports missing confirmation", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.clock.install();
  await page.evaluate(() => { demo.update("heat", "ON"); demo.update("air", "ON"); demo.confirm = false; });
  await button("stop-all").click();
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for heat and air status/);
  await page.clock.runFor(5500);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation/);
});

for (const [key, service, restart, refresh] of [
  ["stop-all", "stop_all", "heat", "none"],
  ["stop-all", "stop_all", "air", "registry"],
  ["stop-all", "stop_all", "heat", "reconnect"],
  ["heat", "heat_off", "heat", "none"],
  ["air", "pump_off", "air", "reconnect"],
]) {
  test(`${restart} restarts before ${service} replies (refresh: ${refresh})`, async ({ page, button, enableExtras }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(([key, service, restart]) => {
      demo.update(key === "stop-all" ? "heat" : restart, "ON");
      if (key === "stop-all" && restart === "heat") demo.update("air", "ON");
      demo.pauseServices = [service];
      demo.confirm = false;
    }, [key, service, restart]);
    await button(key).click();
    await page.evaluate(async ([restart, refresh]) => {
      // A refresh can hide the whole transition while the sensor IDs stay the same.
      if (refresh !== "none") {
        demo.hass.callWS = () => new Promise(resolve => { demo.finishLookup = () => resolve(demo.registry); });
        if (refresh === "reconnect") {
          demo.hass.connection = { ...demo.hass.connection };
          demo.card.hass = demo.hass;
        } else demo.registryChanged();
        await Promise.resolve();
      }
      demo.update("heat", "OFF");
      demo.update("air", "OFF");
      demo.update(restart, "ON");
      demo.finishLookup?.();
    }, [restart, refresh]);
    assert.equal(await button(key).isDisabled(), true);
    await page.evaluate(service => demo.resumeServices[service](), service);
    assert.equal(await button(restart).getAttribute("aria-pressed"), "true");
    for (const role of ["heat", "air", "power", "stop-all"]) assert.equal(await button(role).isEnabled(), true);
    await page.evaluate(() => { demo.pauseServices = []; demo.confirm = true; });
    await button(restart).click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)),
      [service, restart === "heat" ? "heat_off" : "pump_off"]);
    await page.clock.runFor(5100);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  });
}

test("a pre-existing OFF does not confirm a new Stop all", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.clock.install();
  await page.evaluate(() => { demo.pauseServices = ["stop_all"]; demo.confirm = false; });
  await button("stop-all").click();
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.update("heat", "unknown");
    demo.update("heat", "ON");
    demo.resumeServices.stop_all();
  });
  await page.clock.runFor(5100);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation/);
});

test("a failed stop after an OFF notification still reports the error", async ({ page, button, enableExtras }) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.hass.callService = () => new Promise((_, reject) => {
      demo.failStop = () => reject(new Error("Script cleanup failed"));
    });
  });
  await button("stop-all").click();
  await page.evaluate(() => {
    demo.update("heat", "OFF");
    demo.update("heat", "ON");
    demo.failStop();
  });
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Script cleanup failed/);
  assert.equal(await button("heat").isEnabled(), true);
});

test("Stop all supersedes a pending heat request and ignores its late failure", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(() => {
    const service = demo.hass.callService;
    demo.hass.callService = (...args) => args[1] === "heat_on"
      ? new Promise((_, reject) => { demo.failHeat = () => reject(new Error("Heat cancelled")); })
      : service(...args);
  });
  await button("heat").click();
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.equal(await button("heat").isEnabled(), true);
  await page.evaluate(() => demo.failHeat());
  assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
});

for (const failure of [false, true]) {
  test(`Bluetooth loss preserves a ${failure ? "failed" : "successful"} Stop all response`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(failure => {
      demo.update("heat", "ON"); demo.update("air", "ON");
      demo.hass.callService = () => new Promise((resolve, reject) => {
        demo.finishStop = () => failure ? reject(new Error("Could not stop heat")) : resolve();
      });
    }, failure);
    await button("stop-all").click();
    await page.evaluate(() => {
      demo.update("connection", "DISCONNECTED");
      demo.update("heat", "unavailable"); demo.update("air", "unavailable");
      demo.finishStop();
    });
    const status = page.locator("volcano-hybrid-card .status");
    const expected = failure ? /Could not stop heat/ : /Bluetooth disconnected/;
    assert.match(await status.textContent(), expected);
    await page.clock.runFor(5100);
    assert.match(await status.textContent(), expected);
  });
}

test("a missing heat OFF report still times out on the same connection", async ({ page, button }) => {
  await page.clock.install();
  await page.evaluate(() => { demo.update("heat", "ON"); demo.confirm = false; });
  await button("heat").click();
  await page.evaluate(() => { demo.update("heat", "unknown"); demo.update("heat", "ON"); });
  assert.equal(await button("heat").isDisabled(), true);
  await page.clock.runFor(5100);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation for heat/);
  assert.equal(await button("heat").isEnabled(), true);
});

for (const [role, command] of [["heat", "heat_off"], ["air", "pump_off"]]) {
  test(`a new Bluetooth session can stop ${role} while the previous OFF is pending`, async ({ page, button }) => {
    await page.clock.install();
    await page.evaluate(([role, command]) => {
      demo.update(role, "ON");
      demo.pauseServices = [command];
      demo.confirm = false;
    }, [role, command]);
    await button(role).click();
    await page.evaluate(([role, command]) => {
      demo.oldReply = demo.resumeServices[command];
      demo.update("connection", "DISCONNECTED");
      demo.update(role, "unavailable");
      demo.update("connection", "CONNECTED");
      demo.update(role, "ON");
    }, [role, command]);
    assert.equal(await button(role).isEnabled(), true);
    await button(role).click();
    await page.evaluate(() => demo.oldReply());
    // A timer from the first request must not release the second request.
    await page.clock.runFor(5100);
    assert.equal(await button(role).isDisabled(), true);
    await page.evaluate(command => { demo.confirm = true; demo.resumeServices[command](); }, command);
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), [command, command]);
    assert.equal(await button(role).getAttribute("aria-pressed"), "false");
    assert.equal(await button(role).isEnabled(), true);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  });

  test(`a late Stop all reply cannot block a reconnected output: ${role}`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras({ stop_all_entities: ["script.bag"] });
    await page.clock.install();
    await page.evaluate(() => {
      demo.update("heat", "ON");
      demo.pauseServices = ["stop_all"];
      demo.confirm = false;
    });
    await button("stop-all").click();
    // Another controller disconnects and starts a new session during script cleanup.
    await page.evaluate(role => {
      demo.update("heat", "OFF");
      demo.update("connection", "DISCONNECTED");
      demo.update("connection", "CONNECTED");
      demo.update(role, "ON");
    }, role);
    for (const key of [role, "power", "stop-all"]) assert.equal(await button(key).isEnabled(), true);
    await page.evaluate(() => { demo.resumeServices.stop_all(); });
    await button(role).click({ timeout: 1500 });
    await page.evaluate(role => demo.update(role, "OFF"), role);
    await page.clock.runFor(5100);
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["stop_all", command]);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
  });
}

test("a stop during connection still blocks its first session, but not a reconnected Volcano", async ({
  page, button, enableExtras,
}) => {
  await enableExtras({ stop_all_entities: ["script.bag"] });
  await page.evaluate(() => {
    demo.update("connection", "CONNECTING");
    demo.pauseServices = ["stop_all"];
    demo.confirm = false;
  });
  await button("stop-all").click();
  await page.evaluate(() => {
    demo.update("connection", "CONNECTED");
    demo.update("heat", "ON");
  });
  assert.equal(await button("heat").isDisabled(), true);
  await page.evaluate(() => {
    demo.update("connection", "DISCONNECTED");
    demo.update("connection", "CONNECTED");
    demo.resumeServices.stop_all();
  });
  assert.equal(await button("heat").isEnabled(), true);
});

for (const stage of ["reply", "confirmation"]) {
  test(`old Stop all ${stage} cannot clear a newer stop on the reconnected Volcano`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(stage => {
      demo.update("heat", "ON");
      demo.confirm = false;
      if (stage === "reply") demo.pauseServices = ["stop_all"];
    }, stage);
    await button("stop-all").click();
    await page.evaluate(() => {
      demo.finishOldStop = demo.resumeServices.stop_all;
      demo.update("connection", "CONNECTING");
      demo.update("connection", "CONNECTED");
      demo.pauseServices = ["stop_all"];
    });
    assert.equal(await button("stop-all").isEnabled(), true);
    await button("stop-all").click();
    await page.evaluate(() => demo.finishOldStop?.());
    await page.clock.runFor(5100);
    const status = page.locator("volcano-hybrid-card .status");
    assert.equal(await status.textContent(), "Stopping…");
    assert.equal(await button("stop-all").isDisabled(), true);
    await page.evaluate(() => { demo.confirm = true; demo.resumeServices.stop_all(); });
    assert.equal(await status.textContent(), "");
    assert.equal(await button("stop-all").isEnabled(), true);
  });
}

for (const status of ["disabled", "unknown", "unavailable"]) {
  test(`Stop all can turn off an active output with Bluetooth Status ${status}`, async ({
    page, button, enableExtras,
  }) => {
    await enableExtras();
    await page.evaluate(status => {
      demo.update(status === "disabled" ? "heat" : "air", "ON");
      if (status === "disabled") {
        demo.registry.find(entry => entry.entity_id === demo.ids.connection).disabled_by = "user";
        demo.registryChanged();
      } else demo.update("connection", status);
    }, status);
    await page.waitForFunction(() => !demo.card._loading);
    assert.equal(await button("heat").isDisabled(), true);
    assert.equal(await button("air").isDisabled(), true);
    assert.equal(await button("stop-all").isEnabled(), true);
    await button("stop-all").click();
    assert.deepEqual(await page.evaluate(() => demo.calls), [
      { domain: "volcano_integration", service: "stop_all", data: { device_id: "volcano-one" } },
    ]);
    assert.equal(await button("stop-all").isDisabled(), true);
  });
}

test("stale ON values do not enable device-only Stop all after a disconnect", async ({
  page, button, enableExtras,
}) => {
  await enableExtras();
  await page.evaluate(async () => {
    demo.update("heat", "ON");
    demo.update("connection", "DISCONNECTED");
    await demo.card._stopAll();
  });
  assert.equal(await button("stop-all").isDisabled(), true);
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
});

test("Stop all can dispatch selected workflows while Bluetooth is offline", async ({
  page, button, enableExtras,
}) => {
  await enableExtras({ stop_all_entities: ["script.bag"] });
  await page.evaluate(() => {
    demo.hass.states["script.bag"] = { state: "on", attributes: {} };
    demo.update("connection", "DISCONNECTED");
    demo.failures = { stop_all: "Not connected" };
  });
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Not connected/);
  assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "volcano_integration", service: "stop_all",
    data: { device_id: "volcano-one", entity_id: ["script.bag"] } }]);
});

test("a pending stop belongs only to its own Volcano", async ({ page, button, enableExtras, switchToSecondDevice }) => {
  await enableExtras();
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.update("air", "ON");
    demo.hass.callService = async (domain, service, data) => {
      demo.calls.push({ domain, service, data });
      await new Promise((resolve, reject) => {
        demo.resumeServices[data.device_id] = () => reject(new Error(data.device_id));
      });
    };
  });
  await button("stop-all").click();
  await switchToSecondDevice();
  const status = page.locator("volcano-hybrid-card .status");
  assert.doesNotMatch(await status.textContent(), /Stopping/);
  for (const role of ["heat", "air", "power", "stop-all"]) assert.equal(await button(role).isEnabled(), true);
  await button("stop-all").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.device_id)), ["volcano-one", "volcano-two"]);
  await enableExtras();
  assert.equal(await button("stop-all").isDisabled(), true);
  await switchToSecondDevice();
  await page.evaluate(() => demo.resumeServices["volcano-one"]());
  assert.match(await status.textContent(), /Stopping/);
  assert.equal(await button("stop-all").isDisabled(), true);
  await page.evaluate(() => demo.resumeServices["volcano-two"]());
  assert.match(await status.textContent(), /volcano-two/);
});

test("Stop all finishes on the original device after a card change", async ({ page, button, enableExtras }) => {
  await enableExtras({ stop_all_entities: ["script.bag"] });
  await page.evaluate(() => { demo.hass.states["script.bag"] = { state: "on", attributes: {} }; demo.pause = true; });
  await button("stop-all").click();
  await page.waitForFunction(() => Boolean(demo.resume));
  await page.evaluate(() => {
    demo.card.setConfig({ device: "volcano-two", show_stop_all: true }); demo.card.remove();
    demo.pause = false; demo.resume();
  });
  await page.waitForFunction(() => !demo.card._stopping);
  assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "volcano_integration", service: "stop_all",
    data: { device_id: "volcano-one", entity_id: ["script.bag"] } }]);
  assert.equal(await page.evaluate(() => Boolean(demo.card._pending)), false);
});

test("closing the page during a script start still sends Stop all", async ({
  page, button, enableScriptButtons, scriptButton,
}) => {
  const received = [];
  let receivedRequest, finishBackend, backendFinished;
  const accepted = new Promise(resolve => { receivedRequest = resolve; });
  const release = new Promise(resolve => { finishBackend = resolve; });
  const finished = new Promise(resolve => { backendFinished = resolve; });
  const backend = createServer(async (request, response) => {
    let body = "";
    for await (const chunk of request) body += chunk;
    received.push(JSON.parse(body));
    receivedRequest();
    await release;
    response.writeHead(200, { "Access-Control-Allow-Origin": "*", "Content-Type": "application/json" }).end("{}");
    backendFinished();
  });
  await new Promise(resolve => backend.listen(0, "127.0.0.1", resolve));
  try {
    await enableScriptButtons({ show_stop_all: true });
    const endpoint = `http://127.0.0.1:${backend.address().port}/stop`;
    await page.evaluate(endpoint => {
      demo.hass.callService = (domain, service, data) => {
        demo.calls.push({ domain, service, data });
        if (service === "turn_on") return new Promise(() => {});
        return fetch(endpoint, { method: "POST", body: JSON.stringify({ domain, service, data }) });
      };
    }, endpoint);
    await scriptButton("script.session").click();
    const dispatched = page.waitForRequest(endpoint, { timeout: 3000 });
    await button("stop-all").click();
    await dispatched;
    await accepted;
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_on", "stop_all"]);
    assert.equal(await scriptButton("script.session").isDisabled(), true);
    await page.close();
    finishBackend();
    await finished;
    assert.deepEqual(received, [{ domain: "volcano_integration", service: "stop_all", data: {
      device_id: "volcano-one", entity_id: ["script.session", "automation.timer", "script.cool", "script.cleanup"],
    } }]);
  } finally {
    finishBackend();
    await new Promise(resolve => backend.close(resolve));
  }
});

test("Stop all delegates workflows together and waits for the backend response", async ({
  page, button, enableExtras,
}) => {
  await enableExtras({ stop_all_entities: ["script.bag", "automation.timer"] });
  await page.evaluate(() => {
    for (const id of ["script.bag", "automation.timer"]) demo.hass.states[id] = { state: "on", attributes: { current: 2 } };
    demo.pause = true;
  });
  await button("stop-all").click();
  await page.waitForFunction(() => Boolean(demo.resume));
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.data.entity_id)), [["script.bag", "automation.timer"]]);
  assert.equal(await button("stop-all").isDisabled(), true);
  await page.evaluate(() => { demo.pause = false; demo.resume(); });
  await page.waitForFunction(() => !demo.card._stopping);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["stop_all"]);
});

for (const state of ["on", "off"]) {
  test(`Stop all leaves a stopped automation ${state}`, async ({ page, button, enableExtras }) => {
    await enableExtras({ stop_all_entities: ["automation.timer", "script.bag"] });
    await page.evaluate(state => {
      demo.hass.states["automation.timer"] = { state, attributes: { current: 2 } };
      demo.hass.states["script.bag"] = { state: "on", attributes: {} };
    }, state);
    await button("stop-all").click();
    await page.waitForFunction(() => !demo.card._stopping);
    assert.equal(await page.evaluate(() => demo.hass.states["automation.timer"].state), state);
    assert.equal(await page.evaluate(() => demo.hass.states["automation.timer"].attributes.current), 0);
    assert.equal(await page.evaluate(() => demo.hass.states["script.bag"].state), "off");
    assert.equal(await page.evaluate(() => demo.calls.some(call => call.domain === "automation")), false);
    assert.match(await page.locator("volcano-hybrid-card .stop-note").textContent(), /stops 1 automation/);
  });
}

for (const reset of cardResets) {
  test(`Stop all keeps every control blocked after a ${reset}`, async ({
    page, button, resetCard, enableScriptButtons, scriptButton,
  }) => {
    await enableScriptButtons({ show_stop_all: true, show_brightness: true, show_auto_shutoff: true, show_vibration: true, show_temperature_presets: true });
    await page.evaluate(() => {
      demo.update("heat", "ON"); demo.update("air", "ON");
      const original = demo.hass.callService;
      demo.hass.callService = async (...args) => {
        if (args[1] === "stop_all") await new Promise(resolve => { demo.finishStop = resolve; });
        return original(...args);
      };
    });
    await button("stop-all").click();
    await page.waitForFunction(() => Boolean(demo.finishStop));
    await resetCard(reset);
    for (const name of ["heat", "air", "power", "increase", "decrease", "target-edit", "vibration-toggle", "brightness-increase", "stop-all"]) {
      assert.equal(await button(name).isDisabled(), true, name);
    }
    assert.equal(await page.locator("volcano-hybrid-card #brightness").isDisabled(), true);
    assert.equal(await page.locator("volcano-hybrid-card #shutoff").isDisabled(), true);
    assert.equal(await scriptButton("script.session").isDisabled(), true);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "Stopping…");
    const callsBefore = await page.evaluate(() => demo.calls.length);
    await page.evaluate(async () => {
      await demo.card._action("heat"); await demo.card._action("air"); await demo.card._action("power");
      await demo.card._setSetting("brightness", 42); await demo.card._setSetting("shutoff", 123);
      await demo.card._setSetting("vibration", true); await demo.card._runScript("script.session");
      demo.card._adjustTemperature("increase");
    });
    assert.equal(await page.evaluate(() => demo.calls.length), callsBefore);
    await page.evaluate(() => demo.finishStop());
    await page.waitForFunction(() => !demo.card._stopping);
    assert.deepEqual(await page.evaluate(() => [demo.hass.states[demo.ids.heat].state, demo.hass.states[demo.ids.air].state]), ["OFF", "OFF"]);
    assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    assert.equal(await button("heat").isEnabled(), true);
  });
}

for (const failure of ["write", "confirmation"]) {
  test(`Stop all retains its ${failure} failure after editing the card`, async ({ page, button, enableExtras }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(failure => {
      demo.update("heat", "ON"); demo.update("air", "ON");
      if (failure === "write") demo.failures = { stop_all: "Air command failed" };
      else demo.confirm = false;
      const original = demo.hass.callService;
      demo.hass.callService = async (...args) => {
        if (args[1] === "stop_all") await new Promise(resolve => { demo.finishStop = resolve; });
        return original(...args);
      };
    }, failure);
    await button("stop-all").click();
    await page.waitForFunction(() => Boolean(demo.finishStop));
    await page.evaluate(() => demo.card.setConfig({ ...demo.card._config, colors: { icons: "#aabbcc" } }));
    await page.waitForFunction(() => !demo.card._loading);
    await page.evaluate(() => demo.finishStop());
    await page.waitForFunction(() => !demo.card._stopping || demo.card._stopping.confirming);
    if (failure === "confirmation") {
      assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for heat and air status/);
      await page.clock.runFor(5100);
    }
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), failure === "write" ? /Air command failed/ : /No status confirmation/);
  });
}

for (const outcome of ["confirmed", "timeout"]) {
  test(`Stop all confirmation survives a card reset until ${outcome}`, async ({ page, button, enableExtras }) => {
    await enableExtras();
    await page.clock.install();
    await page.evaluate(() => { demo.confirm = false; demo.update("heat", "ON"); demo.update("air", "ON"); });
    await button("stop-all").click();
    assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /Waiting for heat and air status/);
    await page.evaluate(() => demo.card.setConfig({ ...demo.card._config, colors: { icons: "#aabbcc" } }));
    await page.waitForFunction(() => !demo.card._loading);
    assert.equal(await button("heat").isDisabled(), true);
    assert.equal(await button("power").isDisabled(), true);
    assert.equal(await button("stop-all").isDisabled(), true);
    await page.evaluate(() => demo.card._action("heat"));
    assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["stop_all"]);
    if (outcome === "confirmed") {
      await page.evaluate(() => { demo.update("heat", "OFF"); demo.update("air", "OFF"); });
      assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
      await page.clock.runFor(5100);
      assert.equal(await page.locator("volcano-hybrid-card .status").textContent(), "");
    } else {
      await page.clock.runFor(5100);
      assert.match(await page.locator("volcano-hybrid-card .status").textContent(), /No status confirmation/);
    }
    assert.equal(await button("stop-all").isEnabled(), true);
  });
}
