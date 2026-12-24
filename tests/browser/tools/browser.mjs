// A headless browser with a new, temporary context for each test. It never opens a window and never uses
// anybody's own browser profile. CHROME=/path uses that Chrome or Chromium instead of playwright's.
import assert from 'node:assert/strict';
import * as playwright from 'playwright-core';

export const ENGINES = (process.env.ENGINES || 'chromium').split(',');
export const WIDTHS = [320, 360, 375, 390, 426, 440, 768, 900, 1280, 1440];
/** The longest wait for something that has to come, in milliseconds. A busy computer may be ten times slower, so
 * this is a net for what never comes, not a measure: wait for the state itself, and give no shorter limit. */
export const WAIT = 300000;
/** No test is heard and none listens: Chromium and Firefox play without sound, and a page that asks for a microphone or
 * a camera is refused. WebKit has no such switch, so a test that plays a film gives it one without a sound track. */
const SILENT = { chromium: { args: ['--mute-audio'] }, firefox: { firefoxUserPrefs: { 'media.volume_scale': '0.0' } } };
const refuseToListen = () => {
  if (!navigator.mediaDevices) return;
  navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('refused', 'NotAllowedError'));
};
/** Every page of this browser waits up to WAIT. @param {string} [engine] @param {string[]} [args] */
export async function launch(engine = ENGINES[0], args = []) {
  const browser = await playwright[engine].launch({
    headless: true,
    ...SILENT[engine],
    args: [...(SILENT[engine]?.args || []), ...args],
    executablePath: (engine === 'chromium' && process.env.CHROME) || undefined,
    timeout: WAIT,
  });
  const newContext = browser.newContext.bind(browser);
  browser.newContext = async (options) => {
    const context = await newContext(options);
    context.setDefaultTimeout(WAIT);
    await context.addInitScript(refuseToListen);
    return context;
  };
  return browser;
}

/** A page that keeps every error it meets. `expected` are errors a test causes on purpose.
 * @param {playwright.Browser} browser @param {playwright.BrowserContextOptions} [options] */
export async function open(browser, options = {}) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...options });
  return { context, ...(await page(context)) };
}
/** @param {playwright.BrowserContext} context */
export async function page(context) {
  const tab = await context.newPage();
  const errors = [];
  tab.on('pageerror', (e) => errors.push(`script: ${e.message}`));
  tab.on('console', (m) => m.type() === 'error' && errors.push(`console: ${m.text()}`));
  return { page: tab, errors };
}
/** Waits until nothing on the page moves any more, apart from what never stops. @param {playwright.Page} tab */
export async function settled(tab) {
  await tab.evaluate(async () => {
    const frame = () => new Promise((done) => requestAnimationFrame(done));
    const moves = (/** @type {Animation} */ a) =>
      a.playState === 'running' && a.effect.getComputedTiming().iterations !== Infinity;
    await frame();
    do await frame();
    while (document.getAnimations().some(moves));
  });
}
/** Writes down each text an element shows from now on, inside the page: what is there for less than a second is
 * missed by a look from here. Read it as window.seen. @param {playwright.Page} tab @param {string} selector */
export const noteTexts = (tab, selector) =>
  tab.evaluate((css) => {
    const seen = [];
    Object.assign(window, { seen });
    new MutationObserver(() => {
      const e = document.querySelector(css);
      const now = e && `${e.textContent}${e.getAttribute('aria-busy') ? ' (busy)' : ''}`;
      if (now && seen.at(-1) !== now) seen.push(now);
    }).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
  }, selector);
/** Nothing on the page is wider than the window. @param {playwright.Page} tab @param {string} where */
export async function fits(tab, where) {
  const wide = await tab.evaluate(() => {
    if (document.documentElement.scrollWidth <= innerWidth) return [];
    const out = [...document.querySelectorAll('body *')].filter(
      (e) => e.getBoundingClientRect().right > innerWidth + 1,
    );
    return [
      `${document.documentElement.scrollWidth} > ${innerWidth}`,
      ...out.slice(0, 5).map((e) => `${e.tagName}#${e.id}.${e.className}`),
    ];
  });
  assert.deepEqual(wide, [], `${where}: wider than the window`);
}
/** Every button a finger can press is at least 44 px high. @param {playwright.Page} tab @param {string} [but] */
export async function tappable(tab, but = '.cell') {
  const small = await tab.evaluate((skip) => {
    const all = [...document.querySelectorAll('button, select, input:not([type=file])')];
    const seen = all.filter((e) => e.checkVisibility() && !e.matches(skip));
    return seen
      .filter((e) => e.getBoundingClientRect().height < 43.5)
      .map((e) => `${e.id || e.textContent} ${e.getBoundingClientRect().height}`);
  }, but);
  assert.deepEqual(small, [], 'buttons lower than 44 px');
}
