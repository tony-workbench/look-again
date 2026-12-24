// The public page, used as a person uses it: a parts list, signatures, a power cut, questions, deliveries.
import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { ENGINES, WIDTHS, fits, launch, open, page as newTab, tappable } from '../tools/browser.mjs';
import {
  LIST,
  finish,
  goOn,
  loadList,
  saved,
  sends,
  signAndCut,
  signBoth,
  signBothAndCut,
  standStill,
} from '../tools/order.mjs';
import { publicSite } from '../tools/server.mjs';

const LONG = Array.from({ length: 60 }, (_, i) => `TST-${i}, Test part ${i}, 2, ${20 + i}`).join('\n');
for (const engine of ENGINES)
  describe(`public page in ${engine}`, () => {
    let browser, site;
    before(async () => {
      browser = await launch(engine);
      site = await publicSite();
    });
    after(async () => {
      await browser?.close();
      await site?.close();
    });
    const start = async (options) => {
      const tab = await open(browser, options);
      await tab.page.goto(`${site.url}/demo/`);
      await tab.page.locator('#sample').waitFor();
      return tab;
    };

    test('a whole order: nothing before both signatures, a power cut, one lookup, questions, clear to build', async () => {
      const { page, context, errors } = await start();
      await loadList(page);
      assert.deepEqual((await saved(page)).books.received, {}, 'an order went out before the signatures');
      await page.getByRole('button', { name: 'Send for signatures' }).click();
      assert.ok(await page.getByRole('button', { name: 'Sign as operations director' }).isDisabled());
      await page.getByRole('button', { name: 'Sign as purchasing manager' }).click();
      assert.equal((await saved(page)).order.stage, 'approve');
      assert.deepEqual((await saved(page)).books.received, {}, 'an order went out on one signature');
      await signAndCut(page, 'Sign as operations director');
      assert.match(await page.locator('.twin .ours').textContent(), /\$0/);
      const cut = (await saved(page)).order;
      assert.equal(cut.crashes, 1);
      assert.equal(cut.lookups, 1);

      const asked = await finish(page);
      const { order, books } = await saved(page);
      assert.ok(
        asked.some((t) => /has only/.test(t)),
        `no stock question in ${asked}`,
      );
      assert.ok(
        asked.some((t) => /higher price/.test(t)),
        `no price question in ${asked}`,
      );
      assert.deepEqual([...new Set(Object.values(sends(order)))], [1], 'a line was sent twice');
      assert.equal(Object.values(books.received).length, order.lines.flatMap((l) => l.orders).length);
      assert.match(await page.locator('.facts').textContent(), /^0 orders sent twice/);
      assert.ok(order.lines.every((l) => l.status === 'ordered'));

      // the order of things after the cut: lookup, then the question, then the ordering goes on
      const at = (pattern) => order.log.findIndex((x) => pattern.test(x.text));
      const cutLine = order.log[at(/^Power cut/)].text.match(/line (\d+)/)[1];
      const lookup = at(new RegExp(`^Line ${cutLine}: asked`));
      const question = at(/now has only .* asking the manager/);
      const resumed = order.log.findIndex((x, i) => i > question && /: order sent to/.test(x.text));
      assert.ok(at(/^Power cut/) < lookup && lookup < question && question < resumed);
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('an order for one unit never sends 0 pieces: with nothing left, a split is not offered', async () => {
      const { page, context, errors } = await start();
      await page.fill('#units', '1');
      // one piece a line; the last part needs so little per unit that it would round to none
      await loadList(page, LIST.replaceAll(', 2, ', ', 1, ').replace(/, 1, (\d+)$/, ', 0.0000001, $1'));
      await page.getByRole('button', { name: 'Send for signatures' }).click();
      await signAndCut(page, 'Sign as purchasing manager');
      await goOn(page);
      await page.getByRole('button', { name: /^Bill the signed/ }).click(); // the price question comes first
      await page.getByText('has only 0 left').waitFor();
      assert.deepEqual(await page.locator('.qbtn').evaluateAll((all) => all.map((b) => b.dataset.act)), ['wait']);
      await finish(page);
      const { order, books } = await saved(page);
      const orders = [...Object.values(books.received), ...order.lines.flatMap((l) => l.orders)];
      assert.equal(orders.length, 2 * order.lines.length);
      assert.ok(orders.every((o) => o.qty === 1));
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('with the lookup taken out, the same order is sent twice and the page says so', async () => {
      const { page, context } = await start();
      await page.route('**/try/journal.js*', async (route) => {
        const response = await route.fetch();
        const body = (await response.text()).replace(
          'lookup: (key) => BOOKS.received[key] || null',
          'lookup: () => null',
        );
        await route.fulfill({ response, body });
      });
      await page.reload();
      await loadList(page);
      await signBothAndCut(page);
      await finish(page);
      const { order } = await saved(page);
      assert.ok(Object.values(sends(order)).includes(2), 'the check above cannot tell a double order');
      assert.match(await page.locator('.facts').textContent(), /^1 orders? sent twice/);
      await context.close();
    });

    test('closing the tab mid-order and opening it again sends nothing twice', async () => {
      const { page, context } = await start();
      await standStill(page, 2);
      await page.reload();
      await loadList(page);
      await signBoth(page);
      await page.waitForFunction(() => document.querySelectorAll('.cell.ordered').length >= 2);
      await page.close();
      const { page: again, errors } = await newTab(context);
      await again.goto(`${site.url}/demo/`);
      await again.getByText('Back where it stopped').waitFor();
      await finish(again);
      // the tab can close before the supplier got the order: then it is rightly sent again, and got once
      const { received } = (await saved(again)).books;
      assert.ok(
        Object.values(received).every((r) => r.times === 1),
        'a supplier got an order twice',
      );
      assert.match(await again.locator('.facts').textContent(), /^0 orders sent twice/);
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('a wrong list, a wrong file and a list that is too long each say what to change', async () => {
      const { page, context } = await start();
      const error = page.locator('#listError');
      await page.fill('#paste', 'A-1, Frame, 1\nA-2, Bolt, none');
      await page.click('#usePaste');
      assert.match(await error.textContent(), /^Row 2: check the part number and quantity/);
      const upload = (name, buffer) => page.setInputFiles('#file', { name, mimeType: 'text/plain', buffer });
      for (const [name, buffer, says] of /** @type {[string, Buffer, RegExp][]} */ ([
        ['parts.pdf', Buffer.from('x'), /^parts\.pdf: this format/],
        ['big.csv', Buffer.alloc(1024 * 1024 + 1, 'a'), /^big\.csv: the file is 1\.0 MB/],
        ['sheet.csv', Buffer.from('PK\0\0'), /^sheet\.csv: this is not a text file/],
      ])) {
        await upload(name, buffer);
        await page.waitForFunction((n) => document.querySelector('#listError').textContent.startsWith(n), name);
        assert.match(await error.textContent(), says);
      }
      const box = async (selector) => (await page.locator(selector).boundingBox()).y;
      assert.ok((await box('#listError')) < (await box('#paste')), 'the error sits above the list');
      await upload('parts.csv', Buffer.from(LIST));
      await page.waitForFunction(() => /** @type {any} */ (document.querySelector('#paste')).value.includes('TST-020'));
      assert.equal(await error.textContent(), '');
      await page.fill('#paste', Array.from({ length: 1001 }, (_, i) => `P${i}, x, none`).join('\n'));
      await page.click('#usePaste');
      assert.match(await error.textContent(), /^This list has 1,001 rows/);
      assert.equal((await saved(page)).order.stage, 'parts');
      await context.close();
    });

    test('a browser that cannot save says so and keeps the plug in', async () => {
      const { page, context } = await start();
      await standStill(page, 2);
      await page.addInitScript(() => {
        Storage.prototype.setItem = () => {
          throw new DOMException('full', 'QuotaExceededError');
        };
      });
      await page.reload();
      await loadList(page);
      assert.match(await page.locator('#notice').textContent(), /cannot save the order/);
      await signBoth(page);
      assert.ok(await page.getByRole('button', { name: 'Pull the plug' }).isDisabled());
      await page.waitForFunction(() => document.querySelectorAll('.cell.ordered').length >= 2);
      await context.close();
    });

    test("three rounds of opening and closing a line's offers leave nothing behind, also by keyboard", async () => {
      const { page, context, errors } = await start({ viewport: { width: 390, height: 844 }, hasTouch: true });
      await loadList(page);
      for (let i = 0; i < 3; i++) {
        await page.locator('.cell').nth(4).click();
        await page.getByText('Line 5 · Test part 5').waitFor();
        await page.getByRole('button', { name: 'Next line' }).click();
        await page.getByText('Line 6 · Test part 6').waitFor();
        await page.keyboard.press('Enter');
        await page.getByText('Line 7 · Test part 7').waitFor();
        await page.getByRole('button', { name: 'Close' }).click();
        assert.equal(await page.locator('.dt, .cell.sel').count(), 0);
      }
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('with a finger any line opens from a list of full size, and the list follows the open line', async () => {
      const { page, context, errors } = await start({ viewport: { width: 390, height: 844 }, hasTouch: true });
      const list = page.getByLabel('Open a line');
      assert.ok(await list.isHidden(), 'no lines yet, so no list');
      await page.locator('#sample').click();
      await page.getByText('Best offer picked for every line').waitFor();
      await fits(page, 'the sample with its long part names');
      if (await page.evaluate(() => matchMedia('(any-pointer: coarse)').matches)) {
        assert.ok((await list.boundingBox()).height >= 44);
        await list.selectOption('17');
        await page.getByText('Line 17 · Seatpost').waitFor();
        assert.ok(await page.locator('tr.pick').isVisible(), 'the chosen offer keeps its row');
        await fits(page, 'an open line');
        await page.getByRole('button', { name: 'Next line' }).click();
        assert.equal(await list.inputValue(), '18');
        await page.getByRole('button', { name: 'Close' }).click();
        assert.equal(await list.inputValue(), '0');
      } else assert.ok(await list.isHidden(), 'a mouse can press the squares');
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('a slow network and an in-app browser load the sample', async () => {
      const userAgent =
        'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Instagram 390.0';
      const { page, context, errors } = await open(browser, { userAgent, viewport: { width: 390, height: 844 } });
      await page.route('**/*', async (route) => {
        await new Promise((done) => setTimeout(done, 150));
        await route.continue();
      });
      await page.goto(`${site.url}/demo/`);
      await page.locator('#sample').click();
      await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
      const { order } = await saved(page);
      assert.equal(await page.locator('.cell[data-n]').count(), order.lines.length);
      assert.deepEqual(errors, []);
      await context.close();
    });

    test('no width overflows and every button is big enough, in both themes', async () => {
      for (const colorScheme of /** @type {const} */ (['light', 'dark'])) {
        const { page, context, errors } = await start({ colorScheme, reducedMotion: 'reduce' });
        const widths = async (stage) => {
          for (const width of WIDTHS) {
            await page.setViewportSize({ width, height: 900 });
            await fits(page, `${stage} at ${width}, ${colorScheme}`);
            await tappable(page);
          }
        };
        await widths('parts');
        await loadList(page, LONG);
        await page.locator('.cell').first().click();
        await widths('offers');
        await signBothAndCut(page);
        await widths('order');
        await goOn(page);
        await page.locator('.qcard').waitFor();
        await widths('question');
        assert.deepEqual(errors, []);
        await context.close();
      }
    });

    test('letters a tenth wider than here, as another phone may have, still fit the narrowest window', async () => {
      const { page, context } = await start({ viewport: { width: 320, height: 900 }, reducedMotion: 'reduce' });
      await page.addStyleTag({ content: '* { letter-spacing: 0.05em !important }' });
      const holds = async (stage) => {
        await fits(page, `${stage}, wider letters`);
        const out = await page.evaluate(() =>
          [...document.querySelectorAll('.stage *, .side *')]
            .filter((e) => e.checkVisibility())
            .filter((e) => e.getBoundingClientRect().right > e.closest('.stage, .side').getBoundingClientRect().right)
            .map((e) => `${e.tagName}: ${e.textContent.slice(0, 40)}`),
        );
        assert.deepEqual(out, [], `${stage}: outside its box`);
      };
      await holds('parts');
      await loadList(page, LONG);
      await page.locator('.cell').first().click();
      await holds('offers');
      await signBothAndCut(page);
      await holds('order');
      await goOn(page);
      await page.locator('.qcard').waitFor();
      await holds('question');
      await context.close();
    });

    test('with reduced motion nothing on the page moves', async () => {
      const { page, context } = await start({ reducedMotion: 'reduce' });
      await loadList(page);
      const moving = await page.evaluate(
        () =>
          [...document.querySelectorAll('.cell, button, .bar i')].filter((e) => {
            const s = getComputedStyle(e);
            return s.transitionProperty !== 'none' && s.transitionDuration.split(',').some((d) => parseFloat(d) > 0);
          }).length,
      );
      assert.equal(moving, 0);
      await context.close();
    });
  });
