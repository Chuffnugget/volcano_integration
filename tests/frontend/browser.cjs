const { chromium } = require("playwright");
const { createPreviewServer } = require("../../scripts/card_preview.cjs");

async function startPreview() {
  const server = createPreviewServer();
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const url = `http://127.0.0.1:${server.address().port}`;
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  } catch (error) {
    server.close();
    throw error;
  }

  return {
    async newCard({ deviceScaleFactor = 1 } = {}) {
      const page = await browser.newPage({ viewport: { width: 820, height: 850 }, deviceScaleFactor });
      try {
        await page.goto(url);
        await page.waitForFunction(() => window.demo && !demo.card.shadowRoot.querySelector("button.heat").disabled);
        return controls(page);
      } catch (error) {
        await page.close();
        throw error;
      }
    },
    async close() {
      try {
        await browser.close();
      } finally {
        await new Promise(resolve => server.close(resolve));
      }
    },
  };
}

function controls(page) {
  const card = page.locator("volcano-hybrid-card");
  const editor = page.locator("volcano-hybrid-card-editor");
  const button = name => card.locator(`button.${name}`);

  async function configure(options) {
    await page.evaluate(options => demo.card.setConfig({ device: "volcano-one", ...options }), options);
    await page.waitForFunction(() => !demo.card._loading);
  }

  async function switchToSecondDevice() {
    await page.evaluate(() => {
      for (const [id, state] of Object.entries(demo.hass.states)) {
        demo.hass.states[`${id}_2`] = structuredClone(state);
      }
      demo.card.setConfig({ ...demo.card._config, device: "volcano-two" });
    });
    await page.waitForFunction(() => !demo.card._loading);
  }

  async function resetCard(kind) {
    await page.evaluate(reset => {
      const card = demo.card;
      if (reset === "colour change") {
        card.setConfig({ ...card._config, colors: { icons: "#ffeeee" } });
      } else if (reset === "remount") {
        const parent = card.parentNode;
        card.remove();
        parent.append(card);
      } else if (reset === "HA reconnect") {
        demo.hass.connection = { ...demo.hass.connection };
        card.hass = demo.hass;
      } else {
        throw new Error(`Unknown reset: ${reset}`);
      }
    }, kind);
    await page.waitForFunction(() => !demo.card._loading);
  }

  async function enableScriptButtons(options = {}) {
    await page.evaluate(() => {
      const scripts = [
        ["script.session", "Fill balloon"],
        ["script.cool", "Cool down"],
        ["script.cleanup", "Clean up"],
      ];
      for (const [id, name] of scripts) {
        demo.hass.states[id] = { state: "off", attributes: { friendly_name: name, current: 0 } };
      }
      demo.hass.states["automation.timer"] = { state: "on", attributes: { friendly_name: "Timer" } };
    });
    await configure({
      show_script_buttons: true,
      stop_all_entities: ["script.session", "automation.timer", "script.cool", "script.cleanup"],
      ...options,
    });
  }

  async function openEditor() {
    await page.evaluate(() => {
      const editor = window.scriptEditor = document.createElement("volcano-hybrid-card-editor");
      editor.setConfig({ ...demo.card._config, colors: { icons: "#aabbcc" }, grid_options: { columns: 6 } });
      editor.hass = demo.hass;
      editor.addEventListener("config-changed", event => {
        window.editedConfig = structuredClone(event.detail.config);
        demo.card.setConfig(event.detail.config);
        editor.setConfig(event.detail.config);
      });
      document.querySelector("main").append(editor);
    });
  }

  return {
    page, button, switchToSecondDevice, resetCard, enableScriptButtons, openEditor,
    stateText: () => card.locator(".temperatures").textContent(),
    iconLit: role => card.locator(`.${role}-icon`).evaluate(el => getComputedStyle(el).opacity === "1"),
    scriptButton: entity => card.locator(`.script-run[data-entity="${entity}"]`),
    editorRow: entity => editor.locator(`.script-editor-row[data-entity="${entity}"]`),
    presetButton: temperature => card.locator(`.temperature-preset[data-celsius="${temperature}"]`),
    temperatureDialog: () => card.locator(".temperature-dialog"),
    temperatureInput: () => card.locator("#temperature-entry"),
    enablePresets: options => configure({ show_temperature_presets: true, ...options }),
    enableExtras: options => configure({
      show_brightness: true, show_auto_shutoff: true, show_vibration: true, show_stop_all: true,
      ...options,
    }),
    async holdButton(name) {
      const box = await button(name).boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
    },
  };
}

async function mountMini(page, options = {}) {
  await page.evaluate(async config => {
    const { setup } = await import("/fixture.js");
    const card = document.createElement("volcano-mini-card");
    demo.card.replaceWith(card);
    window.demo = setup(card, { type: "custom:volcano-mini-card", ...config });
  }, options);
  await page.waitForFunction(() => !demo.card._loading);
  return page.locator("volcano-mini-card");
}

module.exports = { startPreview, mountMini };
