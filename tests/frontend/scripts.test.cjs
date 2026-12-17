const assert = require("node:assert/strict");
const { test, cardResets } = require("./helpers.cjs");

test("a mouse release cannot restart a script stopped with the keyboard", async ({
  page, holdButton, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  const session = scriptButton("script.session");
  await session.click();
  await holdButton('script-run[data-entity="script.session"]');
  await page.keyboard.press("Enter");
  assert.equal(await session.locator(".script-state").textContent(), "Run script");
  await page.mouse.up();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_on", "turn_off"]);
});

test("releasing a finished script button cannot restart it", async ({
  page, holdButton, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  const session = scriptButton("script.session");
  for (const input of ["mouse", "keyboard"]) {
    await page.evaluate(() => {
      demo.hass.states["script.session"].state = "on";
      demo.card.hass = demo.hass;
    });
    if (input === "mouse") await holdButton('script-run[data-entity="script.session"]');
    else { await session.focus(); await page.keyboard.down("Space"); }
    await page.evaluate(() => {
      demo.hass.states["script.session"].state = "off";
      demo.card.hass = demo.hass;
    });
    if (input === "mouse") await page.mouse.up();
    else await page.keyboard.up("Space");
    assert.deepEqual(await page.evaluate(() => demo.calls), []);
  }
  await session.press("Space");
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_on"]);
});

test("an external run invalidates a held Run press even if the script is idle again", async ({
  page, holdButton, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  await holdButton('script-run[data-entity="script.session"]');
  await page.evaluate(() => {
    const script = demo.hass.states["script.session"];
    script.state = "on"; demo.card.hass = demo.hass;
    script.state = "off"; demo.card.hass = demo.hass;
  });
  await page.mouse.up();
  const session = scriptButton("script.session");
  await session.focus();
  await page.keyboard.down("Space");
  await page.evaluate(() => {
    // A short run can finish before Home Assistant publishes the next update.
    demo.hass.states["script.session"].attributes.last_triggered = new Date().toISOString();
    demo.card.hass = demo.hass;
  });
  await page.keyboard.up("Space");
  assert.deepEqual(await page.evaluate(() => demo.calls), []);
  await session.click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["turn_on"]);
});

test("button order and visibility leave Stop all targets unchanged", async ({ page, enableScriptButtons }) => {
  await enableScriptButtons({ show_script_buttons: false });
  assert.equal(await page.locator("volcano-hybrid-card .scripts-row").isVisible(), false);
  await enableScriptButtons();
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Fill balloon", "Cool down", "Clean up"]);
  await enableScriptButtons({ script_buttons: [{ entity: "script.cool" }, { entity: "script.session", show: false }] });
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Cool down", "Clean up"]);
  assert.deepEqual(await page.evaluate(() => demo.card._config.stop_all_entities), ["script.session", "automation.timer", "script.cool", "script.cleanup"]);
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("script button YAML is validated without mutating the input", async ({ page }) => {
  const result = await page.evaluate(() => {
    const invalid = [null, "script.foo", ["script.foo"], [null], [{ entity: "all" }], [{ entity: "automation.foo" }],
      [{ entity: "script.foo", show: "false" }], [{ entity: "script.foo", other: true }], [{ entity: "script.foo" }, { entity: "script.foo" }]];
    const rejected = invalid.filter(script_buttons => {
      try { demo.card.setConfig({ device: "volcano-one", script_buttons }); return false; } catch { return true; }
    }).length;
    const original = { device: "volcano-one", show_script_buttons: true, stop_all_entities: ["script.foo"],
      script_buttons: [{ entity: "script.foo", show: false }] };
    demo.card.setConfig(original);
    original.script_buttons[0].show = true;
    let booleanRejected = false;
    try { demo.card.setConfig({ device: "volcano-one", show_script_buttons: "true" }); } catch { booleanRejected = true; }
    return { rejected, booleanRejected, show: demo.card._config.script_buttons[0].show };
  });
  assert.deepEqual(result, { rejected: 9, booleanRejected: true, show: false });
});

test("scripts can start without Bluetooth", async ({ page, enableScriptButtons, scriptButton }) => {
  await enableScriptButtons();
  await page.evaluate(() => demo.update("connection", "DISCONNECTED"));
  await scriptButton("script.session").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "script", service: "turn_on", data: { entity_id: "script.session" } }]);
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Running · Stop");
  assert.equal(await scriptButton("script.session").isDisabled(), false);
  assert.equal(await scriptButton("script.cool").isDisabled(), false);
  await page.evaluate(() => { demo.hass.states["script.session"].state = "off"; demo.hass.states["script.session"].attributes.current = 0; demo.card.hass = demo.hass; });
  assert.equal(await scriptButton("script.session").isDisabled(), false);
  await scriptButton("script.session").focus();
  await page.keyboard.press("Enter");
  assert.equal(await page.evaluate(() => demo.calls.length), 2);
});

test("Stop all includes hidden scripts during a pending start", async ({
  page, button, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons({ show_stop_all: true, script_buttons: [{ entity: "script.cleanup", show: false }] });
  await page.evaluate(() => { demo.pauseServices = ["turn_on", "stop_all"]; });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Starting…");
  assert.equal(await scriptButton("script.session").isDisabled(), true);
  await page.evaluate(() => { demo.card._runScript("script.session"); demo.card._runScript("script.cleanup"); });
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await button("stop-all").click();
  assert.equal(await scriptButton("script.cool").isDisabled(), true);
  assert.equal(await page.evaluate(() => demo.calls.length), 2);
  assert.equal(await page.evaluate(() => demo.card._scriptRequests.has("script.session")), true);
  await page.evaluate(() => demo.resumeServices.turn_on());
  await page.waitForFunction(() => demo.hass.states["script.session"].state === "on");
  assert.equal(await scriptButton("script.session").isDisabled(), true);
  assert.equal(await page.evaluate(() => demo.card._scriptRequests.has("script.session")), false);
  await page.evaluate(() => demo.resumeServices.stop_all());
  await page.waitForFunction(() => !demo.card._stopping);
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => [call.service, call.data.entity_id || call.data.device_id])), [
    ["turn_on", "script.session"], ["stop_all", ["script.session", "automation.timer", "script.cool", "script.cleanup"]],
  ]);
  assert.equal(await page.evaluate(() => demo.hass.states["automation.timer"].state), "on");
  assert.equal(await scriptButton("script.session").isDisabled(), false);
});

test("late start replies cannot trigger a second start", async ({
  page, button, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons({ show_stop_all: true });
  await page.evaluate(() => { demo.pauseServices = ["turn_on"]; });
  const session = scriptButton("script.session");
  await session.click();
  await button("stop-all").click();
  await page.waitForFunction(() => !demo.card._stopping);
  assert.equal(await session.isDisabled(), true);
  await session.evaluate(button => button.click());
  await page.evaluate(() => { demo.card._runScript("script.session"); });
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_on", "stop_all"]);
  await page.evaluate(() => demo.resumeServices.turn_on());
  assert.equal(await session.isEnabled(), true);
  assert.equal(await session.locator(".script-state").textContent(), "Running · Stop");
  await session.click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_on", "stop_all", "turn_off"]);
});

test("script permission errors allow retry once the script is available", async ({
  page, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  await page.evaluate(() => {
    demo.failures = { "script.session": "Permission denied" };
    demo.hass.states["script.cool"].state = "unavailable";
    demo.hass.states["script.cleanup"].attributes.current = 2;
    demo.card.hass = demo.hass;
  });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Permission denied");
  assert.equal(await scriptButton("script.session").isDisabled(), false);
  assert.equal(await scriptButton("script.cool").locator(".script-state").textContent(), "Unavailable");
  assert.equal(await scriptButton("script.cleanup").locator(".script-state").textContent(), "Running · Stop");
  assert.equal(await scriptButton("script.cool").isDisabled(), true);
  assert.equal(await scriptButton("script.cleanup").isDisabled(), false);
  await page.evaluate(() => { demo.failures = {}; });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Running · Stop");
});

test("last_triggered confirms a script that finished immediately", async ({
  page, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  await page.clock.install();
  await page.evaluate(() => { demo.confirm = false; });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").isDisabled(), true);
  await page.evaluate(() => {
    demo.hass.states["script.session"].attributes.last_triggered = "2026-10-25T12:00:00Z";
    demo.card.hass = demo.hass;
  });
  assert.equal(await scriptButton("script.session").isDisabled(), false);
  await scriptButton("script.cool").click();
  await page.clock.runFor(5100);
  assert.equal(await scriptButton("script.cool").locator(".script-state").textContent(), "Could not confirm the script started.");
  assert.equal(await scriptButton("script.cool").isDisabled(), false);
  assert.equal(await page.evaluate(() => demo.calls.length), 2);
});

for (const reset of cardResets) {
  test(`pending script starts survive a ${reset}`, async ({ page, resetCard, enableScriptButtons, scriptButton }) => {
    await enableScriptButtons();
    await page.evaluate(() => { demo.pause = true; demo.confirm = false; });
    const session = scriptButton("script.session");
    await session.click();
    for (const acknowledged of [false, true]) {
      if (acknowledged) {
        await page.evaluate(() => { demo.pause = false; demo.resume(); });
        await page.waitForFunction(() => demo.card._scriptRequests.get("script.session")?.acknowledged);
      }
      await resetCard(reset);
      assert.equal(await session.isDisabled(), true);
      assert.equal(await session.locator(".script-state").textContent(), "Starting…");
      await session.evaluate(button => button.click());
      assert.equal(await page.evaluate(() => demo.calls.length), 1);
    }
    await page.evaluate(() => {
      demo.hass.states["script.session"].state = "on";
      demo.card.hass = demo.hass;
    });
    assert.equal(await session.isDisabled(), false);
    assert.equal(await session.locator(".script-state").textContent(), "Running · Stop");
  });
}

test("a new card ignores the previous script’s error", async ({ page, enableScriptButtons, scriptButton }) => {
  await enableScriptButtons();
  await page.evaluate(() => {
    demo.hass.callService = async () => new Promise((resolve, reject) => { demo.rejectStart = reject; });
  });
  await scriptButton("script.session").click();
  await page.evaluate(() => {
    demo.card.setConfig({ device: "volcano-one", show_script_buttons: true, stop_all_entities: ["script.cool"],
      script_buttons: [{ entity: "script.session" }, { entity: "script.cool" }] });
    demo.rejectStart(new Error("Old request failed"));
  });
  await page.waitForFunction(() => !demo.card._loading);
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Cool down"]);
  assert.equal(await scriptButton("script.cool").locator(".script-state").textContent(), "Run script");
  assert.equal(await page.evaluate(() => demo.card._scriptErrors.size), 0);
});

test("reordering and hiding scripts preserves Stop all targets", async ({
  page, enableScriptButtons, openEditor, editorRow,
}) => {
  await enableScriptButtons();
  await openEditor();
  const all = page.locator("volcano-hybrid-card-editor .script-select-all input");
  assert.equal(await all.isChecked(), true);
  await editorRow("script.cool").locator("input").uncheck();
  assert.equal(await all.evaluate(el => el.indeterminate), true);
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Fill balloon", "Clean up"]);
  await editorRow("script.cleanup").locator(".move-up").click();
  await editorRow("script.cleanup").locator(".move-up").click();
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Clean up", "Fill balloon"]);
  assert.equal(await editorRow("script.cleanup").locator(".move-up").isDisabled(), true);
  assert.equal(await editorRow("script.cool").locator(".move-down").isDisabled(), true);
  await all.check();
  assert.deepEqual(await page.locator("volcano-hybrid-card .script-name").allTextContents(), ["Clean up", "Fill balloon", "Cool down"]);
  await all.uncheck();
  assert.equal(await page.locator("volcano-hybrid-card .script-run").count(), 0);
  assert.equal(await page.locator("volcano-hybrid-card .scripts-empty").isVisible(), true);
  assert.deepEqual(await page.evaluate(() => editedConfig), {
    device: "volcano-one", show_script_buttons: true,
    stop_all_entities: ["script.session", "automation.timer", "script.cool", "script.cleanup"],
    colors: { icons: "#aabbcc" }, grid_options: { columns: 6 },
    script_buttons: [{ entity: "script.cleanup", show: false }, { entity: "script.session", show: false }, { entity: "script.cool", show: false }],
  });
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("the editor appends new scripts after the existing buttons", async ({
  page, enableScriptButtons, openEditor, editorRow,
}) => {
  await enableScriptButtons({ script_buttons: [{ entity: "script.cool", show: false }, { entity: "script.session" }] });
  await openEditor();
  await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { ...form.data, stop_all_entities: ["script.session", "script.new", "script.cool"] } } }));
  });
  assert.deepEqual(await page.locator("volcano-hybrid-card-editor .script-editor-id").allTextContents(), ["script.cool", "script.session", "script.new"]);
  assert.equal(await editorRow("script.new").locator("input").isChecked(), true);
  assert.equal(await editorRow("script.cool").locator("input").isChecked(), false);
  await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { ...form.data, show_script_buttons: false } } }));
  });
  assert.equal(await page.locator("volcano-hybrid-card-editor .script-buttons-editor").isVisible(), false);
  assert.equal(await page.locator("volcano-hybrid-card .scripts-row").isVisible(), false);
  await page.evaluate(() => {
    const form = scriptEditor.shadowRoot.querySelector("ha-form");
    form.dispatchEvent(new CustomEvent("value-changed", { detail: { value: { ...form.data, show_script_buttons: true } } }));
  });
  assert.equal(await editorRow("script.cool").locator("input").isChecked(), false);
  assert.equal(await page.evaluate(() => demo.calls.length), 0);
});

test("script names render as text and updates preserve focus", async ({
  page, enableScriptButtons, scriptButton, openEditor,
}) => {
  await enableScriptButtons({ stop_all_entities: ["automation.timer"] });
  await openEditor();
  assert.equal(await page.locator("volcano-hybrid-card-editor .script-select-all input").isDisabled(), true);
  assert.equal(await page.locator("volcano-hybrid-card-editor .script-editor-empty").isVisible(), true);
  await enableScriptButtons({ stop_all_entities: ["script.session", "script.missing"] });
  await page.evaluate(() => {
    demo.hass.states["script.session"].attributes.friendly_name = '<img src=x onerror="window.badName=true">';
    demo.card.hass = demo.hass;
  });
  await scriptButton("script.session").focus();
  await page.evaluate(() => demo.update("current", "181"));
  assert.equal(await scriptButton("script.session").evaluate(el => el.getRootNode().activeElement === el), true);
  assert.equal(await scriptButton("script.session").locator("img").count(), 0);
  assert.equal(await page.evaluate(() => Boolean(window.badName)), false);
  assert.equal(await scriptButton("script.missing").isDisabled(), true);
});

test("script buttons and their editor fit narrow screens with long names", async ({
  page, enableScriptButtons, openEditor,
}) => {
  await enableScriptButtons({ show_stop_all: true, show_brightness: true, show_auto_shutoff: true, show_vibration: true });
  await page.evaluate(() => {
    demo.hass.states["script.session"].attributes.friendly_name = "A long Volcano session name that wraps over several lines";
    demo.hass.states["script.cool"].state = "on";
    demo.card.hass = demo.hass;
  });
  await page.setViewportSize({ width: 360, height: 1050 });
  await openEditor();
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  for (const host of ["volcano-hybrid-card", "volcano-hybrid-card-editor"]) {
    assert.equal(await page.locator(host).evaluate(el => {
      const bounds = el.getBoundingClientRect();
      return [...el.shadowRoot.querySelectorAll(".script-run, .script-editor-row, .script-editor-row button")].every(node => {
        const rect = node.getBoundingClientRect(); return rect.left >= bounds.left && rect.right <= bounds.right;
      });
    }), true);
  }
});

test("stopping one script leaves heat and air alone", async ({ page, enableScriptButtons, scriptButton }) => {
  await enableScriptButtons();
  await page.evaluate(() => {
    demo.hass.states["script.session"].state = "on"; demo.hass.states["script.session"].attributes.current = 3;
    demo.hass.states["script.cool"].state = "on";
    demo.update("heat", "ON"); demo.update("air", "ON");
  });
  assert.equal(await scriptButton("script.session").getAttribute("aria-label"), "Stop: Fill balloon");
  await scriptButton("script.session").click();
  assert.deepEqual(await page.evaluate(() => demo.calls), [{ domain: "script", service: "turn_off", data: { entity_id: "script.session" } }]);
  assert.equal(await page.evaluate(() => demo.hass.states["script.session"].attributes.current), 0);
  assert.equal(await page.evaluate(() => demo.hass.states["script.cool"].state), "on");
  assert.equal(await page.evaluate(() => demo.hass.states[demo.ids.heat].state), "ON");
  assert.equal(await page.evaluate(() => demo.hass.states[demo.ids.air].state), "ON");
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Run script");
  await scriptButton("script.session").click();
  assert.deepEqual(await page.evaluate(() => demo.calls.map(call => call.service)), ["turn_off", "turn_on"]);
});

test("a script can stop during a device command", async ({ page, button, enableScriptButtons, scriptButton }) => {
  await enableScriptButtons();
  await page.evaluate(() => {
    demo.hass.states["script.session"].state = "on"; demo.update("heat", "ON");
    demo.confirm = false; demo.failures = { "script.session": "Stop permission denied" };
  });
  await button("heat").click();
  assert.equal(await scriptButton("script.session").isDisabled(), false);
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Stop permission denied");
  assert.equal(await page.evaluate(() => demo.hass.states["script.session"].state), "on");
  assert.equal(await scriptButton("script.session").isDisabled(), false);
});

for (const stopped of [true, false]) {
  const name = stopped ? "a script restarts before its Stop reply" : "a new script start time alone cannot confirm Stop";
  test(name, async ({ page, enableScriptButtons, scriptButton }) => {
    await enableScriptButtons();
    await page.clock.install();
    const session = scriptButton("script.session");
    const label = session.locator(".script-state");
    await page.evaluate(() => {
      const state = demo.hass.states["script.session"];
      state.state = "on";
      state.attributes.current = 1;
      state.attributes.last_triggered = "2026-11-19T12:00:00Z";
      demo.card.hass = demo.hass;
      demo.pauseServices = ["turn_off"];
      demo.confirm = false;
    });
    await session.click();
    await page.evaluate(stopped => {
      const state = demo.hass.states["script.session"];
      if (stopped) {
        state.state = "off";
        state.attributes.current = 0;
        demo.card.hass = demo.hass;
      }
      state.state = "on";
      state.attributes.current = stopped ? 1 : 2;
      state.attributes.last_triggered = "2026-11-19T12:00:01Z";
      demo.card.hass = demo.hass;
      demo.resumeServices.turn_off();
    }, stopped);
    assert.equal(await session.isEnabled(), stopped);
    await page.clock.runFor(5100);
    assert.equal(await label.textContent(), stopped ? "Running · Stop" : "Could not confirm the script stopped.");
    await page.evaluate(() => { demo.confirm = true; demo.pauseServices = []; });
    await session.click();
    assert.deepEqual(await page.evaluate(() => demo.calls.map(c => c.service)), ["turn_off", "turn_off"]);
    assert.equal(await label.textContent(), "Run script");
  });
}

test("duplicate stops are ignored until confirmation or timeout", async ({ page, enableScriptButtons, scriptButton }) => {
  await enableScriptButtons();
  await page.clock.install();
  await page.evaluate(() => { demo.hass.states["script.session"].state = "on"; demo.card.hass = demo.hass; demo.confirm = false; });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Stopping…");
  await page.evaluate(() => demo.card._stopScript("script.session"));
  assert.equal(await page.evaluate(() => demo.calls.length), 1);
  await page.clock.runFor(5100);
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Could not confirm the script stopped.");
  await page.evaluate(() => { demo.confirm = true; });
  await scriptButton("script.session").click();
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Run script");
});

for (const outcome of ["running", "finished"]) {
  test(`a later external ${outcome} script clears a failed start message`, async ({
    page, enableScriptButtons, scriptButton,
  }) => {
    await enableScriptButtons();
    await page.evaluate(() => { demo.failure = "Permission denied"; });
    await scriptButton("script.session").click();
    assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Permission denied");
    await page.evaluate(() => demo.update("current", "181"));
    assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Permission denied");
    await page.evaluate(outcome => {
      const state = demo.hass.states["script.session"];
      state.state = outcome === "running" ? "on" : "off";
      state.attributes.current = outcome === "running" ? 1 : 0;
      state.attributes.last_triggered = "2026-11-19T12:00:00Z";
      demo.card.hass = demo.hass;
    }, outcome);
    assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), outcome === "running" ? "Running · Stop" : "Run script");
    assert.equal(await scriptButton("script.session").evaluate(el => el.classList.contains("failed")), false);
  });
}

test("a failed script stop stays visible until a later state confirms it stopped", async ({
  page, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  await page.evaluate(() => {
    demo.hass.states["script.session"].state = "on";
    demo.hass.states["script.session"].attributes.current = 1;
    demo.card.hass = demo.hass; demo.failure = "Stop permission denied";
  });
  await scriptButton("script.session").click();
  await page.evaluate(() => demo.update("current", "181"));
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Stop permission denied");
  await page.evaluate(() => {
    demo.hass.states["script.session"].state = "off";
    demo.hass.states["script.session"].attributes.current = 0;
    demo.card.hass = demo.hass;
  });
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Run script");
});

test("a late start confirmation clears a script timeout message", async ({
  page, enableScriptButtons, scriptButton,
}) => {
  await enableScriptButtons();
  await page.clock.install();
  await page.evaluate(() => { demo.confirm = false; });
  await scriptButton("script.session").click();
  await page.clock.runFor(5100);
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Could not confirm the script started.");
  await page.evaluate(() => { demo.hass.states["script.session"].state = "on"; demo.card.hass = demo.hass; });
  assert.equal(await scriptButton("script.session").locator(".script-state").textContent(), "Running · Stop");
});
