// One whole live run through the real pages, recorded: the live run page starts it, the phone inbox signs it, the
// plug is pulled, the order is looked up, the changed line is answered, and the run finishes. Afterwards the run's
// trace and the supplier's order book are read, to see that the page showed the same run and that nothing was sent
// twice. Needs the local services, no key: the stand-in answers in the model's place, and the page of notes says so.
//   scripts/stack.sh up            # with LA_PORT_OFFSET or LA_RUNS_DIR: also `. <runs>/ports.sh`
//   npm run live-run               # about three minutes; needs ffmpeg. Writes docs/img/screens/live-* and docs/screens.md
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { WAIT, launch, settled } from './browser.mjs';
import { MOTION, commit, pagesHash } from './files.mjs';
import { ROOT } from './server.mjs';

const OUT = `${ROOT}docs/img/screens/`;
const WORK = `${ROOT}tests/browser/out/`;
const VENV = path.join(ROOT, '.venv/bin/python');
const PYTHON = process.env.PYTHON || (existsSync(VENV) ? VENV : 'python3');
const RUNS = process.env.LA_RUNS_DIR || `${ROOT}runs`;
const SUPPLIER = process.env.LA_DISTRIBUTOR_URL || 'http://127.0.0.1:8701';
const CONSOLE = `http://127.0.0.1:${process.env.LA_WEB_PORT || 8700}`;
const SPEED = 2;
const READ_MS = 2500;
const rows = [];

const json = async (/** @type {string} */ url) => {
  const r = await fetch(url);
  assert.ok(r.ok, `${url}: ${r.status}`);
  return r.json();
};
const pause = (/** @type {number} */ ms) => new Promise((done) => setTimeout(done, ms));

async function startConsole() {
  assert.ok(!process.env.LA_MODEL, 'LA_MODEL is set: this recording is for the stand-in');
  const taken = await fetch(`${CONSOLE}/health`).then(
    () => true,
    () => false,
  );
  assert.ok(!taken, `something answers on ${CONSOLE} already: stop it, or set LA_WEB_PORT`);
  const child = spawn(PYTHON, ['-m', 'lookagain.web'], { cwd: ROOT, stdio: ['ignore', 'ignore', 'inherit'] });
  for (const begun = Date.now(); Date.now() - begun < WAIT;) {
    const up = await fetch(`${CONSOLE}/health`).then(
      (r) => r.ok,
      () => false,
    );
    if (up) return child;
    await pause(200);
  }
  child.kill();
  throw new Error('the console did not start');
}

/**
 * @param {import('playwright-core').Page} page @param {string} name @param {string} state
 * @param {string} [brief] an element that is there only for seconds: no waiting, and it must still be there afterwards
 */
async function shot(page, name, state, brief) {
  const { width, height } = page.viewportSize();
  await page.evaluate(() => scrollTo(0, 0)); // a press may have scrolled the page
  if (!brief) {
    await page.waitForFunction(() => [...document.images].every((i) => i.complete && i.naturalWidth));
    await settled(page); // the card of a new state has just been drawn
  }
  await page.screenshot({ path: `${OUT}${name}.jpg`, type: 'jpeg', quality: 80 });
  if (brief) assert.ok(await page.locator(brief).count(), `${name}: the state was over before the picture was taken`);
  rows.push(`| [${name}](img/screens/${name}.jpg) | ${state} | ${width} × ${height} |`);
}
/** Press the first button of the first question. @param {import('playwright-core').Page} phone */
async function answerFirst(phone) {
  const card = phone.locator('.qcard').first();
  const id = await card.getAttribute('data-ask');
  await phone.evaluate(() => scrollTo(0, 0));
  await phone.waitForTimeout(READ_MS); // long enough to be read in the film
  await card.locator('.qacts button').first().click();
  await phone.waitForFunction((x) => !document.querySelector(`[data-ask="${x}"]`), id);
  return id;
}

/** The whole run, by hand on two pages. */
async function record(live, phone) {
  // the simulated manager waits, so the person at the phone signs first
  await live.route('**/api/live', async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    return route.continue({ postData: JSON.stringify({ ...route.request().postDataJSON(), manager_delay: 25 }) });
  });
  await live.locator('#lvOptions summary').click();
  await live.locator('#lvPhone').check();
  await live.locator('#lvStart').click();
  await live.evaluate(() => scrollTo(0, 0));
  const asks = [];
  await phone.locator('.qcard').waitFor();
  await phone.locator('.alllines summary').click();
  await phone.locator('.alllines tbody tr').first().waitFor();
  await shot(phone, 'live-1-sign', 'Phone inbox: the whole order waits for a signature, with all its lines open');
  asks.push(await answerFirst(phone));
  await phone.locator('.qcard').waitFor();
  asks.push(await answerFirst(phone));
  await live.waitForFunction(() =>
    /\b[1-9]\d+<\/b> of 161 parts ordered/.test(document.querySelector('#rpBig').innerHTML),
  );
  await live.locator('#lvPlug').click();
  await live.evaluate(() => scrollTo(0, 0));
  await live.locator('#rpStatus.down').waitFor();
  await shot(live, 'live-2-down', 'Live run page: the plug was pulled right after an order went out', '#rpStatus.down');
  await live.waitForFunction(
    () => document.querySelector('#rpBig').textContent.includes('Found the original order'),
    null,
    { polling: 50 },
  );
  await shot(live, 'live-3-lookup', 'Back again: it asked the supplier and found the order it had sent');
  await phone.locator('.qcard').waitFor();
  await shot(phone, 'live-4-question', 'Phone inbox: one line changed while the computer was down');
  const changed = await answerFirst(phone);
  asks.push(changed);
  await phone.reload();
  await phone.waitForFunction(() => !document.querySelector('#said').textContent.startsWith('Reading'));
  assert.equal(
    await phone.locator(`[data-ask="${changed}"]`).count(),
    0,
    'an answered question came back after a reload',
  );
  await shot(
    phone,
    'live-5-after-reload',
    'Phone inbox opened again after the answer: that question is gone, the second signature it needs is next',
  );
  for (;;) {
    // parts that would arrive late, one question each, until the run ends
    const s = await json(`${CONSOLE}/api/live`);
    if (s.phase === 'done') break;
    if (await phone.locator('.qcard').count()) asks.push(await answerFirst(phone));
    await pause(300);
  }
  await live.locator('#rpStatus.done').waitFor();
  await shot(live, 'live-6-done', 'The run is complete: every part is in, nothing was bought twice');
  return asks;
}

/** The page's run, the trace and the supplier's book have to tell of one and the same run. */
async function compare(asks) {
  const page = await json(`${CONSOLE}/api/live`);
  const { orders } = await json(`${SUPPLIER}/admin/orders?world=${page.run}`);
  let result = null; // written a moment after the page says done
  for (const begun = Date.now(); !result && Date.now() - begun < WAIT;) {
    if (existsSync(`${RUNS}/${page.run}/result.json`))
      result = JSON.parse(readFileSync(`${RUNS}/${page.run}/result.json`, 'utf8'));
    else await pause(200);
  }
  const trace = readFileSync(`${RUNS}/${page.run}/trace.jsonl`, 'utf8')
    .trim()
    .split('\n')
    .map((x) => JSON.parse(x));
  const strangers = new Set(
    trace
      .map((t) => t.instance)
      .filter((i) => i && i !== '-' && i !== page.instance && !i.startsWith(`${page.instance}-`)),
  );
  assert.deepEqual([...strangers], [], 'the trace has records of another instance');
  assert.deepEqual(result.instances, [page.instance], 'the result names another instance than the page');
  const sent = trace.filter(
    (t) => t.kind === 'step' && t.order_id > 0 && ['submit_order', 'lookup_order'].includes(t.name),
  );
  const known = new Set(sent.map((t) => t.order_id));
  const unknown = orders.filter(
    (o) => !known.has(o.order_id) && !Object.values(page.orders).flat().includes(o.order_id),
  );
  assert.deepEqual(unknown, [], 'the supplier has an order that this run does not know');
  assert.ok(
    orders.every((o) => o.po === result.po),
    'an order under another purchase order',
  );
  const places = orders.map((o) => `${o.line}/${o.dist}`);
  assert.equal(new Set(places).size, places.length, 'an order was sent twice');
  assert.equal(new Set(orders.map((o) => o.line)).size, 161, 'a line was not ordered');
  assert.ok(
    asks.every((a) => a.startsWith(page.instance)),
    'a question of another instance was answered',
  );
  assert.equal(result.status, 'COMPLETED');
  return {
    instance: page.instance,
    orders: orders.length,
    asks: asks.length,
    crashes: page.crashes.length,
    seconds: Math.round(result.seconds),
  };
}

/** Both pages side by side, twice as fast. @param {string[]} raw */
function film(raw) {
  const fit = `setpts=PTS/${SPEED},fps=12,scale=-2:640`;
  const graph = `[0:v]${fit}[a];[1:v]${fit}[b];[a][b]hstack=inputs=2:shortest=1[v]`;
  const file = `${OUT}live-run.mp4`;
  const coded = ['-c:v', 'libx264', '-crf', '31', '-preset', 'slow', '-pix_fmt', 'yuv420p', '-movflags', '+faststart'];
  execFileSync('ffmpeg', [
    '-v',
    'error',
    '-y',
    '-i',
    raw[0],
    '-i',
    raw[1],
    '-filter_complex',
    graph,
    '-map',
    '[v]',
    '-an',
    ...coded,
    file,
  ]);
  for (const f of raw) rmSync(f);
  execFileSync('ffmpeg', ['-v', 'error', '-i', file, '-frames:v', '1', '-f', 'null', '-']); // one whole frame decodes
}

const START = '<!-- npm run live-run writes from here -->';
const END = '<!-- npm run live-run ends here -->';
/** @param {Awaited<ReturnType<typeof compare>>} seen @param {string} engine */
function writeNotes(seen, engine) {
  const file = `${ROOT}docs/screens.md`;
  const old = readFileSync(file, 'utf8');
  assert.ok(old.includes(START) && old.includes(END), 'docs/screens.md has lost its marks for the live run');
  const text = [
    START,
    `Taken on ${new Date().toISOString().slice(0, 10)} with ${engine}, headless. Page files \`${pagesHash()}\`, commit \`${commit()}\`. ${MOTION}`,
    '',
    "**A stand-in answered in the model's place**, so the pictures show the pages, the workflow and the recovery, not the work of a real model. The supplier is simulated. The workflow engine ran on the same computer, and the phone inbox was opened there in a window the size of a phone. The simulated manager was told to wait 25 seconds, so the inbox signed first.",
    '',
    '| Picture | State | Size |',
    '|---|---|---|',
    ...rows,
    '',
    `Film: [the live run and the phone inbox side by side](img/screens/live-run.mp4), ${SPEED} times as fast, without sound.`,
    '',
    `Read afterwards: the page, the run's result and every record of its trace name the same workflow instance, \`${seen.instance}\`. The supplier's order book has ${seen.orders} orders of this run for 161 lines, none of them twice. ${seen.asks} questions were answered in the inbox, the worker was killed ${seen.crashes === 1 ? 'once' : `${seen.crashes} times`}, and the run took ${seen.seconds} seconds with waits shortened.`,
    END,
  ].join('\n');
  writeFileSync(file, old.slice(0, old.indexOf(START)) + text + old.slice(old.indexOf(END) + END.length));
}

mkdirSync(WORK, { recursive: true });
const child = await startConsole();
const browser = await launch('chromium');
try {
  const wide = { width: 1280, height: 880 };
  const small = { width: 390, height: 880 };
  const watch = (size) => ({
    viewport: size,
    colorScheme: /** @type {const} */ ('light'),
    recordVideo: { dir: WORK, size },
  });
  const contexts = await Promise.all([
    browser.newContext(watch(wide)),
    browser.newContext({ ...watch(small), hasTouch: true }),
  ]);
  const [live, phone] = await Promise.all(contexts.map((c) => c.newPage()));
  await Promise.all([live.goto(`${CONSOLE}/demo/live.html?live`), phone.goto(`${CONSOLE}/inbox`)]);
  await live.locator('#lvStart').waitFor();
  const asks = await record(live, phone);
  const seen = await compare(asks);
  const raw = await Promise.all([live.video().path(), phone.video().path()]);
  await Promise.all(contexts.map((c) => c.close()));
  film(raw);
  writeNotes(seen, `Chromium ${browser.version()}`);
  console.log(JSON.stringify(seen, null, 1));
} finally {
  await browser.close();
  child.kill();
}
