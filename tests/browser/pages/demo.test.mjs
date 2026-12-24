// What a visitor sees without reading a manual: the first screen, the sample order and the recorded run in ten
// pictures. Nothing a visitor needs is cut off or covered, on a desktop and on two phones.
import assert from 'node:assert/strict';
import { after, before, describe, test } from 'node:test';
import { ENGINES, fits, launch, open, page as newTab, settled } from '../tools/browser.mjs';
import { finish, goOn, saved, signBoth, signBothAndCut, standStill } from '../tools/order.mjs';
import { publicSite } from '../tools/server.mjs';

const SCREENS = [
  { width: 1280, height: 800 },
  { width: 1280, height: 640 },
  { width: 390, height: 844 },
  { width: 375, height: 667 },
];
const WIDER = '* { letter-spacing: 0.03em !important }'; // another phone's letters may be wider than here
/** Parts of the page that are not wholly in the window, or have something else on top of them.
 * @param {import('playwright-core').Page} page @param {string[]} parts */
const hidden = (page, parts) =>
  page.evaluate((names) => {
    const problems = [];
    for (const name of names) {
      const all = [...document.querySelectorAll(name)].filter((e) => e.checkVisibility());
      if (!all.length) problems.push(`${name}: not there`);
      for (const part of all) {
        const { left, right, top, bottom } = part.getBoundingClientRect();
        if (left < -1 || top < -1 || right > innerWidth + 1 || bottom > innerHeight + 1)
          problems.push(`${name}: ${Math.round(top)} to ${Math.round(bottom)} of ${innerHeight}`);
        else {
          const over = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
          if (over && !part.contains(over) && !over.contains(part))
            problems.push(`${name}: covered by ${over.id || over.className}`);
        }
        if (part.scrollWidth > part.clientWidth + 1 && getComputedStyle(part).display !== 'inline')
          problems.push(`${name}: its text is cut`);
      }
    }
    return problems;
  }, parts);
const FIRST = [
  '#heroTitle',
  '#pc',
  '.say',
  '.cut',
  '.box',
  '.ghostbox',
  '.ghostbox b',
  '.supplier p',
  '#sample',
  '.src',
];

for (const engine of ENGINES)
  describe(`demo in ${engine}`, () => {
    let browser, site;
    before(async () => {
      browser = await launch(engine);
      site = await publicSite();
    });
    after(async () => {
      await browser?.close();
      await site?.close();
    });

    test('the first screen shows its whole point without a press or a scroll, on every size and in both themes', async () => {
      for (const viewport of SCREENS)
        for (const colorScheme of /** @type {const} */ (['light', 'dark'])) {
          const { page, context, errors } = await open(browser, { viewport, colorScheme });
          await page.goto(`${site.url}/demo/`);
          await settled(page);
          const where = `${viewport.width}x${viewport.height} ${colorScheme}`;
          assert.deepEqual(await hidden(page, FIRST), [], where);
          assert.match(await page.locator('.ghostbox').textContent(), /\$9,000/);
          assert.match(await page.locator('.src').textContent(), /recorded run, simulated supplier/);
          await page.addStyleTag({ content: WIDER });
          await fits(page, `${where}, wider letters`);
          assert.deepEqual(
            await hidden(page, ['#sample', '.ghostbox b', '.say', '.src']),
            [],
            `${where}, wider letters`,
          );
          const moving = await page.evaluate(
            () => document.getAnimations().filter((a) => a.playState === 'running').length,
          );
          assert.equal(moving, 0, 'it plays once and stops');
          assert.deepEqual(errors, []);
          await context.close();
        }
    });
    test('without motion the first screen is complete at once', async () => {
      const { page, context } = await open(browser, { viewport: SCREENS[0], reducedMotion: 'reduce' });
      await page.goto(`${site.url}/demo/`);
      assert.deepEqual(await hidden(page, FIRST), []);
      assert.equal(await page.locator('.ghostbox').evaluate((e) => getComputedStyle(e).opacity), '1');
      await context.close();
    });

    test('the sample goes from start to end by pressing only the marked button, which is always in the window', async () => {
      await Promise.all(
        SCREENS.map(async (viewport) => {
          const { page, context, errors } = await open(browser, { viewport, hasTouch: viewport.width < 800 });
          await page.goto(`${site.url}/demo/`);
          await page.addStyleTag({ content: WIDER });
          await page.click('#sample');
          const either = page.locator('.plug, .qbtn:not(.quiet), #act button.primary:not(:disabled)').first();
          const marked = page.locator('.qbtn:not(.quiet), #act button.primary:not(:disabled)').first();
          const seen = [];
          for (let n = 0; n < 25; n++) {
            await either.waitFor();
            if (!seen.includes('back') && (await page.locator('.plug').isVisible())) {
              assert.deepEqual(await hidden(page, ['.plug']), [], `${viewport.width}x${viewport.height}: the plug`);
              // pressed inside the page; a question that came first is answered first, then the plug is there again
              const cut = await page.waitForFunction(() => {
                if (document.querySelector('.qbtn')) return 'question';
                const plug = /** @type {HTMLElement} */ (document.querySelector('.plug'));
                if (!plug || document.querySelectorAll('#grid .cell.ordered').length < 121) return false;
                plug.click();
                return 'cut';
              });
              if ((await cut.jsonValue()) === 'cut') {
                await page.getByText('Back where it stopped').waitFor();
                seen.push('back');
              }
            }
            await marked.waitFor();
            const title = await page.locator('#title').innerText();
            const where = `${viewport.width}x${viewport.height}, ${title}`;
            const need = seen.at(-1) === 'back' ? ['#title', '.thread .ask', '.thread .yes'] : ['#title'];
            assert.deepEqual(await hidden(page, need), [], where);
            if (seen.at(-1) === 'back') {
              const said = await page.locator('#card').innerText();
              assert.match(said, /Order [\d,]+ × [\s\S]*\$[\d,.]+\s+line \d+ sent again, paid twice/);
              assert.deepEqual(await hidden(page, ['.twin small']), [], `${where}: under the amounts`);
              const [amounts, bar] = [
                await page.locator('.twin').boundingBox(),
                await page.locator('#act').boundingBox(),
              ];
              assert.ok(amounts.y + amounts.height <= bar.y, `${where}: the button lies over the amounts`);
            }
            const button = await marked.boundingBox();
            assert.ok(
              button.y >= 0 && button.y + button.height <= viewport.height + 1,
              `${where}: the button is at ${button.y}`,
            );
            await fits(page, where);
            const words = await page.locator('body').innerText();
            assert.doesNotMatch(words, /\b20\d\d-\d\d|\b\d{1,2}:\d\d\b|\bUTC\b/, `${where}: a date or a time`);
            seen.push(title.replace(/\s+/g, ' '));
            if (await page.getByRole('button', { name: 'Order another list' }).isVisible()) break;
            if (title.startsWith('A clear yes')) {
              assert.deepEqual(
                await page
                  .locator('.letters .to')
                  .allInnerTexts()
                  .then((a) => a.map((t) => /straight through/.test(t))),
                [true, false, false],
              );
              assert.match(await page.locator('.source').innerText(), /^Test letters/);
              if (viewport.width > 900)
                assert.deepEqual(await hidden(page, ['.simnote > span', '.simnote a']), [], `${where}: the last line`);
            }
            const pressed = `${await page.locator('#title').textContent()}${await marked.textContent()}`;
            await marked.click();
            await page.waitForFunction((old) => {
              const button = document.querySelector('.qbtn:not(.quiet), #act button.primary:not(:disabled)');
              return `${document.querySelector('#title').textContent}${button?.textContent}` !== old;
            }, pressed);
          }
          for (const step of [
            /^Best offer/,
            /^Sign the/,
            /^back$/,
            /^One question/,
            /^A clear yes/,
            /late/,
            /can be built$/,
          ])
            assert.ok(
              seen.some((t) => step.test(t)),
              `${step} is missing in ${seen}`,
            );
          assert.match(await page.locator('.facts').innerText(), /^0 orders sent twice/);
          assert.deepEqual(errors, []);
          await context.close();
        }),
      );
    });
    test('a page that comes back in the middle of an order is not shown before its bike can be painted', async () => {
      const { page, context, errors } = await open(browser);
      await page.goto(`${site.url}/demo/`);
      await page.click('#sample');
      await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
      await page.addInitScript(() => {
        const decode = HTMLImageElement.prototype.decode;
        HTMLImageElement.prototype.decode = async function () {
          await decode.call(this);
          await new Promise((done) => setTimeout(done, 400));
          Object.assign(window, { decoded: (window['decoded'] || 0) + 1 });
        };
        const look = () => {
          const seen = document.body && getComputedStyle(document.body).visibility === 'visible';
          if (seen && document.querySelector('#title')?.textContent)
            Object.assign(window, { atFirst: [window['decoded'] || 0, document.querySelectorAll('#bike img').length] });
          else requestAnimationFrame(look);
        };
        requestAnimationFrame(look);
      });
      await page.reload();
      await page.waitForFunction(() => window['atFirst']);
      const [decoded, pictures] = await page.evaluate(() => window['atFirst']);
      assert.ok(pictures > 5 && decoded === pictures, `${decoded} of ${pictures} pictures were ready`);
      assert.deepEqual(errors, []);
      await context.close();
    });
    test('after a power cut the visitor decides when it goes on, and starting over there leaves nothing running', async () => {
      const { page, context } = await open(browser);
      await page.addInitScript(() => {
        // the timer that lets it go on by itself after half a minute is kept here, to be run when the test wants it
        const [set, clear] = [window.setTimeout, window.clearTimeout];
        const kept = new Map();
        Object.assign(window, { kept });
        // @ts-ignore
        window.setTimeout = (work, ms, ...more) => {
          if (ms !== 30000) return set(work, ms, ...more);
          kept.set(-1, work);
          return -1;
        };
        window.clearTimeout = (id) => (id === -1 ? void kept.delete(-1) : clear(id));
      });
      await page.goto(`${site.url}/demo/`);
      await page.click('#sample');
      await signBothAndCut(page);
      await page.getByRole('button', { name: 'Go on ordering' }).waitFor();
      const count = await page.locator('#grid .cell.ordered').count();
      await page.waitForTimeout(1500);
      assert.equal(await page.locator('#grid .cell.ordered').count(), count, 'it went on before the visitor had read');
      assert.equal(await page.evaluate(() => window['kept'].size), 1, 'it would not go on by itself');
      page.on('dialog', (d) => d.accept());
      await page.getByRole('button', { name: 'Start over' }).click();
      await page.locator('#sample').waitFor();
      assert.equal(await page.evaluate(() => window['kept'].size), 0, 'the timer is still there');
      await page.waitForTimeout(1500);
      assert.ok(await page.locator('#sample').isVisible(), 'an order that is gone went on');
      await context.close();
    });

    test('while it orders, a slow press on a square opens it, and the keyboard goes from one marked button to the next, but never to the plug or an answer', async () => {
      const { page, context, errors } = await open(browser);
      await page.goto(`${site.url}/demo/`);
      await page.locator('#sample').focus();
      const steps = {
        'Send for signatures': 'Send for signatures',
        'Sign as purchasing manager': 'Sign as purchasing manager',
        'Sign as operations director': 'Sign as operations director',
        'Pull the plug': 'Ordering line by line',
      };
      for (const [button, next] of Object.entries(steps)) {
        await page.keyboard.press('Enter');
        await page.getByRole('button', { name: button }).waitFor();
        await page.waitForFunction((t) => document.activeElement.textContent.trim() === t, next);
      }
      await page.keyboard.press('Enter');
      for (const line of [60, 90, 140]) {
        const square = await page.locator(`.cell[data-n="${line}"]`).boundingBox();
        await page.mouse.move(square.x + 5, square.y + 5);
        await page.mouse.down();
        await page.waitForTimeout(180);
        await page.mouse.up();
        await page.getByText(`Line ${line} · `).waitFor();
      }
      await page.locator('.qbtn').first().waitFor();
      assert.ok(
        await page.evaluate(() => !document.activeElement.closest('#card')),
        'the keyboard went to an answer by itself',
      );
      assert.equal((await saved(page)).order.crashes, 0, 'Enter cut the power');
      assert.deepEqual(errors, []);
      await context.close();
    });
    test('an order that is open in one tab is not worked on in a second one, until the first is closed', async () => {
      const { page, context } = await open(browser);
      await standStill(page, 2);
      await page.goto(`${site.url}/demo/`);
      const { page: second } = await newTab(context);
      await second.goto(`${site.url}/demo/`);
      await page.click('#sample');
      await signBoth(page);
      await page.locator('.cell.ordered').first().waitFor();
      await second.click('#sample');
      const alert = second.locator('#otherTab');
      await alert.getByText('An order is open in another tab').waitFor();
      const box = await alert.boundingBox();
      assert.ok(box.y >= 0 && box.y + box.height <= second.viewportSize().height, `the message is at ${box.y}`);
      assert.ok(await second.evaluate(() => scrollY === 0));
      await second.reload();
      await second.getByText('This order is open in another tab').waitFor();
      assert.equal((await saved(second)).order.crashes, 0, 'the second tab took the order for one that was cut off');
      assert.equal(await second.locator('#act button').count(), 0);
      await page.close();
      await second.getByText('Back where it stopped').waitFor();
      assert.equal((await saved(second)).order.crashes, 1);
      await context.close();
    });
    test('the message about another tab goes away when that tab is closed', async () => {
      const { page, context } = await open(browser, { viewport: { width: 375, height: 667 } });
      await page.goto(`${site.url}/demo/`);
      const { page: second } = await newTab(context);
      await second.goto(`${site.url}/demo/`);
      await page.click('#sample');
      await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
      await second.click('#sample');
      await second.locator('#otherTab').getByText('another tab').waitFor();
      assert.deepEqual(await hidden(second, ['#otherTab', '#sample']), []);
      await page.close();
      await second.waitForFunction(() => document.querySelector('#otherTab').textContent === '');
      await context.close();
    });
    test('a power cut on the line whose price went up: first what was asked, then the question', async () => {
      const { page, context } = await open(browser);
      await page.goto(`${site.url}/demo/`);
      await page.click('#sample');
      await signBothAndCut(page, 149);
      assert.match(await page.locator('.twin .ghost small').innerText(), /^line 150 /);
      assert.equal(await page.locator('.qbtn').count(), 0);
      await goOn(page);
      await page.getByText('confirmed a higher price').waitFor();
      await finish(page);
      assert.match(await page.locator('.facts').innerText(), /^0 orders sent twice/);
      await context.close();
    });

    test('the recorded run: ten pictures, each fits, and the addresses of the old scenes still open one', async () => {
      const { page, context, errors } = await open(browser, { reducedMotion: 'reduce' });
      const OLD = {
        intro: 1,
        match: 2,
        nobody: 3,
        brakes: 4,
        orders: 4,
        price: 5,
        crash: 6,
        resume: 7,
        lookup: 7,
        battery: 8,
        late: 9,
        acks: 10,
        proof: 10,
        end: 10,
      };
      for (const [name, at] of Object.entries(OLD)) {
        await page.goto('about:blank');
        await page.goto(`${site.url}/demo/walkthrough.html#${name}`);
        await page.locator('#stage[data-scene]').waitFor();
        assert.equal(await page.locator('#counter').innerText(), `${at} / 10`, name);
        for (const viewport of SCREENS) {
          await page.setViewportSize(viewport);
          await fits(page, `${name} at ${viewport.width}`);
          assert.deepEqual(await hidden(page, ['#scene-title', '#next']), [], `${name} at ${viewport.width}`);
        }
      }
      await page.goto('about:blank');
      await page.goto(`${site.url}/demo/walkthrough.html#lookup`);
      const [lens, row, name] = await Promise.all(
        ['.lens', '.win .row', '.win .bar span'].map((part) => page.locator(part).first().boundingBox()),
      );
      assert.ok(lens.y + lens.height <= row.y && lens.x >= name.x + name.width, 'the magnifier lies on a line of text');
      await page.goto('about:blank');
      await page.goto(`${site.url}/demo/walkthrough.html#late`);
      await page.locator('.cal .wk').nth(3).waitFor();
      const weeks = await page
        .locator('.cal .wk')
        .evaluateAll((all) => all.map((e) => Math.round(e.getBoundingClientRect().left)));
      assert.equal(new Set(weeks).size, 4, 'the four weeks lie on top of each other');
      // desktop WebKit and Firefox do not know this property
      const adjusts = await page.evaluate(
        () =>
          !CSS.supports('text-size-adjust', '100%') ||
          getComputedStyle(document.documentElement).getPropertyValue('text-size-adjust') === '100%',
      );
      assert.ok(adjusts, 'a phone may enlarge the text by itself');
      await page.goto(`${site.url}/demo/walkthrough.html#apps`);
      await page.waitForURL(/live\.html#workflow$/);
      assert.deepEqual(errors, []);
      await context.close();
    });
  });
