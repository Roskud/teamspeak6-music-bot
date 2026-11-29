#!/usr/bin/env node
// Renders the README images (assets/*.png) from the HTML mockups in docs/mockup/.
// Needs Node.js, Playwright with Chromium and the fonts Inter, JetBrains Mono and Noto Color Emoji.
//
//   node scripts/render_assets.js            all images
//   node scripts/render_assets.js chat       only assets/chat.png
const path = require('path');
const { chromium } = require('playwright');

const ROOT = path.resolve(__dirname, '..');
const PAGES = ['banner', 'chat', 'architecture', 'install-linux', 'install-windows'];

(async () => {
  const wanted = process.argv.slice(2);
  const pages = wanted.length ? PAGES.filter((name) => wanted.includes(name)) : PAGES;
  const browser = await chromium.launch();
  try {
    const context = await browser.newContext({ viewport: { width: 960, height: 900 }, deviceScaleFactor: 2 });
    const page = await context.newPage();
    for (const name of pages) {
      await page.goto('file://' + path.join(ROOT, 'docs', 'mockup', `${name}.html`));
      await page.evaluate(() => document.fonts.ready);
      const file = path.join(ROOT, 'assets', `${name}.png`);
      await page.locator('.frame').screenshot({ path: file, omitBackground: true });
      console.log(`assets/${name}.png`);
    }
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
