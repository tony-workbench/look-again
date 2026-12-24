// What a visitor gets around the public page: the picture a shared link shows, and the film.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { after, before, describe, test } from 'node:test';
import { ENGINES, launch, open } from '../tools/browser.mjs';
import { ROOT, publicSite } from '../tools/server.mjs';

const PUBLIC = 'https://tony-workbench.github.io/look-again/';
const FILM = 'look-again-recovery.mp4';
const skip = spawnSync('ffmpeg', ['-version']).error ? 'no ffmpeg to take the sound off the film' : false;
for (const engine of ENGINES)
  describe(`recorded pages in ${engine}`, () => {
    let browser, site, silent;
    before(async () => {
      browser = await launch(engine);
      site = await publicSite();
      silent = await mkdtemp(path.join(tmpdir(), 'look-again-film-')); // the same pictures without a sound track
      if (skip) return;
      const made = ['-v', 'error', '-i', `${ROOT}video/${FILM}`, '-an', '-c:v', 'copy', path.join(silent, FILM)];
      const { status, stderr } = spawnSync('ffmpeg', made, { encoding: 'utf8' });
      assert.equal(status, 0, stderr);
    });
    after(async () => {
      await browser?.close();
      await site?.close();
      if (silent) await rm(silent, { recursive: true, force: true });
    });

    test('a shared link of each page shows a picture that is there and large enough', async () => {
      const { page, context } = await open(browser);
      for (const name of ['index', 'live', 'walkthrough', 'watch']) {
        await page.goto(`${site.url}/demo/${name}.html`, { waitUntil: 'domcontentloaded' });
        const picture = await page.locator('meta[property="og:image"]').getAttribute('content');
        assert.ok(picture.startsWith(PUBLIC), `${name}: ${picture}`);
        const size = await page.evaluate(
          async (src) => {
            const image = new Image();
            image.src = src;
            await image.decode();
            return [image.naturalWidth, image.naturalHeight];
          },
          picture.replace(PUBLIC, `${site.url}/`),
        );
        assert.ok(size[0] >= 600 && size[1] >= 315, `${name}: ${size}`);
      }
      await context.close();
    });

    test('the film plays, a chapter jumps to its time, and nothing lies over the captions', { skip }, async () => {
      const { page, context, errors } = await open(browser, { viewport: { width: 390, height: 844 } });
      await page.route(`${PUBLIC}video/**`, async (route) => {
        const name = new URL(route.request().url()).pathname.split('/').pop();
        const file = await readFile(name === FILM ? path.join(silent, FILM) : `${ROOT}video/${name}`);
        // a player asks for a part: Safari's engine first for two bytes, and all of them to jump
        const [, first, last] = /bytes=(\d+)-(\d*)/.exec(route.request().headers().range || '') || [];
        const from = Number(first || 0);
        const to = Math.min(Number(last || file.length - 1), file.length - 1);
        const headers = {
          'accept-ranges': 'bytes',
          'content-range': `bytes ${from}-${to}/${file.length}`,
        };
        await route.fulfill({ status: 206, headers, body: file.subarray(from, to + 1), contentType: 'video/mp4' });
      });
      await page.goto(`${site.url}/demo/watch.html`);
      const chapters = page.locator('#chapters button');
      await chapters.first().waitFor();
      assert.ok((await chapters.count()) >= 8);
      assert.match(await page.locator('#made').textContent(), /Demo version [0-9a-f]{8}\./);
      const film = () =>
        page.locator('#film').evaluate((/** @type {HTMLVideoElement} */ v) => ({ at: v.currentTime, own: v.controls }));
      await page.locator('#film').evaluate((/** @type {HTMLVideoElement} */ v) => (v.muted = true));
      await page.click('#start');
      await page.waitForFunction(() => /** @type {any} */ (document.querySelector('#film')).currentTime > 1);
      assert.equal((await film()).own, false, "the browser's own bar would cover the captions");
      const [picture, bar] = [await page.locator('.picture').boundingBox(), await page.locator('#bar').boundingBox()];
      assert.ok(bar.y >= picture.y + picture.height - 1, 'the bar lies over the picture');
      assert.ok((await page.locator('#start').isHidden()) && (await page.locator('#loop').isHidden()));
      const cut = page.getByRole('button', { name: 'The power cut' });
      const at = Number(await cut.getAttribute('data-at'));
      await cut.click();
      await page.waitForFunction(
        (at) => /** @type {any} */ (document.querySelector('#film')).currentTime > at + 0.5,
        at,
      );
      assert.match(await page.locator('#chapters .now').innerText(), /The power cut/);
      assert.deepEqual(errors, []);
      await context.close();
    });
  });
