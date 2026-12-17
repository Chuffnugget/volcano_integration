const { mkdir } = require("node:fs/promises");
const { join } = require("node:path");
const { startPreview, mountMini } = require("../tests/frontend/browser.cjs");

const output = process.argv[2] || process.env.SCREENSHOT_DIR || "dist/screenshots";
const phone = { width: 360, height: 1050 };
const settings = { show_brightness: true, show_auto_shutoff: true, show_vibration: true, show_stop_all: true };

function capture(page, name, selector = "volcano-hybrid-card") {
  return page.locator(selector).screenshot({ path: join(output, `volcano-${name}.png`) });
}

async function panel({ page, button }) {
  await page.screenshot({ path: join(output, "volcano-panel-preview.png"), fullPage: true });
  await capture(page, "hybrid-panel");
  await page.setViewportSize(phone);
  await button("heat").click();
  await capture(page, "panel-phone");
}

async function mini({ page }) {
  await mountMini(page);
  await page.evaluate(() => {
    demo.update("heat", "ON");
    demo.update("current", "182");
    demo.update("target", "190");
  });
  await page.addStyleTag({ content: "body { background: transparent }" });
  await page.locator("volcano-mini-card").screenshot({
    path: join(output, "volcano-mini-card.png"), omitBackground: true,
  });
  await page.setViewportSize(phone);
  await page.evaluate(() => demo.setDeviceUnit("F"));
  await capture(page, "mini-phone", "volcano-mini-card");
}

async function pending({ page, holdButton }) {
  await page.clock.install();
  await page.evaluate(() => { demo.pause = true; });
  await holdButton("increase");
  await page.clock.runFor(1000);
  await page.mouse.up();
  await capture(page, "hold-pending");
}

async function extras({ page, enableExtras }) {
  await enableExtras();
  await capture(page, "extras-desktop");
  await page.setViewportSize(phone);
  await capture(page, "extras-phone");
}

async function scripts({ page, enableScriptButtons, openEditor, scriptButton }) {
  await enableScriptButtons(settings);
  await scriptButton("script.cool").click();
  await capture(page, "scripts-desktop");
  await page.setViewportSize(phone);
  await capture(page, "scripts-phone");
  await openEditor();
  await capture(page, "scripts-editor", "volcano-hybrid-card-editor .script-buttons-editor");
}

async function presets({ page, button, enableScriptButtons, openEditor, scriptButton }) {
  await enableScriptButtons({
    ...settings,
    show_temperature_presets: true,
    collapse_extras: true,
    temperature_presets: [
      { temperature: 170, name: "Warm up" },
      { temperature: 185, name: "Session" },
      { temperature: 200 }, { temperature: 215 }, { temperature: 230 },
    ],
  });
  await button("extras-toggle").click();
  await scriptButton("script.session").click();
  await button("extras-toggle").click();
  await capture(page, "controls-collapsed");
  await button("extras-toggle").click();
  await capture(page, "controls-desktop");
  await page.setViewportSize(phone);
  await page.evaluate(() => demo.setDeviceUnit("F"));
  await capture(page, "controls-fahrenheit-phone");
  await openEditor();
  await capture(page, "preset-editor", "volcano-hybrid-card-editor .preset-editor");
  await button("target-edit").click();
  await capture(page, "temperature-entry", "volcano-hybrid-card .temperature-dialog");
}

async function main() {
  await mkdir(output, { recursive: true });
  const preview = await startPreview();
  try {
    for (const scene of [panel, mini, pending, extras, scripts, presets]) {
      const card = await preview.newCard({ deviceScaleFactor: scene === mini ? 2 : 1 });
      try {
        await scene(card);
      } finally {
        await card.page.close();
      }
    }
  } finally {
    await preview.close();
  }
  console.log(`Screenshots saved to ${output}`);
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
