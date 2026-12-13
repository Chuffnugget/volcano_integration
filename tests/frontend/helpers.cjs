const { test, before, after } = require("node:test");
const { startPreview } = require("./browser.cjs");

let preview;
before(async () => { preview = await startPreview(); });
after(async () => { await preview?.close(); });

// Each test gets its own browser context and a fresh simulated Home Assistant.
function cardTest(name, run) {
  test(name, async t => {
    const card = await preview.newCard();
    t.after(() => card.page.close());
    await run(card);
  });
}

module.exports = {
  test: cardTest,
  cardResets: ["colour change", "remount", "HA reconnect"],
};
