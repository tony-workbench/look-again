// The phone inbox against the stand-in console: answering, double taps, two tabs, a console that goes away.
import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import {
  ENGINES,
  WIDTHS,
  fits,
  launch,
  open,
  noteTexts,
  page as newTab,
  settled,
  tappable,
} from '../tools/browser.mjs';
import { askedAgain, fakeConsole, newGate, newWorld, questions } from '../tools/server.mjs';

const PHONE = { viewport: { width: 390, height: 844 } };
for (const engine of ENGINES)
  describe(`phone inbox in ${engine}`, () => {
    let browser;
    before(async () => {
      browser = await launch(engine);
    });
    after(() => browser?.close());
    /** @param {Partial<ReturnType<typeof newWorld>>} [state] */
    const start = async (state, options = {}) => {
      const console_ = await fakeConsole(newWorld({ asks: questions(), ...state }));
      const tab = await open(browser, { ...PHONE, ...options });
      await tab.page.goto(console_.inbox);
      await tab.page.waitForFunction(() => !/Reading/.test(document.querySelector('#said').textContent));
      const stop = async () => {
        await tab.context.close();
        await console_.close();
      };
      return { ...tab, console: console_, world: console_.world, stop };
    };
    const card = (page, title) => page.locator('.qcard', { hasText: title });

    test('one answer: Sending, Sent, the card goes, and it stays gone after a reload', async () => {
      const { page, world, errors, stop } = await start({ delay: 800 });
      assert.equal(new URL(page.url()).search, '', 'the key stays in the address');
      const battery = card(page, 'Battery stock fell');
      assert.match(await battery.textContent(), /Approved · primary supplier/);
      assert.match(await battery.textContent(), /Answer by \d\d:\d\d|Answer by \w{3}/);
      const split = battery.getByRole('button').first();
      await noteTexts(page, '[data-ask="run-L131:decision"] [data-act="split"]');
      await split.click();
      await page.waitForFunction(() => window['seen'].some((/** @type {string} */ s) => s.startsWith('Sent')));
      const seen = await page.evaluate(() => window['seen']);
      assert.ok(seen.includes('Sending… (busy)'), `it did not say that it was sending: ${seen}`);
      await battery.waitFor({ state: 'detached' });
      assert.deepEqual(world.orders, [{ line: 131, option: 'split' }]);
      assert.equal(world.answers[0].revision, 'r2');
      assert.ok(world.answers[0].shown_at);
      await page.reload();
      await card(page, 'Did the supplier get').waitFor();
      assert.equal(await battery.count(), 0);
      assert.deepEqual(errors, []);
      await stop();
    });

    test('a signature opens every line it is for, and the list stays open when the page reads again', async () => {
      const { page, world, errors, stop } = await start();
      const order = card(page, 'The whole order');
      await order.getByText('All lines').click();
      const rows = order.locator('tbody tr');
      await rows.nth(160).waitFor();
      assert.equal(await rows.count(), 161);
      assert.equal(await rows.nth(130).textContent(), '131 Battery pack500 × USD 182.50second approved supplier');
      assert.equal(await rows.nth(159).textContent(), '160 Part 1601,000 (needs 500) × USD 1.25primary supplier');
      assert.equal(world.answers.length, 0, 'opening the list answered the question');
      await fits(page, 'the open list');
      world.asks = world.asks.slice(0, 2); // something else changed, so the cards are drawn again
      await card(page, 'Did the supplier get').waitFor({ state: 'detached' });
      assert.equal(await rows.count(), 161);
      assert.equal(await card(page, 'Battery stock fell').getByText('All lines').count(), 0);
      assert.deepEqual(errors, []);
      await stop();
    });

    test('the whole order again: each changed line with both prices comes before the rest and the buttons', async () => {
      const sizes = [{ width: 375, height: 667 }, PHONE.viewport];
      for (const [again, viewport] of ['po_reapproval', 'director_reapproval'].flatMap((event) =>
        sizes.map((size) => /** @type {const} */ ([askedAgain(event), size])),
      )) {
        const director = again.event === 'director_reapproval';
        const { page, world, errors, stop } = await start({ asks: [again], delay: 0 }, { viewport });
        world.lines = world.lines.filter((x) => !again.moved.some((m) => m.line === x.line));
        const order = card(page, `The whole order, USD ${director ? '420,129.50' : '417,355.50'}`);
        const rows = order.locator('tbody tr');
        assert.equal(await rows.count(), 3, 'the changed lines are open, the others folded');
        const plain = (/** @type {string} */ text) => text.replaceAll('\u00a0', ' ');
        const cells = (await rows.first().locator('th, td').allTextContents()).map(plain);
        assert.deepEqual(cells, ['52 Rear rack', '500 × USD 21.40primary supplier', '500 × USD 25.45primary supplier']);
        const short = plain(await rows.nth(2).locator('td').last().textContent());
        const split = /120 × USD 182\.50primary supplier380 × USD 189\.80second approved supplier/;
        assert.match(short, director ? split : /^500 × USD 182\.50primary supplier/);
        assert.match(short, /stock 120, the line needs 500/);
        const top = async (/** @type {any} */ part) => (await part.boundingBox()).y;
        const rest = order.getByText('158 lines that did not change');
        assert.ok((await top(rows.last())) < (await top(rest)));
        assert.ok((await top(rest)) < (await top(order.getByRole('button', { name: 'Sign', exact: true }))));
        await fits(page, 'the changed lines');
        await rest.click();
        await rows.nth(160).waitFor();
        assert.equal(await rows.count(), 161, 'every line of the order is in one of the two lists');
        assert.equal(await order.locator('tbody th', { hasText: 'Rear rack' }).count(), 1);
        await fits(page, 'both lists open');
        await order.getByRole('button', { name: 'Sign', exact: true }).click();
        await order.waitFor({ state: 'detached' });
        assert.equal(world.answers[0].approve, true);
        assert.deepEqual(errors, []);
        await stop();
      }
    });

    test('one refused line: only that line waits, with its buttons, and nothing else is asked', async () => {
      const refused = questions().find((q) => q.id === 'run-L131:decision');
      const {
        page,
        console: c,
        context,
        stop,
      } = await start({
        asks: [refused],
        live: {
          running: true,
          run: 'live-1',
          lines: Object.fromEntries(Array.from({ length: 161 }, (_, i) => [i + 1, i === 130 ? 'asked' : 'ordered'])),
          asked: [131],
        },
      });
      assert.equal(await page.locator('.qcard').count(), 1);
      const buttons = card(page, 'line 131').getByRole('button');
      assert.equal(await buttons.count(), 3);
      for (const button of await buttons.all()) assert.ok(await button.isEnabled());
      const { page: live } = await newTab(context);
      await live.goto(c.url);
      await live.getByText('160 of 161 lines ordered · waiting for the manager: line 131').waitFor();
      await stop();
    });

    test('a double tap on Sign is one answer', async () => {
      const { page, world, stop } = await start({ delay: 100 });
      await page.evaluate(() => {
        const sign = /** @type {HTMLButtonElement} */ (document.querySelector('[data-act="sign"]'));
        sign.click();
        sign.click();
      });
      await card(page, 'The whole order').waitFor({ state: 'detached' });
      assert.equal(world.answers.length, 1);
      assert.equal(world.answers[0].approve, true);
      await stop();
    });

    test('two tabs: the second answer is refused with a plain sentence and the card goes', async () => {
      const { page, context, console: c, world, stop } = await start();
      const { page: second } = await newTab(context);
      await second.goto(c.inbox);
      await card(second, 'Battery stock fell').waitFor();
      await second.route('**/api/inbox', () => {}); // the second tab still shows the old question
      await page.locator('[data-act="wait"]').first().click();
      await card(page, 'Battery stock fell').waitFor({ state: 'detached' });
      await second.locator('[data-act="split"]').click();
      await second.waitForFunction(() => /already answered/.test(document.querySelector('#err').textContent));
      await second.unroute('**/api/inbox');
      await second.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
      await card(second, 'Battery stock fell').waitFor({ state: 'detached' });
      assert.equal(world.answers.length, 1);
      await stop();
    });

    test('a refused answer gives the buttons back with the reason, and a changed question is drawn again', async () => {
      const { page, world, stop } = await start();
      world.refuse = {
        status: 503,
        code: 'ENGINE_OFFLINE',
        detail: 'The run is restarting. Send it again in a moment.',
      };
      await page.locator('[data-act="split"]').click();
      await page.waitForFunction(() => /restarting/.test(document.querySelector('#err').textContent));
      assert.match(await page.locator('#err').textContent(), /^Not sent\./);
      await page.locator('[data-act="split"]:enabled').waitFor();
      world.asks = world.asks.map((a) =>
        a.line === 131 && a.kind === 'line' ? { ...a, revision: 'r9', title: 'Battery stock fell to 40' } : a,
      );
      await page.locator('[data-act="split"]').click();
      await card(page, 'fell to 40').waitFor();
      assert.equal(world.answers.length, 0, 'an answer to the old question was taken');
      await stop();
    });

    test('the console goes away: the last questions stay, greyed with their time, and come back', async () => {
      const { page, world, stop } = await start();
      world.offline = 'Relate is not answering. Start it with scripts/stack.sh up, then try again.';
      await page.locator('#asks.old').waitFor();
      assert.match(
        await page.locator('#said').textContent(),
        /Relate is not answering.*Last read at \d\d:\d\d\. This page keeps trying\./,
      );
      assert.equal(await page.locator('.qcard').count(), 5);
      assert.equal(await page.locator('#asks button:enabled').count(), 0);
      world.offline = '';
      await page.locator('#asks:not(.old)').waitFor();
      assert.ok(await page.locator('[data-act="split"]').isEnabled());
      await stop();
    });

    test('a slow older read never replaces a newer one', async () => {
      const { page, world, stop } = await start();
      const { gate, open: letGo } = newGate();
      let held = null; // the read that is answered late, with what was true when it was asked
      await page.route('**/api/inbox', async (route) => {
        if (held) return route.continue();
        held = route.request();
        const response = await route.fetch();
        world.asks = world.asks.slice(0, 1);
        await gate;
        await route.fulfill({ response }).catch(() => {}); // the page may have given it up by then
      });
      await page.waitForRequest('**/api/inbox');
      while (world.asks.length > 1) await new Promise((done) => setTimeout(done, 20));
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); // asks at once
      await page.waitForFunction(() => document.querySelectorAll('.qcard').length === 1);
      letGo();
      await held.response().then((r) => r?.finished());
      await settled(page);
      assert.equal(await page.locator('.qcard').count(), 1);
      await stop();
    });

    test('Stop holds every order and Resume lets them go', async () => {
      const { page, world, stop } = await start();
      await page.getByRole('button', { name: 'Stop every order' }).click();
      await page.getByText('Every order waits.').waitFor();
      assert.ok(world.stopped);
      await page.getByRole('button', { name: 'Resume' }).click();
      await page.getByRole('button', { name: 'Stop every order' }).waitFor();
      assert.equal(world.stopped, null);
      await stop();
    });

    test('without the key: one sentence, no data, and no more reads', async () => {
      const console_ = await fakeConsole(newWorld({ asks: questions() }));
      const { page, context } = await open(browser, PHONE);
      await page.goto(`${console_.url}/inbox`);
      await page.getByText('Open the link shown on the live run page').waitFor();
      const before_ = console_.world.requests.length;
      await page.waitForTimeout(2500);
      assert.equal(console_.world.requests.length, before_);
      assert.equal(await page.locator('.qcard').count(), 0);
      await context.close();
      await console_.close();
    });

    test('a question for the other role has no buttons', async () => {
      const { page, stop } = await start();
      const second = card(page, 'Split 120 + 380');
      assert.match(await second.textContent(), /Waits for the operations director/);
      assert.equal(await second.getByRole('button').count(), 0);
      await stop();
    });

    test('reads every 2 seconds, not faster', async () => {
      const { page, world, stop } = await start({ asks: [] });
      const [first, begun] = [world.requests.length, Date.now()];
      await page.waitForTimeout(5000);
      const [reads, seconds] = [world.requests.length - first, (Date.now() - begun) / 1000]; // a busy computer waits longer
      assert.ok(reads <= seconds / 2 + 1, `${reads} reads in ${seconds} seconds`);
      await stop();
    });

    test('no width overflows and every button is big enough, in both themes', async () => {
      for (const colorScheme of /** @type {const} */ (['light', 'dark'])) {
        const { page, errors, stop } = await start(
          { stopped: { source: 'phone', reason: 'a person pressed Stop' } },
          { colorScheme },
        );
        for (const width of WIDTHS) {
          await page.setViewportSize({ width, height: 844 });
          await fits(page, `inbox at ${width}, ${colorScheme}`);
          await tappable(page);
        }
        assert.deepEqual(errors, []);
        await stop();
      }
    });
  });
