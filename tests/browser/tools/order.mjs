// The steps of an order on the public page, as a person takes them.
import { readFileSync } from 'node:fs';
import { SAMPLE, STEP_MS } from '../../../demo/try/content.js';

const WAITS = readFileSync(new URL('../../../demo/try/order.js', import.meta.url), 'utf8').match(
  /sleep\(stepMs\(\).*\);/g,
);
if (WAITS?.join() !== 'sleep(stepMs() / 2);,sleep(stepMs() / 2);')
  throw new Error('demo/try/order.js waits in another way for each order now: change HALF_STEPS to match');
/** How long the page waits, twice for each order: the sample, another list. */
const HALF_STEPS = [SAMPLE.stepMs / 2, STEP_MS / 2];

/** A short list: 20 parts, dear enough at 500 units that the director signs too. */
export const LIST = Array.from(
  { length: 20 },
  (_, i) => `TST-${String(i + 1).padStart(3, '0')}, Test part ${i + 1}, 2, ${20 + i}`,
).join('\n');

/** What the page saved: its journal and the suppliers' books. @param {import('playwright-core').Page} page */
export const saved = (page) =>
  page.evaluate(() => ({
    order: JSON.parse(localStorage.getItem('lookagain.try.v1')),
    books: JSON.parse(localStorage.getItem('lookagain.try.suppliers.v1')),
  }));
/** @param {import('playwright-core').Page} page @param {string} [list] */
export async function loadList(page, list = LIST) {
  await page.fill('#paste', list);
  await page.click('#usePaste');
  await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
  // the page draws everything once more after the last offer, which closes an open line
  await page.getByText(/^Read .* offers from/).waitFor({ state: 'attached' });
}
/** @param {import('playwright-core').Page} page */
export async function signBoth(page) {
  await page.getByRole('button', { name: 'Send for signatures' }).click();
  await page.getByRole('button', { name: 'Sign as purchasing manager' }).click();
  await page.getByRole('button', { name: 'Sign as operations director' }).click();
}
/** Presses the button that starts the ordering, and pulls the plug as soon as `orders` lines are ordered; waits until
 * the screen has gone black and the page is back. The page itself does it, at the change that draws the line: the ordering does not wait for a slow
 * test, and between two lines there are only some hundredths of a second.
 * @param {import('playwright-core').Page} page @param {string} signature @param {number} [orders] */
export async function signAndCut(page, signature, orders = 0) {
  await page.locator('button:enabled', { hasText: signature }).waitFor();
  await page.evaluate(
    ([name, least]) =>
      new Promise((pulled) => {
        let pressed = false;
        const watcher = new MutationObserver(() => {
          const plug = /** @type {HTMLButtonElement} */ (document.querySelector('#act .plug:enabled'));
          if (pressed) {
            if (/** @type {HTMLElement} */ (document.querySelector('#off')).hidden) return;
            watcher.disconnect();
            pulled(null);
          } else if (plug && document.querySelectorAll('#grid .cell.ordered').length >= Number(least)) {
            pressed = true;
            plug.click();
          }
        });
        watcher.observe(document.body, { subtree: true, childList: true, attributes: true });
        [...document.querySelectorAll('button')].find((b) => b.textContent.trim() === name).click();
      }),
    [signature, orders],
  );
  await page.getByText('Back where it stopped').waitFor();
}
/** From the next load of this tab on, the ordering stands still after `orders` lines, with the next order on its way:
 * what has to happen in the middle of an order then has all the time it needs.
 * @param {import('playwright-core').Page} page @param {number} orders */
export const standStill = (page, orders) =>
  page.addInitScript(
    ([least, ...halfSteps]) => {
      const set = window.setTimeout;
      // @ts-ignore
      window.setTimeout = (work, ms, ...more) =>
        halfSteps.includes(ms) && document.querySelectorAll('#grid .cell.ordered').length >= least
          ? 0
          : set(work, ms, ...more);
    },
    [orders, ...HALF_STEPS],
  );
/** Both signatures, and the power cut after `orders` lines. @param {import('playwright-core').Page} page */
export async function signBothAndCut(page, orders = 0) {
  await page.getByRole('button', { name: 'Send for signatures' }).click();
  await page.getByRole('button', { name: 'Sign as purchasing manager' }).click();
  await signAndCut(page, 'Sign as operations director', orders);
}
/** After a power cut: the visitor has read what happened. @param {import('playwright-core').Page} page */
export const goOn = (page) => page.getByRole('button', { name: 'Go on ordering' }).click();
/** Answers each question with its first button and steps through the weeks, to the end.
 * @param {import('playwright-core').Page} page @returns {Promise<string[]>} the questions, in order */
export async function finish(page) {
  const asked = [];
  const next = page.locator('.qbtn, #act button.primary').first();
  for (;;) {
    await next.waitFor();
    if (await page.getByRole('button', { name: 'Order another list' }).isVisible()) return asked;
    const title = await page.evaluate(() => document.querySelector('.qtitle')?.textContent);
    if (title) asked.push(title);
    await next.click();
  }
}
/** How often each order was sent, from the log. A split line has one order to each supplier. @param {any} order */
export function sends(order) {
  const count = {};
  for (const { text } of order.log) {
    if (/^Line \d+: order sent to/.test(text)) count[text] = (count[text] || 0) + 1;
  }
  return count;
}
