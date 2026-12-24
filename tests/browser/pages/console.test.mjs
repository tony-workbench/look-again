// The operator console: the real one on the recorded runs, with an empty runs folder and with its
// services off, and the stand-in for a live run.
import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { ENGINES, WIDTHS, fits, launch, noteTexts, open, settled, tappable } from '../tools/browser.mjs';
import { realConsole } from '../tools/real-console.mjs';
import { fakeConsole, newGate, newWorld, questions } from '../tools/server.mjs';

const TABS = ['Scoreboard', 'Trace', 'Approvals', 'Repairs', 'Run brief', 'Audit'];
const expected = (e) => /status of 503/.test(e); // Relate is off in these tests
for (const engine of ENGINES)
  describe(`console in ${engine}`, () => {
    let browser, real;
    before(async () => {
      browser = await launch(engine);
      real = await realConsole();
    });
    after(async () => {
      await browser?.close();
      await real?.close();
    });
    const tab = (page, name) => page.getByRole('tab', { name, exact: true });

    test('every tab opens its own panel, by mouse and by arrow key, with no error on the page', async () => {
      const { page, context, errors } = await open(browser);
      await page.goto(real.url);
      await page.locator('.card').first().waitFor();
      assert.equal(await page.locator('.card').count(), 4);
      for (const name of TABS) {
        await tab(page, name).click();
        assert.equal(await tab(page, name).getAttribute('aria-selected'), 'true');
        assert.equal(await page.getByRole('tab', { selected: true }).count(), 1);
        assert.equal(await page.getByRole('tabpanel').count(), 1);
        assert.equal(await page.getByRole('tabpanel', { name }).count(), 1);
        await page.waitForFunction(
          () => ![...document.querySelectorAll('[role=status]')].some((e) => /^(Loading|Reading)/.test(e.textContent)),
        );
      }
      await page.keyboard.press('ArrowRight');
      assert.equal(await tab(page, 'Scoreboard').getAttribute('aria-selected'), 'true');
      await page.keyboard.press('End');
      assert.equal(await tab(page, 'Audit').getAttribute('aria-selected'), 'true');
      assert.deepEqual(
        errors.filter((e) => !expected(e)),
        [],
      );
      await context.close();
    });

    test('the scoreboard shows a broken red line in red and a kept one in green, in both themes', async () => {
      for (const colorScheme of /** @type {const} */ (['light', 'dark'])) {
        const { page, context } = await open(browser, { colorScheme });
        await page.goto(real.url);
        await page.locator('.card').first().waitFor();
        const seen = await page.evaluate(() => {
          const probe = document.body.appendChild(document.createElement('i'));
          const token = (name) => {
            probe.style.color = `var(${name})`;
            return getComputedStyle(probe).color;
          };
          const drawn = (selector) => [
            ...new Set([...document.querySelectorAll(selector)].map((e) => getComputedStyle(e).color)),
          ];
          return {
            want: { bad: [token('--bad')], zero: [token('--ok')], label: [token('--mut')] },
            got: {
              bad: drawn('.card .row .bad'),
              zero: drawn('.card .row .zero'),
              label: drawn('.card .row > span:first-child'),
            },
          };
        });
        assert.deepEqual(seen.got, seen.want, colorScheme);
        assert.equal(new Set(Object.values(seen.want).flat()).size, 3);
        await context.close();
      }
    });

    test("a run's detail: its own line count, the killed line, how many spans are shown, and another run picked", async () => {
      const { page, context } = await open(browser);
      await page.goto(real.url);
      await tab(page, 'Trace').click();
      const right = page.locator('#trPaneB');
      await right.locator('.ribbon').waitFor();
      const trace = await (await fetch(`${real.url}/api/trace/s0-look_again`)).json();
      assert.equal(await right.locator('.ribbon .cell').count(), Object.keys(trace.lines).length);
      assert.equal(await right.locator('.c-crash').textContent(), '123');
      assert.match(await right.locator('h4').textContent(), /showing [\d,]+ of [\d,]+$/);
      await page.selectOption('#trB', 's0-scratch');
      await right.getByRole('heading', { name: 'From scratch' }).waitFor();
      await tab(page, 'Repairs').click();
      await page.locator('#repOut table').waitFor();
      await tab(page, 'Run brief').click();
      await page.locator('.brief p').first().waitFor();
      await context.close();
    });

    test('a slow earlier pick never replaces a later one', async () => {
      const { page, context } = await open(browser);
      const { gate, open: letGo } = newGate();
      await page.route('**/api/brief/s0-plain', async (route) => {
        await gate;
        await route.continue();
      });
      await page.goto(real.url);
      await tab(page, 'Run brief').click();
      await page.locator('.brief').waitFor();
      await page.selectOption('#brRun', 's0-plain');
      await page.selectOption('#brRun', 's0-scratch');
      const right = await fetch(`${real.url}/api/brief/s0-scratch`).then((r) => r.json());
      const shown = page.locator('.brief p').first();
      await page.waitForFunction((t) => document.querySelector('.brief p')?.textContent === t, right.en[0]);
      const late = page.waitForResponse('**/api/brief/s0-plain');
      letGo();
      await (await late).finished();
      await settled(page);
      assert.equal(await shown.textContent(), right.en[0]);
      await context.close();
    });

    test('with Relate off, Approvals and Audit say what to start', async () => {
      const { page, context } = await open(browser);
      await page.goto(real.url);
      await tab(page, 'Approvals').click();
      await page.locator('#openAsks .bad').waitFor();
      assert.match(await page.locator('#openAsks').textContent(), /Relate is not answering.*stack\.sh/);
      assert.match(await page.locator('#askHist').textContent(), /Approve the order.*signed \(purchasing manager\)/s);
      await tab(page, 'Audit').click();
      await page.locator('#auOut .bad').waitFor();
      await context.close();
    });

    test('an empty runs folder: the scoreboard says how to make runs, the other tabs do not break', async () => {
      const empty = await realConsole({ recorded: false });
      const { page, context } = await open(browser);
      await page.goto(empty.url);
      await page.getByText('no scoreboard yet').first().waitFor();
      await tab(page, 'Run brief').click();
      await page.locator('#brOut .hint').waitFor();
      assert.ok(await page.locator('#brRun').isDisabled());
      await context.close();
      await empty.close();
    });

    test('the inbox page of the real console opens with no run', async () => {
      const { page, context, errors } = await open(browser, { viewport: { width: 390, height: 844 } });
      await page.goto(`${real.url}/inbox`);
      await page.waitForFunction(() => !/Reading/.test(document.querySelector('#said').textContent));
      assert.match(await page.locator('#said').textContent(), /No run yet|Relate is not answering/);
      assert.deepEqual(
        errors.filter((e) => !expected(e)),
        [],
      );
      await context.close();
    });

    test('a live run: one press starts one run, the page follows it to its end', async () => {
      const console_ = await fakeConsole(newWorld({ delay: 700 }));
      const { world } = console_;
      const { page, context } = await open(browser);
      const nothingRuns = page.waitForResponse(/\/api\/live$/); // else a slow page joins the run below before the press
      await page.goto(console_.url);
      await nothingRuns;
      world.live = {
        running: true,
        run: 'live-1',
        lines: { 1: 'ordered', 2: 'pending', 3: 'not_ordered' },
        crash_line: 1,
        restarts: [],
        commit: '0123456789ab',
        utc: '2026-12-21T10:00:00.000Z',
        duplicates: [],
      };
      const start = page.locator('#liveGo');
      const label = await start.textContent();
      await noteTexts(page, '#liveGo');
      await start.click();
      await page.getByText('1 of 3 lines ordered').waitFor();
      await page.locator('#liveGo', { hasText: 'Running' }).waitFor(); // the lines can be there before the press is answered
      assert.equal(await page.evaluate(() => window['seen'][0]), 'Starting… (busy)');
      assert.ok(await start.isDisabled());
      assert.equal(world.starts.length, 1);
      assert.equal(
        await page.locator('#strip').textContent(),
        'commit 0123456 · 2026-12-21 10:00:00 UTC · 0 orders sent twice',
      );
      assert.match(world.starts[0].operation_id, /^[\w.-]{8,80}$/);
      world.offline = 'The console restarts.';
      await page.getByText(/1 of 3 lines ordered.*The console restarts/).waitFor();
      world.offline = '';
      world.live = {
        ...world.live,
        running: false,
        completed: true,
        lines: { 1: 'ordered', 2: 'ordered', 3: 'repaired' },
      };
      await page.getByText('3 of 3 lines ordered').waitFor();
      assert.equal(await start.textContent(), label);
      assert.ok(await start.isEnabled());
      await context.close();
      await console_.close();
    });

    test('the addresses of the API answer on the recorded runs, and say what is off or wrong', async () => {
      /** @param {string} path @param {object} [body] */
      const call = async (path, body) => {
        const post = { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) };
        const response = await fetch(real.url + path, body && post);
        return { status: response.status, said: await response.json() };
      };
      const run = 's0-look_again';
      assert.equal((await call('/api/runs')).said.length, 4);
      assert.equal((await call('/api/scoreboard')).said.runs.length, 4);
      assert.equal((await call(`/api/trace/${run}`)).said.spans.length, 3363);
      assert.equal(Object.keys((await call(`/api/board/${run}`)).said.lines).length, 161);
      assert.equal((await call(`/api/repairs/${run}`)).said.repairs.length, 3);
      assert.equal((await call(`/api/brief/${run}`)).said.en.length, 7);
      assert.equal((await call(`/api/asks/history/${run}`)).said.length, 7);
      for (const [path, status, code, body] of /** @type {[string, number, string, object?][]} */ ([
        [`/api/audit/${run}`, 503, 'RELATE_OFFLINE'],
        ['/api/asks', 503, 'RELATE_OFFLINE'],
        ['/api/trace/no-such-run', 404, 'NO_SUCH_RUN'],
        ['/api/live', 422, 'BAD_FIELD', { mode: 'other' }],
      ])) {
        const { status: seen, said } = await call(path, body);
        assert.deepEqual([seen, said.code], [status, code], path);
      }
      assert.equal((await call('/api/stop', {})).status, 200);
      assert.ok((await call('/api/safety')).said.stopped);
      assert.equal((await call('/api/resume', {})).status, 200);
      assert.ok(!(await call('/api/safety')).said.stopped);
    });

    test('an answer in another shape gives one sentence and draws nothing', async () => {
      const { page, context } = await open(browser);
      await page.route('**/api/brief/**', (route) => route.fulfill({ json: { text: 'an older console' } }));
      await page.goto(real.url);
      await tab(page, 'Run brief').click();
      await page.locator('#brOut .bad').waitFor();
      assert.match(await page.locator('#brOut').textContent(), /^The console sent something this page cannot read/);
      await context.close();
    });

    test('an open question can be answered from the Approvals tab', async () => {
      const console_ = await fakeConsole(newWorld());
      const [, changed] = questions();
      console_.world.asks = [
        { ...changed, lines: [131], card: { title: changed.title, options_full: changed.options } },
      ];
      const { page, context } = await open(browser, { extraHTTPHeaders: { 'x-test-local': '1' } });
      await page.goto(console_.url);
      await tab(page, 'Approvals').click();
      await page.locator('#openAsks [data-act="wait"]').click();
      await page.getByText('Nothing waiting.').waitFor();
      assert.deepEqual(console_.world.orders, [{ line: 131, option: 'wait' }]);
      await context.close();
      await console_.close();
    });

    test('no width overflows on any tab and every button is big enough, in both themes', async () => {
      for (const colorScheme of /** @type {const} */ (['light', 'dark'])) {
        const { page, context } = await open(browser, { colorScheme });
        await page.goto(real.url);
        await page.locator('.card').first().waitFor();
        for (const name of TABS) {
          await tab(page, name).click();
          await page.waitForFunction(
            () =>
              ![...document.querySelectorAll('[role=status]')].some((e) => /^(Loading|Reading)/.test(e.textContent)),
          );
          for (const width of WIDTHS) {
            await page.setViewportSize({ width, height: 900 });
            await fits(page, `${name} at ${width}, ${colorScheme}`);
            await tappable(page);
          }
        }
        await context.close();
      }
    });
  });
