// The page scripts that need no browser: reading a list, the plan, the cards, the waits, the wording.
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { test } from 'node:test';
import { cardHtml } from '../../../demo/shared/card.js';
import { clock, errorText, esc, newest, press } from '../../../demo/shared/ui.js';
import { BUILD_WEEK, LIST } from '../../../demo/try/content.js';
import { offersFor, planFor } from '../../../demo/try/offers.js';
import { fileProblem, parseList } from '../../../demo/try/parts-list.js';
import { ApiError, checked, nextWait } from '../../../web/static/api.js';
import { read } from '../../../web/static/shapes.js';
import { openQuestion, question, replyTo } from '../../../web/static/questions.js';
import { ROOT, questions } from '../tools/server.mjs';
import { stamped } from '../tools/stamp.mjs';

const FILMS = readdirSync(`${ROOT}docs/img/screens`)
  .filter((f) => f.endsWith('.mp4'))
  .map((f) => `docs/img/screens/${f}`);
const text = (file) => readFileSync(ROOT + file, 'utf8');

test('a list: header, blank rows, quoted commas, tabs, semicolons, a missing name', () => {
  const list = parseList(
    '\uFEFFpart,name,qty per unit,price\r\n\r\nA-1,"Bolt, long",24,0.04\nA-2\tNut\t24\nA-3;;1;95\n,,,\nA-4, Frame, 1.5',
  );
  assert.deepEqual(list, [
    { part: 'A-1', name: 'Bolt, long', per: 24, target: 0.04 },
    { part: 'A-2', name: 'Nut', per: 24, target: 0 },
    { part: 'A-3', name: 'A-3', per: 1, target: 95 },
    { part: 'A-4', name: 'Frame', per: 1.5, target: 0 },
  ]);
});
test('a wrong row refuses the whole list and names the row as the person sees it', () => {
  const refused = (list, says) => assert.throws(() => parseList(list), says);
  refused('', /at least one/);
  refused('A-1,Frame,1\n\nA-2,Bolt,none', /^Error: Row 3: check the part number and quantity/);
  for (const bad of ['A,x,0', 'A,x,-1', 'A,x,100001', ',x,1', 'A,x,1,2,3']) refused(bad, /^Error: Row 1: check/);
  refused('A,x,1,-5', /non-negative target price/);
  refused('A,x,1,cheap', /non-negative target price/);
});
test('a row with an empty first cell is refused with its row number, whatever separates the cells', () => {
  for (const cut of ['\t', ',', ';']) {
    const row = (...cells) => cells.join(cut);
    // without its first cell this row would read as part "Nut", 24 per unit, USD 5
    const list = [row('part', 'name', 'qty', 'price'), row('A-1', 'Bolt', 24, 5), row('', 'Nut', 'M5', 24, 5)];
    assert.throws(() => parseList(list.join('\n')), /^Error: Row 3: check the part number/, JSON.stringify(cut));
    assert.throws(() => parseList(row('', 'Nut', 24, 5)), /^Error: Row 1: check the part number/, JSON.stringify(cut));
    assert.throws(() => parseList(row(' ', 'Nut', 24)), /^Error: Row 1: check the part number/, JSON.stringify(cut));
  }
  const cells = { part: 'A-1', name: 'Bolt', per: 24, target: 0 };
  assert.deepEqual(parseList('  A-1\tBolt\t24\t\t\n\t\t\n , ,'), [cells]); // empty cells at the end, blank rows
});
test('too many rows is said before a wrong row', () => {
  const rows = (n) => Array.from({ length: n }, (_, i) => `P${i},x,1`);
  assert.equal(parseList(rows(LIST.rows).join('\n')).length, LIST.rows);
  assert.throws(() => parseList(['bad,row,none', ...rows(LIST.rows)].join('\n')), /has 1,001 rows; the most is 1,000/);
});
test('an uploaded file is named with its own reason', () => {
  assert.equal(fileProblem({ name: 'parts.CSV', size: 10 }), '');
  assert.match(fileProblem({ name: 'parts.xlsx', size: 10 }), /^parts\.xlsx: this format/);
  assert.match(fileProblem({ name: 'parts.csv', size: 3 * 1024 * 1024 }), /^parts\.csv: the file is 3\.0 MB/);
  assert.match(fileProblem({ name: 'parts.csv', size: 0 }), /empty/);
});

test('the same part always gets the same offers, and a plan covers the whole quantity', () => {
  for (let i = 0; i < 300; i++) {
    const line = { part: `P-${i}`, qty: 100 + i, target: i % 3 ? 5 + i : 0 };
    const offers = offersFor(line);
    assert.deepEqual(offers, offersFor(line));
    const plan = planFor({ qty: line.qty, offers });
    assert.equal(
      plan.reduce((a, o) => a + o.qty, 0),
      line.qty,
    );
    if (offers.some((o) => o.lead <= BUILD_WEEK)) assert.ok(plan.every((o) => o.lead <= BUILD_WEEK));
  }
});

test('text from outside never becomes markup', () => {
  assert.equal(esc(`<b a="1">'&`), '&lt;b a=&quot;1&quot;&gt;&#39;&amp;');
  const html = cardHtml({ title: '<img src=x onerror=1>', actions: [{ id: '"><script>', text: '<i>' }] });
  assert.ok(!/<img|<script|<i>/.test(html));
});
test('every thrown thing has a sentence', () => {
  assert.equal(errorText(new ApiError('the inbox key is wrong', 401)), 'the inbox key is wrong');
  assert.equal(errorText(new TypeError('Failed to fetch')), 'No answer from the network. Try again.');
  assert.equal(errorText('plain'), 'plain');
  for (const odd of [undefined, null, {}, 7, new Error('')]) assert.match(errorText(odd), /Something went wrong/);
});
test('a time names the day only when it is not today', () => {
  const now = new Date('2026-12-21T10:00:00');
  assert.equal(clock(new Date('2026-12-21T14:05:00'), now), '14:05');
  assert.match(clock(new Date('2026-12-22T09:00:00'), now), /22 Dec, 09:00$/);
  assert.equal(clock('not a time', now), '');
});
test('only the newest of two requests may draw', () => {
  const asking = newest();
  const first = asking();
  const second = asking();
  assert.deepEqual([first(), second()], [false, true]);
});
test('a pressed button says Sending, then Sent, and gets its label back when it failed', async () => {
  const button = () => {
    const attributes = {};
    return /** @type {any} */ ({
      innerHTML: 'Sign',
      dataset: {},
      disabled: false,
      attributes,
      setAttribute: (k, v) => (attributes[k] = v),
      removeAttribute: (k) => delete attributes[k],
      set textContent(t) {
        this.innerHTML = t;
      },
    });
  };
  const good = button();
  const sending = press(good, async () => 1);
  assert.deepEqual([good.innerHTML, good.disabled, good.attributes['aria-busy']], ['Sending…', true, 'true']);
  assert.equal(await sending, 1);
  assert.deepEqual([good.innerHTML, good.disabled, good.dataset.state], ['Sent', true, 'sent']);
  const bad = button();
  await assert.rejects(press(bad, () => Promise.reject(new Error('no'))));
  assert.deepEqual([bad.innerHTML, bad.disabled, bad.dataset.state], ['Sign', false, undefined]);
});

test('reads slow down: 2 seconds, 4 when nothing changes, up to 30 when nothing answers', () => {
  const wait = (unchanged, failures) => nextWait({ unchanged, failures });
  assert.deepEqual([wait(0, 0), wait(5, 0), wait(0, 1), wait(0, 3), wait(0, 20)], [2000, 4000, 4000, 16000, 30000]);
});
test('an answer without the fields the page reads is refused', () => {
  const shape = { run: 'string?', asks: 'array' };
  assert.ok(checked({ run: null, asks: [] }, shape));
  assert.throws(() => checked({ asks: {} }, shape), ApiError);
  assert.throws(() => checked(null, shape), ApiError);
  assert.throws(() => checked({ asks: [{ id: 1 }] }, shape, 'asks', { id: 'string' }), ApiError);
});
test('every answer the console page draws is checked first', () => {
  const recorded = JSON.parse(text('runs/scoreboard.json'));
  assert.equal(read.scoreboard(recorded), recorded);
  const live = { running: true, run: 'live-1', lines: { 1: 'ordered' }, asked: [], restarts: [3.2], crash_line: null };
  assert.equal(read.live(live), live);
  const good = {
    live: { running: false },
    asks: [{ id: 'a', event: 'decision', card: {} }],
    history: [{ event: 'po_approval', ask: 'a', answer: { approve: true }, lines: [], ts: 2, asked_at: 1 }],
    trace: {
      ...{ mode: 'plain', lines: {}, fate: {}, events: [], crash_t: null, before: {}, after: {} },
      ...{ reasons_after: {}, instances: [], boots: [], spans: [{ t: 0.1, kind: 'step', name: 'read_offer' }] },
    },
    repairs: { repairs: [{ name: 'lookup_order' }], noted_within_ppv: [], reconcile: null },
    brief: { en: ['One sentence.'] },
    audit: { po: 'PO-1', red_lines: [{ name: 'a', cypher: 'b' }], queries: [] },
  };
  for (const [name, answer] of Object.entries(good)) {
    assert.deepEqual(read[name](answer), answer, name);
    for (const bad of [null, 'text', {}, [{}]]) assert.throws(() => read[name](bad), ApiError, name);
  }
  assert.throws(() => read.trace({ ...good.trace, spans: [{ name: 'no time' }] }), ApiError);
  assert.throws(() => read.audit({ ...good.audit, queries: [{ name: 1 }] }), ApiError);
});
test('each kind of question becomes a card with its supplier, its time and its answers', () => {
  const [order, changed, unknown, late, second] = questions().map(question);
  assert.match(order.title, /The whole order, USD 414,223\.50/);
  assert.equal(order.facts[3][0], 'primary supplier, 48 deliveries');
  assert.equal(changed.facts[0][0], 'Approved · primary supplier');
  assert.deepEqual(
    changed.actions.map((a) => [a.id, a.quiet]),
    [
      ['split', false],
      ['wait', false],
      ['skip', true],
    ],
  );
  assert.match(changed.actions[0].small, /USD 2,774 more than approved/);
  assert.equal(unknown.facts[0][1], '1000 × USD 7.40');
  assert.deepEqual(
    late.facts.map((f) => f[1]),
    ['week 5', 'week 3'],
  );
  assert.deepEqual(
    [second.title, second.facts],
    ['Split 120 + 380 from two suppliers', [['More than approved', 'USD 2,774']]],
  );
  assert.deepEqual(second.actions, []); // it waits for the other role
  for (const q of [order, changed, unknown, late]) assert.match(cardHtml(q), /Answer by <time/);
});
test('a signature says which lines are ordered in more pieces than needed, and what that costs', () => {
  const [order] = questions();
  const row = (line) => ({ line, need: 600, qty: 1000, extra_usd: 26 });
  assert.deepEqual(question({ ...order, minimum_orders: [row(12)] }).facts.at(-1), [
    'Line 12, minimum order',
    '1,000 pieces, needs 600, USD 26 more',
  ]);
  const many = { minimum_orders: [1, 2, 3, 4].map(row) };
  const said = ['Minimum order above the need, 4 lines', 'USD 104 more'];
  assert.deepEqual(question({ ...order, ...many }).facts.at(-1), said);
  assert.deepEqual(openQuestion({ id: 'a', event: 'po_approval', card: { total: 5, ...many } }).facts, [
    ['Total', 'USD 5'],
    said,
  ]);
});
test('the whole order again: the console names each changed line, and a minimum order is said once', () => {
  const moved = [
    {
      line: 12,
      approved: { dist: 'dk', qty: 600, unit_price: 1.5 },
      now: [{ dist: 'dk', qty: 1000, unit_price: 2 }],
      why: ['Reel, minimum order 1,000'],
    },
    { line: 13, approved: { dist: 'alt', qty: 5, unit_price: 1 }, now: [], why: [] },
  ];
  const minimum_orders = [12, 14].map((line) => ({ line, need: 600, qty: 1000, extra_usd: 26 }));
  const card = { total: 50, extra_usd: 9, moved, minimum_orders };
  const kept = ['Line 14, minimum order', '1,000 pieces, needs 600, USD 26 more'];
  assert.deepEqual(openQuestion({ id: 'a', event: 'po_reapproval', card }).facts, [
    ['Total', 'USD 50'],
    ['More than approved', 'USD 9'],
    [
      'Line 12 changed',
      '600 × USD 1.50, primary supplier → 1,000 × USD 2, primary supplier · Reel, minimum order 1,000',
    ],
    ['Line 13 changed', '5 × USD 1, second approved supplier → not ordered'],
    kept,
  ]);
  assert.deepEqual(question({ id: 'a', kind: 'sign', event: 'po_reapproval', ...card }).facts, [
    kept,
    ['More than approved', 'USD 9'],
  ]);
  const cheaper = question({ id: 'a', kind: 'sign', event: 'po_reapproval', moved: [], extra_usd: -9 });
  assert.deepEqual(cheaper.facts, [['Less than approved', 'USD 9']]);
});
test('the console offers an answer for every kind of open question', () => {
  for (const event of ['po_approval', 'director_approval', 'director_line', 'po_reapproval'])
    assert.deepEqual(
      openQuestion({ id: 'a', event, card: {} }).actions.map((a) => a.id),
      ['sign', 'refuse'],
    );
  assert.deepEqual(
    [replyTo('sign'), replyTo('refuse'), replyTo('split')],
    [{ approve: true }, { approve: false }, { option: 'split' }],
  );
});

test('the hashes in demo/index.html are those of the files (npm run stamp writes them)', () => {
  const { page, style } = stamped();
  assert.ok(page === text('demo/index.html') && style === text('demo/style.css'), 'run npm run stamp');
});
test(
  'a whole frame of each film decodes',
  { skip: spawnSync('ffmpeg', ['-version']).error ? 'no ffmpeg' : false },
  () => {
    assert.ok(FILMS.length >= 2);
    for (const film of ['video/look-again-recovery.mp4', ...FILMS]) {
      const out = spawnSync('ffmpeg', ['-v', 'error', '-i', ROOT + film, '-frames:v', '1', '-f', 'framemd5', '-']);
      assert.equal(out.stderr.toString(), '', film);
      assert.match(out.stdout.toString(), /^0,.*[0-9a-f]{32}$/m, `${film}: no frame came out`);
    }
  },
);
test('the three pages say what is simulated in the same words', () => {
  for (const page of ['demo/index.html', 'web/static/index.html', 'web/static/inbox.html'])
    assert.ok(text(page).includes('Suppliers, prices and stock are simulated.'), page);
});
test('colours come from the one token file', () => {
  for (const sheet of ['web/static/style.css', 'web/static/inbox.css', 'demo/shared/card.css'])
    assert.doesNotMatch(text(sheet), /#[0-9a-f]{3,8}\b(?=\s*[;,)])|rgba?\(/i, sheet);
  for (const sheet of ['demo/style.css', 'demo/try.css', 'demo/hero.css', 'demo/recovery.css'])
    for (const rule of text(sheet).split('\n'))
      if (/:[^;{}]*(#[0-9a-f]{3,8}\b|rgba?\()/i.test(rule))
        assert.match(rule, /one-off|--txt:/, `${sheet}: ${rule.slice(0, 120)}`);
});
/** @param {string} css @returns {Record<string, string>} */
const tokens = (css) => Object.fromEntries([...css.matchAll(/--([\w-]+): (#[0-9a-f]{6});/g)].map((m) => [m[1], m[2]]));
const light = (hex) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const linear = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
};
const contrast = (a, b) => {
  const [low, high] = [light(a), light(b)].sort((x, y) => x - y);
  return (high + 0.05) / (low + 0.05);
};
test('every colour that carries words can be read, in the light and in the dark theme', () => {
  const css = text('demo/shared/tokens.css');
  const [day, night] = [tokens(css.split('@media')[0]), tokens(css.split('@media')[1])];
  const pairs = [
    ...['txt', 'mut', 'ok', 'bad', 'warntxt', 'lookup'].flatMap((c) => [
      [c, 'panel'],
      [c, 'bg'],
    ]),
    ...[
      ['txt', 'panel2'],
      ['mut', 'panel2'],
      ['onacc', 'acc'],
      ['on', 'ok'],
      ['onoff', 'off'],
      ['txt', 'hover'],
    ],
  ];
  for (const [theme, set] of Object.entries({ light: day, dark: { ...day, ...night } }))
    for (const [ink, ground] of pairs) {
      const ratio = contrast(set[ink], set[ground]);
      assert.ok(ratio >= 4.5, `${theme}: --${ink} on --${ground} is ${ratio.toFixed(2)}`);
    }
});
test('the film page, its captions and the film come from one recording', () => {
  const film = JSON.parse(text('video/film.json'));
  const page = JSON.parse(text('demo/data/film.json'));
  assert.deepEqual([page.seconds, page.page_version, page.chapters], [film.seconds, film.page_version, film.chapters]);
  const spoken = JSON.parse(text('video/narration.json')).map((line) => line.say);
  assert.deepEqual(
    film.scenes.map((s) => s.say),
    spoken,
  );
  assert.deepEqual(
    text('demo/recovery.vtt')
      .split('\n')
      .filter((l) => spoken.includes(l)),
    spoken,
  );
  assert.equal(
    createHash('sha256')
      .update(readFileSync(`${ROOT}video/look-again-recovery.mp4`))
      .digest('hex'),
    film.film_sha256,
  );
  assert.ok(film.seconds < 180 && spoken.every((say) => say.split(/\s+/).length <= 28));
  assert.deepEqual(JSON.parse(text('video/film-check.json')).problems, []);
});
