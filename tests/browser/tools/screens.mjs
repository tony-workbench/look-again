// Takes the pictures in docs/img/screens, one short recording, and docs/img/look-again.png, and writes the
// table in docs/screens.md with the version they show. Look at every picture before you commit it.
//   npm run screens            # about two minutes; needs ffmpeg for the recording
import { execFileSync } from 'node:child_process';
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { launch, settled } from './browser.mjs';
import { MOTION, PAGE_FILES, commit, pagesHash, sha256 } from './files.mjs';
import { finish, goOn, loadList, signBothAndCut } from './order.mjs';
import { realConsole } from './real-console.mjs';
import { ROOT, askedAgain, fakeConsole, newGate, newWorld, publicSite, questions } from './server.mjs';

const OUT = `${ROOT}docs/img/screens/`;
const WORK = `${ROOT}tests/browser/out/`;
const rows = [];
/** @param {import('playwright-core').Page} page @param {string} name @param {string} state */
async function shot(page, name, state) {
  const { width, height } = page.viewportSize();
  const dark = await page.evaluate(() => matchMedia('(prefers-color-scheme: dark)').matches);
  await page.mouse.move(0, 0);
  await settled(page); // the first screen plays once, colours fade
  await page.screenshot({ path: `${OUT}${name}.jpg`, type: 'jpeg', quality: 82 });
  rows.push(`| [${name}](img/screens/${name}.jpg) | ${state} | ${width} × ${height} | ${dark ? 'dark' : 'light'} |`);
}
const WIDE = { width: 1280, height: 800 };
const PHONE = { width: 390, height: 844 };
/** @param {import('playwright-core').Browser} browser @param {any} options */
const tab = async (browser, options) =>
  (await browser.newContext({ deviceScaleFactor: options.viewport === PHONE ? 2 : 1, ...options })).newPage();

const BEFORE_THE_CUT = 122; // the power goes at the display order, line 123, as in the recorded run
async function toTheLetters(page) {
  while (!(await page.locator('.letters li').count())) {
    const answer = page.locator('.qbtn').first();
    if (await answer.isVisible()) await answer.click();
    await page.waitForTimeout(100);
  }
}
async function publicPage(browser, site) {
  const page = await tab(browser, { viewport: WIDE, colorScheme: 'light' });
  await page.goto(`${site.url}/demo/`);
  await shot(page, 'try-first', 'Public page, the first screen after it has played');
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.screenshot({ path: `${ROOT}docs/img/look-again.png` });
  rows.push('| [look-again](img/look-again.png) | The same, at the top of the README | 1280 × 720 | light |');
  await page.setViewportSize(WIDE);
  await page.evaluate(
    () =>
      new Promise((done) => {
        addEventListener('scrollend', () => done(null), { once: true });
        /** @type {HTMLElement} */ (document.querySelector('#ownList')).click();
      }),
  );
  await shot(page, 'try-parts', 'Your own list, below the first screen');
  await page.click('#sample');
  await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
  await page.locator('.cell[data-n="131"]').click();
  await shot(page, 'try-offers', 'Step 2: offers read, one line open');
  await signBothAndCut(page, BEFORE_THE_CUT);
  await shot(page, 'try-back', 'Step 4, back after the power cut: the order was looked up, not sent again');
  await goOn(page);
  await page.locator('.qcard').waitFor();
  await shot(page, 'try-question', 'One line changed meanwhile and waits for one answer');
  await toTheLetters(page);
  await shot(page, 'try-letters', 'Three test letters: a clear yes goes through, a question becomes a card');
  await finish(page);
  await shot(page, 'try-done', 'Step 5: every part is in, nothing was ordered twice');
  await page.context().close();
}
async function publicPhone(browser, site) {
  const page = await tab(browser, { viewport: PHONE, colorScheme: 'dark', hasTouch: true });
  await page.goto(`${site.url}/demo/`);
  await shot(page, 'try-phone-first', 'Phone: the first screen after it has played');
  await page.fill('#paste', 'A-1, Frame, 1\nA-2, Bolt, none');
  await page.click('#usePaste');
  await page.locator('.own').scrollIntoViewIfNeeded();
  await shot(page, 'try-phone-error', 'Phone: a row that cannot be read is named');
  await page.evaluate(() => scrollTo(0, 0));
  await page.click('#sample');
  await page.getByRole('button', { name: 'Send for signatures' }).waitFor();
  await signBothAndCut(page, BEFORE_THE_CUT);
  await shot(page, 'try-phone-back', 'Phone: back after the power cut');
  await goOn(page);
  await page.locator('.qcard').waitFor();
  await shot(page, 'try-phone-question', 'Phone: one question to the manager');
  await toTheLetters(page);
  await shot(page, 'try-phone-letters', 'Phone: the test letters');
  await page.context().close();
}
async function inbox(browser) {
  const [, changed] = questions();
  const console_ = await fakeConsole(newWorld({ asks: [changed] }));
  const { world } = console_;
  const page = await tab(browser, { viewport: PHONE, colorScheme: 'light' });
  await page.goto(console_.inbox);
  await page.locator('.qcard').waitFor();
  await shot(page, 'inbox-1-question', 'Phone inbox: one question');
  const [answer, next] = [newGate(), newGate()]; // each state stays until its picture is taken
  world.gate = answer.gate;
  await page.locator('[data-act="split"]').click();
  await shot(page, 'inbox-2-sending', 'The answer is on its way: no button can be pressed twice');
  world.gate = next.gate;
  answer.open();
  await page.waitForFunction(() => document.querySelector('[data-act="split"]')?.textContent === 'Sent');
  await shot(page, 'inbox-3-sent', 'The answer arrived');
  world.gate = null;
  next.open();
  await page.locator('.qcard').waitFor({ state: 'detached' });
  await shot(page, 'inbox-4-empty', 'Nothing to answer');
  world.asks = questions();
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.locator('.qcard').first().waitFor();
  await page.setViewportSize({ width: 390, height: 2300 });
  await shot(page, 'inbox-all-kinds', 'Every kind of question on one page');
  await page.setViewportSize(PHONE);
  world.asks = [askedAgain()];
  await page.emulateMedia({ colorScheme: 'light' });
  await page.getByText('Changed line').waitFor();
  await shot(page, 'inbox-again', 'The whole order again: the lines that changed, as approved and now');
  await page.setViewportSize({ width: 375, height: 667 });
  await shot(page, 'inbox-again-small', 'The same on a small phone');
  await page.getByRole('button', { name: 'Do not sign' }).scrollIntoViewIfNeeded();
  await shot(
    page,
    'inbox-again-small-end',
    'The end of that card: the unchanged lines are folded above the two answers',
  );
  await page.setViewportSize(PHONE);
  await page.emulateMedia({ colorScheme: 'dark' });
  world.asks = questions();
  await page.locator('.qcard').nth(4).waitFor();
  await page.getByRole('button', { name: 'Stop every order' }).click();
  await page.getByText('Every order waits.').waitFor();
  await shot(page, 'inbox-stopped', 'Stop is on');
  world.stopped = null;
  world.offline = 'Relate is not answering. Start it with scripts/stack.sh up, then try again.';
  await page.locator('#asks.old').waitFor();
  await shot(page, 'inbox-offline', 'The console does not answer: the last questions stay, greyed, with their time');
  await page.context().close();
  await console_.close();
}
async function operator(browser) {
  const real = await realConsole();
  const page = await tab(browser, { viewport: { width: 1440, height: 900 }, colorScheme: 'light' });
  await page.goto(real.url);
  await page.locator('.card').first().waitFor();
  await shot(page, 'console-scoreboard', 'Console: the four recorded runs');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.getByRole('tab', { name: 'Trace' }).click();
  await page.locator('#trPaneA .ribbon').waitFor();
  await page.locator('#trPaneB .ribbon').waitFor();
  await shot(page, 'console-trace', "Console: two runs' lines after the restart");
  await page.getByRole('tab', { name: 'Approvals' }).click();
  await page.locator('#openAsks .bad').waitFor();
  await shot(page, 'console-offline', 'Console: Relate is off, and what to start');
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize(PHONE);
  await page.getByRole('tab', { name: 'Scoreboard' }).click();
  await shot(page, 'console-phone', 'Console on a narrow window');
  await page.context().close();
  await real.close();

  const empty = await realConsole({ recorded: false });
  const first = await tab(browser, { viewport: WIDE, colorScheme: 'light' });
  await first.goto(empty.url);
  await first.getByText('no scoreboard yet').waitFor();
  await shot(first, 'console-empty', 'Console: an empty runs folder');
  await first.context().close();
  await empty.close();

  const { asks: _none, ...live } = newWorld();
  const lines = Object.fromEntries(Array.from({ length: 161 }, (_, i) => [i + 1, i < 122 ? 'ordered' : 'not_ordered']));
  const running = await fakeConsole(
    newWorld({ ...live, live: { running: true, run: 'live-120000-test', lines, crash_line: 123, restarts: [31] } }),
  );
  const page2 = await tab(browser, { viewport: WIDE, colorScheme: 'light' });
  await page2.goto(running.url);
  await page2.getByText('122 of 161 lines ordered').waitFor();
  await page2.locator('.card').first().waitFor();
  await shot(page2, 'console-live', 'Console: a live run being followed');
  await page2.context().close();
  await running.close();
}
/** The recorded page offers its live mode only on the computer that runs the console. Playwright answers the
 * public address with the files of this folder, so nothing is read from the network. */
async function recordedPage(browser, site) {
  const page = await tab(browser, { viewport: WIDE, colorScheme: 'light' });
  const PUBLIC = 'https://tony-workbench.github.io/look-again/';
  await page.route(`${PUBLIC}**`, async (route) =>
    route.fulfill({ response: await route.fetch({ url: route.request().url().replace(PUBLIC, `${site.url}/`) }) }),
  );
  for (const [name, base, link, state] of [
    [
      'recorded-local',
      `${site.url}/`,
      'Start live mode',
      'Recorded page on this computer: it offers "Start live mode"',
    ],
    ['recorded-public', PUBLIC, '', 'The same page under the public address: no live mode'],
  ]) {
    await page.goto(`${base}demo/live.html`, { waitUntil: 'networkidle' });
    const said = await page.locator('#live-entry').textContent();
    if (link ? said !== link : /live mode/i.test(said)) throw new Error(`${name}: the link says "${said}"`);
    await shot(page, name, state);
  }
  await page.context().close();
}
/** One whole order, from the list to the last delivery, as a short film. */
async function film(browser, site) {
  const size = { width: 1280, height: 720 };
  const context = await browser.newContext({ viewport: size, recordVideo: { dir: WORK, size } });
  const page = await context.newPage();
  await page.goto(`${site.url}/demo/`);
  await loadList(page);
  await signBothAndCut(page, 4);
  await finish(page);
  await page.waitForTimeout(1500);
  await context.close();
  const raw = await page.video().path();
  const film_ = `${OUT}whole-order.mp4`;
  execFileSync('ffmpeg', [
    '-v',
    'error',
    '-y',
    '-i',
    raw,
    '-an',
    '-c:v',
    'libx264',
    '-crf',
    '30',
    '-preset',
    'slow',
    '-pix_fmt',
    'yuv420p',
    '-movflags',
    '+faststart',
    film_,
  ]);
  rmSync(raw);
  execFileSync('ffmpeg', ['-v', 'error', '-i', film_, '-frames:v', '1', '-f', 'null', '-']); // at least one whole frame decodes
}
const START = '<!-- npm run screens writes from here -->';
const END = '<!-- to here -->';
function writeTable(engine) {
  const file = `${ROOT}docs/screens.md`;
  const old = readFileSync(file, 'utf8');
  const day = new Date().toISOString().slice(0, 10);
  const table = [
    START,
    `Taken on ${day} with ${engine}, headless. Page files \`${pagesHash()}\`, commit \`${commit()}\`. ${MOTION}`,
    '',
    '| Picture | State | Size | Theme |',
    '|---|---|---|---|',
    ...rows,
    '',
    'Film: [one whole order](img/screens/whole-order.mp4), from the list to the last delivery, with the power cut and every question.',
    END,
  ].join('\n');
  writeFileSync(file, old.slice(0, old.indexOf(START)) + table + old.slice(old.indexOf(END) + END.length));
}

mkdirSync(WORK, { recursive: true });
// the last set stays beside the new one, to look at before and after a change
rmSync(`${WORK}before`, { recursive: true, force: true });
if (existsSync(OUT)) cpSync(OUT, `${WORK}before`, { recursive: true });
mkdirSync(OUT, { recursive: true });
for (const name of readdirSync(OUT)) if (!/^(live|compare)-/.test(name)) rmSync(OUT + name); // those are live-run.mjs's and compare.mjs's
const browser = await launch('chromium');
const site = await publicSite();
try {
  await publicPage(browser, site);
  await publicPhone(browser, site);
  await inbox(browser);
  await operator(browser);
  await recordedPage(browser, site);
  await film(browser, site);
  writeTable(`Chromium ${browser.version()}`);
  const files = Object.fromEntries(PAGE_FILES.map((f) => [f, sha256(f)]));
  writeFileSync(`${WORK}pages.json`, JSON.stringify({ commit: commit(), pages: pagesHash(), files }, null, 2));
} finally {
  await browser.close();
  await site.close();
}
console.log(readdirSync(OUT).join('\n'));
