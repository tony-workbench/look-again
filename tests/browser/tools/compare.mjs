// The pages of an older commit beside the pages of this folder: how they look, and what a visitor loads.
// The old pages come from `git archive` into a temporary folder. Writes compare-*.jpg (before on the left,
// after on the right) to docs/img/screens and a table to docs/screens.md.
//   npm run compare                 # against HEAD
//   npm run compare -- <commit>
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { launch, settled } from './browser.mjs';
import { commit, pagesHash } from './files.mjs';
import { measure } from './measure.mjs';
import { ROOT, fakeConsole, newWorld, publicSite, questions } from './server.mjs';

const WIDE = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };
const old = execFileSync('git', ['rev-parse', process.argv[2] || 'HEAD'], { cwd: ROOT, encoding: 'utf8' }).trim();
const work = mkdtempSync(path.join(tmpdir(), 'look-again-compare-'));
const before = `${work}/before/`;
execFileSync(
  'sh',
  ['-c', 'mkdir "$2" && git archive "$1" demo web runs/scoreboard.json | tar -x -C "$2"', '-', old, before],
  {
    cwd: ROOT,
  },
);

/** The public files and the console of one copy. The console has recorded runs and one open question. */
async function serve(root) {
  const site = await publicSite(root);
  const console_ = await fakeConsole(newWorld({ asks: [questions(NOW)[1]] }), root);
  return { site, console_ };
}
const NOW = Date.now();
/** @type {{ name: string, page: string, at: (side: any) => string, size: typeof WIDE, dark?: boolean }[]} */
const VIEWS = [
  { name: 'public', page: '`demo/index.html`', at: (s) => `${s.site.url}/demo/index.html`, size: WIDE },
  {
    name: 'public-phone',
    page: '`demo/index.html`, phone',
    at: (s) => `${s.site.url}/demo/index.html`,
    size: PHONE,
    dark: true,
  },
  { name: 'console', page: 'Console, scoreboard', at: (s) => `${s.console_.url}/`, size: WIDE },
  { name: 'inbox', page: 'Phone inbox, one question', at: (s) => s.console_.inbox, size: PHONE },
  { name: 'live', page: '`demo/live.html`', at: (s) => `${s.site.url}/demo/live.html`, size: WIDE },
  {
    name: 'walkthrough',
    page: '`demo/walkthrough.html`',
    at: (s) => `${s.site.url}/demo/walkthrough.html`,
    size: WIDE,
  },
  { name: 'watch', page: '`demo/watch.html`', at: (s) => `${s.site.url}/demo/watch.html`, size: WIDE },
];

async function picture(browser, side, view, file) {
  const colorScheme = view.dark ? 'dark' : 'light';
  const context = await browser.newContext({ viewport: view.size, colorScheme, reducedMotion: 'reduce' });
  const page = await context.newPage();
  await page.goto(view.at(side), { waitUntil: 'networkidle' });
  await page.evaluate(() => document.fonts.ready.then(() => null));
  await page.waitForFunction(
    () =>
      [...document.images].every((i) => i.complete) &&
      ![...document.querySelectorAll('[role=status]')].some((e) => /^(Loading|Reading)/.test(e.textContent)),
  );
  await settled(page);
  await page.screenshot({ path: file, animations: 'disabled' });
  await context.close();
}
/** How many of 100 pixels differ between two pictures of one size. Up to 8 of 255 in a colour is not counted:
 * the edge of a curve is not drawn the same twice. */
async function difference(browser, files) {
  const page = await browser.newPage();
  const urls = files.map((f) => `data:image/png;base64,${readFileSync(f).toString('base64')}`);
  const share = await page.evaluate(async (all) => {
    const [a, b] = await Promise.all(
      all.map(async (src) => {
        const image = new Image();
        image.src = src;
        await image.decode();
        const canvas = new OffscreenCanvas(image.width, image.height).getContext('2d');
        canvas.drawImage(image, 0, 0);
        return canvas.getImageData(0, 0, image.width, image.height).data;
      }),
    );
    let count = 0;
    for (let i = 0; i < a.length; i += 4) if ([0, 1, 2].some((c) => Math.abs(a[i + c] - b[i + c]) > 8)) count += 1;
    return (100 * count) / (a.length / 4);
  }, urls);
  await page.close();
  return share;
}
const kb = (bytes) => Math.round(bytes / 1024);
/** @param {number} share */
const percent = (share) => (share === 0 ? 'none' : share < 0.1 ? 'under 0.1 %' : `${share.toFixed(1)} %`);

const START = '<!-- npm run compare writes from here -->';
const END = '<!-- the comparison ends here -->';
for (const name of readdirSync(`${ROOT}docs/img/screens`))
  if (name.startsWith('compare-')) rmSync(`${ROOT}docs/img/screens/${name}`);
const browser = await launch('chromium');
const sides = [await serve(before), await serve(ROOT)];
try {
  const rows = [];
  for (const view of VIEWS) {
    const files = [`${work}/${view.name}-1.png`, `${work}/${view.name}-2.png`];
    const loads = [];
    for (const [i, side] of sides.entries()) {
      await picture(browser, side, view, files[i]);
      const url = new URL(view.at(side));
      loads.push(await measure(browser, url.origin, url.pathname + url.search));
    }
    const share = await difference(browser, files);
    let seen = percent(share);
    if (share) {
      const out = `img/screens/compare-${view.name}.jpg`;
      const join = 'color=white:s=16x16[gap];[gap][0]scale2ref=w=16:h=ih[gap][a];[a][gap][1]hstack=3';
      const [a, b] = files;
      execFileSync('ffmpeg', [
        '-v',
        'error',
        '-y',
        '-i',
        a,
        '-i',
        b,
        '-filter_complex',
        join,
        '-frames:v',
        '1',
        '-q:v',
        '4',
        `${ROOT}docs/${out}`,
      ]);
      seen = `[${seen}](${out})`;
    }
    const pair = (/** @type {(load: any) => number} */ of) => loads.map(of).join(' → ');
    rows.push(
      `| ${view.page} | ${seen} | ${pair((l) => l.requests)} | ${pair((l) => kb(l.bytes))} | ${pair((l) => l.first_paint_ms)} |`,
    );
  }
  const table = [
    START,
    `Taken on ${new Date().toISOString().slice(0, 10)} with Chromium ${browser.version()}, headless, with reduced motion: commit \`${old.slice(0, 12)}\` against page files \`${pagesHash()}\`, commit \`${commit()}\`. The line is 4 Mbit/s with 150 ms and an empty cache; the requests are those up to 1.5 seconds after the page loaded. A pixel differs when a colour is more than 8 of 255 away. Before → after.`,
    '',
    '| Page | Pixels that differ | Requests | Sent, KB | First paint, ms |',
    '|---|---|---|---|---|',
    ...rows,
    END,
  ].join('\n');
  console.log(table);
  const doc = `${ROOT}docs/screens.md`;
  const text = readFileSync(doc, 'utf8');
  writeFileSync(doc, text.slice(0, text.indexOf(START)) + table + text.slice(text.indexOf(END) + END.length));
} finally {
  await browser.close();
  for (const { site, console_ } of sides) {
    await site.close();
    await console_.close();
  }
  rmSync(work, { recursive: true, force: true });
}
