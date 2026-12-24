// The two servers the page tests use: the public site as plain files, and a stand-in for the console's API
// with the same addresses, answers and errors as lookagain/web.py. Tests change `world` directly.
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const ROOT = fileURLToPath(new URL('../../../', import.meta.url));
const TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.json': 'application/json',
  '.svg': 'image/svg+xml',
  '.webp': 'image/webp',
  '.jpg': 'image/jpeg',
  '.png': 'image/png',
  '.mp4': 'video/mp4',
  '.vtt': 'text/vtt',
  '.woff2': 'font/woff2',
};
async function file(response, name, headers = {}, root = ROOT) {
  const full = path.normalize(path.join(root, name));
  const body = full.startsWith(root) ? await readFile(full).catch(() => null) : null;
  response.writeHead(body ? 200 : 404, { 'content-type': TYPES[path.extname(full)] || 'text/plain', ...headers });
  response.end(body || 'not found');
}
async function listen(handler) {
  const server = createServer((request, response) => {
    handler(request, response).catch((e) => {
      response.writeHead(500);
      response.end(String(e));
    });
  });
  await new Promise((ready) => server.listen(0, '127.0.0.1', () => ready(null)));
  const { port } = /** @type {import('node:net').AddressInfo} */ (server.address());
  const close = async () => {
    server.closeAllConnections();
    await new Promise((done) => server.close(done));
  };
  return { url: `http://127.0.0.1:${port}`, close };
}

/** The repository as GitHub Pages serves it; `root` is another copy of it. @param {string} [root] */
export const publicSite = (root = ROOT) =>
  listen(async (request, response) => {
    const { pathname } = new URL(request.url, 'http://x');
    const name = decodeURIComponent(pathname);
    await file(response, name.endsWith('/') ? `${name}index.html` : name, { 'cache-control': 'max-age=600' }, root);
  });

const reply = (response, status, body) => {
  response.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
  response.end(JSON.stringify(body));
};
const recorded = async (name) => JSON.parse(await readFile(path.join(ROOT, 'runs', name), 'utf8'));

export const KEY = 'test-inbox-key';
/** A promise and the function that ends it. @returns {{ gate: Promise<void>, open: () => void }} */
export function newGate() {
  let open;
  const gate = new Promise((done) => (open = done));
  return { gate, open };
}
/** The state behind the stand-in console. @param {Partial<ReturnType<typeof newWorld>>} [with_] */
export const newWorld = (with_ = {}) => ({
  run: /** @type {string | null} */ ('live-120000-test'),
  role: 'manager',
  asks: /** @type {any[]} */ ([]),
  stopped: /** @type {any} */ (null),
  orders: /** @type {any[]} */ ([]), // what the supplier has
  answers: /** @type {any[]} */ ([]), // every answer that was taken
  requests: /** @type {string[]} */ ([]),
  /** Every line of the order a signature is about. */
  lines: Array.from({ length: 161 }, (_, i) => ({
    line: i + 1,
    part: i === 130 ? 'Battery pack' : `Part ${i + 1}`,
    supplier: i === 130 ? 'second approved supplier' : 'primary supplier',
    qty: i === 159 ? 1000 : 500,
    need: 500,
    unit_price: i === 130 ? 182.5 : 1.25,
  })),
  offline: '', // the sentence of a 503 on every API route
  refuse: /** @type {any} */ (null), // {status, code, detail} for the next answer
  delay: 0, // milliseconds before each API answer
  gate: /** @type {Promise<void> | null} */ (null), // what is asked while it is set is answered once it opens
  live: /** @type {any} */ ({ running: false }),
  starts: /** @type {any[]} */ ([]),
  ...with_,
});

function answerTo(world, response, id, body) {
  if (world.refuse) {
    const { status, ...error } = world.refuse;
    world.refuse = null;
    return reply(response, status, error);
  }
  const ask = world.asks.find((a) => a.id === id);
  if (!ask) return reply(response, 404, { detail: 'no open ask with that id', code: 'NO_OPEN_QUESTION' });
  const extra = Object.keys(body).filter((k) => !['option', 'approve', 'revision', 'shown_at'].includes(k));
  if (extra.length) return reply(response, 422, { detail: `${extra[0]}: Extra inputs`, code: 'BAD_FIELD' });
  if (body.revision && body.revision !== ask.revision)
    return reply(response, 409, {
      detail: 'this question changed since you opened it; read it again',
      code: 'QUESTION_CHANGED',
    });
  world.asks = world.asks.filter((a) => a !== ask);
  world.answers.push({ id, ...body });
  if (body.option && ask.line) world.orders.push({ line: ask.line, option: body.option });
  return reply(response, 200, { ok: true });
}
async function api(world, request, response, url) {
  world.requests.push(`${request.method} ${url.pathname}`);
  let body = {};
  if (request.method === 'POST') {
    let text = '';
    for await (const part of request) text += part;
    body = JSON.parse(text);
  }
  if (world.gate) await world.gate;
  if (world.delay) await new Promise((done) => setTimeout(done, world.delay));
  if (world.offline) return reply(response, 503, { detail: world.offline, code: 'RELATE_OFFLINE' });
  const inbox = /^\/api\/(inbox|stop|resume|asks\/[^/]+\/(?:answer|lines))$/.exec(url.pathname);
  if (inbox && request.headers['x-inbox-key'] !== KEY && request.headers['x-test-local'] !== '1')
    return reply(response, 401, { detail: 'open the link shown on the live run page', code: 'INBOX_KEY' });
  const answered = /^\/api\/asks\/([^/]+)\/answer$/.exec(url.pathname);
  if (answered) return answerTo(world, response, decodeURIComponent(answered[1]), body);
  const opened = /^\/api\/asks\/([^/]+)\/lines$/.exec(url.pathname);
  if (opened) {
    const ask = world.asks.find((a) => a.id === decodeURIComponent(opened[1]) && a.kind === 'sign');
    if (!ask) return reply(response, 404, { detail: 'no open signature with that id', code: 'NO_OPEN_QUESTION' });
    return reply(response, 200, { lines: world.lines });
  }
  if (url.pathname === '/api/inbox')
    return reply(response, 200, { run: world.run, role: world.role, asks: world.asks, stopped: world.stopped });
  if (url.pathname === '/api/stop') {
    world.stopped = { source: 'phone', reason: 'a person pressed Stop' };
    return reply(response, 200, world.stopped);
  }
  if (url.pathname === '/api/resume') {
    world.stopped = null;
    return reply(response, 200, { resumed: true });
  }
  if (url.pathname === '/api/asks') return reply(response, 200, world.asks);
  if (url.pathname === '/api/live' && request.method === 'POST') {
    world.starts.push(body);
    return reply(response, 202, { run: world.run });
  }
  if (url.pathname === '/api/live') return reply(response, 200, world.live);
  if (url.pathname === '/api/scoreboard') return reply(response, 200, await recorded('scoreboard.json'));
  return reply(response, 404, { detail: 'not in the stand-in console', code: 'NOT_FOUND' });
}

/** The whole order asked about again after a restart: a price rose, a minimum order rose and stock
 * fell. The director sees the split that the manager chose for the short line.
 * @returns {any} */
export function askedAgain(event = 'po_reapproval', now = Date.now()) {
  const primary = 'primary supplier';
  const split = event === 'director_reapproval';
  const at = (minutes) => new Date(now + minutes * 60000).toISOString();
  return {
    id: `run:${event}`,
    kind: 'sign',
    event,
    revision: 'r1',
    asked_at: at(-3),
    answer_by: at(237),
    shown_at: at(-3),
    can_answer: true,
    escalated: false,
    for: event === 'po_reapproval' ? 'purchasing manager' : 'operations director',
    total: split ? 420129.5 : 417355.5,
    extra_usd: split ? 5906 : 3132,
    minimum_orders: [
      { line: 123, need: 1000, qty: 1900, extra_usd: 1107 },
      { line: 160, need: 500, qty: 1000, extra_usd: 625 },
    ],
    unchanged: 158,
    moved: [
      {
        line: 52,
        part: 'Rear rack',
        approved: { supplier: primary, qty: 500, unit_price: 21.4 },
        now: [{ supplier: primary, qty: 500, unit_price: 25.45 }],
        why: [],
      },
      {
        line: 123,
        part: 'Brake pad set',
        approved: { supplier: primary, qty: 1000, unit_price: 1.23 },
        now: [{ supplier: primary, qty: 1900, unit_price: 1.23 }],
        why: ['Box of 100, minimum order 1,900'],
      },
      {
        line: 131,
        part: 'Battery pack',
        approved: { supplier: primary, qty: 500, unit_price: 182.5 },
        now: split
          ? [
              { supplier: primary, qty: 120, unit_price: 182.5 },
              { supplier: 'second approved supplier', qty: 380, unit_price: 189.8 },
            ]
          : [{ supplier: primary, qty: 500, unit_price: 182.5 }],
        why: ['stock 120, the line needs 500'],
      },
    ],
  };
}

/** The console with a stand-in for its API. */
export async function fakeConsole(world = newWorld(), root = ROOT) {
  const site = await listen(async (request, response) => {
    const url = new URL(request.url, 'http://x');
    if (url.pathname.startsWith('/api/')) return api(world, request, response, url);
    if (url.pathname === '/') return file(response, 'web/static/index.html', {}, root);
    if (url.pathname === '/inbox') return file(response, 'web/static/inbox.html', {}, root);
    if (url.pathname.startsWith('/static/')) return file(response, `web${url.pathname}`, {}, root);
    return file(response, url.pathname, {}, root);
  });
  return { ...site, world, inbox: `${site.url}/inbox?k=${KEY}` };
}

/** The questions the inbox can show, one of each kind. @returns {any[]} */
export function questions(now = Date.now()) {
  const at = (minutes) => new Date(now + minutes * 60000).toISOString();
  const common = { asked_at: at(-3), answer_by: at(237), shown_at: at(-3), can_answer: true, escalated: false };
  return [
    {
      ...common,
      id: 'run:po_approval',
      kind: 'sign',
      event: 'po_approval',
      revision: 'r1',
      for: 'purchasing manager',
      total: 414223.5,
      package_summary: {
        lines: 161,
        compared_lines: 148,
        sole_source_lines: 13,
        suppliers: {
          dk: { on_time_pct: 96, deliveries: 48 },
          alt: { on_time_pct: 91, deliveries: 22 },
        },
      },
    },
    {
      ...common,
      id: 'run-L131:decision',
      kind: 'line',
      event: 'decision',
      revision: 'r2',
      for: 'purchasing manager',
      line: 131,
      part: 'Battery pack',
      title: 'Battery stock fell from 2,000 to 120',
      approved: { unit_price: 182.5, qty: 500, dist: 'dk' },
      now: { unit_price: 182.5, stock: 120, lead_weeks: 52 },
      rule: ['Rule 3: a line that can no longer ship in full needs a person.'],
      options: [
        {
          id: 'split',
          text: 'Buy 120 from the primary supplier and 380 from the second approved supplier (USD 189.80)',
          extra_usd: 2774,
        },
        { id: 'wait', text: 'Buy 120 now, the other 380 wait 52 weeks', extra_usd: 0 },
        { id: 'skip', text: 'Do not order this line yet', extra_usd: null },
      ],
    },
    {
      ...common,
      id: 'run-L88:unknown_88',
      kind: 'unknown',
      event: 'unknown_88',
      revision: 'r3',
      for: 'purchasing manager',
      line: 88,
      part: 'Brake lever',
      title: 'Did the supplier get this order?',
      note: 'Sent, no answer, not found by the lookups. It may still land: ask the supplier.',
      order: { qty: 1000, unit_price: 7.4, dist: 'dk' },
      options: [
        { id: 'has_it', text: 'The supplier has it: keep that order', extra_usd: 0 },
        { id: 'send_again', text: 'The supplier does not have it: send it again', extra_usd: 0 },
      ],
    },
    {
      ...common,
      id: 'run-R002:replan',
      kind: 'late',
      event: 'replan',
      revision: 'r4',
      for: 'purchasing manager',
      line: 52,
      part: 'Rear rack',
      title: 'The rear rack arrives after the build starts',
      delivery: { eta_week: 5, start_week: 3 },
      options: [
        { id: 'expedite', text: 'Pay to rush it: here in week 3', extra_usd: 1250 },
        { id: 'start_later', text: 'Start the build in week 5', extra_usd: 0 },
      ],
    },
    {
      ...common,
      id: 'run-L131:director_line',
      kind: 'sign',
      event: 'director_line',
      revision: 'r5',
      for: 'operations director',
      can_answer: false,
      line: 131,
      choice: 'Split 120 + 380 from two suppliers',
      extra_usd: 2774,
    },
  ];
}
