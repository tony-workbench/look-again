// The manager's inbox on a phone: each open question as one card, one button per answer, and
// Stop at the top. The key arrives in the page address (?k=...), is kept for this tab only, taken out
// of the address bar, and goes with every request as a header.
import { ApiError, checked, get, nextWait, post, useKey } from './api.js';
import { priced, question, replyTo, signsAgain, signsAll, usd } from './questions.js';
import { cardHtml } from '/demo/shared/card.js';
import { $, clock, errorText, esc, newest, press } from '/demo/shared/ui.js';

const KEY = 'lookagain.inbox.key';
const INBOX = { run: 'string?', role: 'string?', asks: 'array', stopped: 'object?' };
const ASK = {
  id: 'string',
  kind: 'string',
  revision: 'string?',
  answer_by: 'string?',
  shown_at: 'string?',
  options: 'array?',
};

const LINE = {
  line: 'number',
  part: 'string?',
  supplier: 'string',
  qty: 'number',
  need: 'number',
  unit_price: 'number',
};

const el = {
  stop: /** @type {HTMLButtonElement} */ ($('#stop')),
  stopped: $('#stopped'),
  err: $('#err'),
  said: $('#said'),
  asks: $('#asks'),
  role: $('#role'),
};
const state = {
  /** @type {any[]} */ asks: [],
  /** @type {Map<string, string>} */ lines: new Map(), // the opened lists of lines, by question
  /** @type {string | null} */ run: null,
  stopped: false,
  sending: false,
  drawn: '',
  /** @type {Date | null} */ readAt: null, // the last good read
  unchanged: 0,
  failures: 0,
  timer: 0,
};
const reading = newest();

function takeKey() {
  let key = new URLSearchParams(location.search).get('k') || '';
  try {
    if (key) {
      sessionStorage.setItem(KEY, key);
      history.replaceState(null, '', location.pathname);
    } else key = sessionStorage.getItem(KEY) || '';
  } catch {
    // no storage on this phone: the key stays in the address
  }
  useKey(key);
}

/** What went wrong, on the page until the next press. @param {string} text */
const say = (text) => {
  el.err.textContent = text;
};

function quietLine() {
  if (!state.run) return 'No run yet. Start one on the live run page.';
  const count = state.asks.length;
  if (count) return count === 1 ? 'One question waits for an answer.' : `${count} questions wait for an answer.`;
  return state.stopped ? 'Nothing to answer.' : 'Nothing to answer. The run carries on by itself.';
}

/** @param {any} inbox */
function draw(inbox) {
  const now = JSON.stringify(inbox);
  state.unchanged = now === state.drawn ? state.unchanged + 1 : 0;
  const old = el.asks.classList.contains('old');
  if (now === state.drawn && !old) return; // redrawn only when something changed, so focus and a press are kept
  state.drawn = now;
  state.asks = inbox.asks;
  state.run = inbox.run;
  state.stopped = Boolean(inbox.stopped);
  el.role.textContent = inbox.role === 'director' ? "Director's inbox" : "Manager's inbox";
  el.stop.textContent = state.stopped ? 'Resume' : 'Stop every order';
  el.stop.classList.toggle('on', state.stopped);
  el.stopped.hidden = !state.stopped;
  el.stopped.textContent = state.stopped
    ? `Stopped: ${inbox.stopped.reason || 'a person pressed Stop'}. Every order waits.`
    : '';
  el.asks.classList.remove('old');
  el.asks.innerHTML = inbox.asks.map((/** @type {any} */ ask) => cardHtml(question(ask))).join('');
  for (const ask of inbox.asks.filter(signsAll)) addLines(ask);
  el.said.textContent = quietLine();
}

/** "1,000 (needs 600)" when the supplier's minimum order is above the need. @param {{ qty: number, need: number }} x */
const pieces = ({ qty, need }) =>
  qty > need ? `${qty.toLocaleString('en-US')} (needs ${need.toLocaleString('en-US')})` : qty.toLocaleString('en-US');
/** Every line a signature is about, as a table. @param {any[]} lines GET /api/asks/{id}/lines */
const linesHtml = (lines) =>
  `<table><thead><tr><th scope="col">Line</th><th scope="col">Pieces and price</th><th scope="col">Supplier</th></tr></thead><tbody>${lines
    .map(
      (x) =>
        `<tr><th scope="row">${esc(x.line)} ${esc(x.part || '')}</th><td>${esc(pieces(x))} × ${esc(usd(x.unit_price))}</td><td>${esc(x.supplier)}</td></tr>`,
    )
    .join('')}</tbody></table>`;

/** The lines that changed since the order was approved, each as approved and as it would be ordered now.
 * @param {any[]} lines */
const movedHtml = (lines) => {
  /** @param {any} o */
  const at = (o) => `<p>${esc(priced(o)).replace('USD ', 'USD&nbsp;')}<br />${esc(o.supplier)}</p>`;
  /** @param {any} x */
  const row = (x) =>
    `<tr><th scope="row">${esc(x.line)} ${esc(x.part || '')}</th><td>${at(x.approved)}</td><td>${x.now.map(at).join('') || 'Not ordered'}${(x.why || []).map((why) => `<p>${esc(why)}</p>`).join('')}</td></tr>`;
  return `<table><thead><tr><th scope="col">Changed line</th><th scope="col">Approved</th><th scope="col">Now</th></tr></thead><tbody>${lines.map(row).join('')}</tbody></table>`;
};

/** "All lines" on a signature: read when it is opened, and still open after the card is drawn again.
 * @param {any} ask */
function addLines(ask) {
  const card = [...el.asks.children].find((c) => /** @type {HTMLElement} */ (c).dataset.ask === ask.id);
  if (!card) return;
  const acts = card.querySelector('.qacts');
  if (ask.moved?.length) {
    const changed = document.createElement('div');
    changed.className = 'alllines';
    changed.innerHTML = movedHtml(ask.moved);
    card.insertBefore(changed, acts);
  }
  if (ask.unchanged === 0) return; // every line changed
  const count = ask.unchanged === 1 ? '1 line' : `${ask.unchanged} lines`;
  const again = ask.unchanged == null ? 'All lines, as first approved' : `${count} that did not change`;
  const name = signsAgain(ask) ? again : 'All lines';
  const list = document.createElement('details');
  list.className = 'alllines';
  list.innerHTML = `<summary>${name}</summary><div tabindex="0" role="region" aria-label="${name}"></div>`;
  const box = /** @type {HTMLElement} */ (list.lastElementChild);
  const known = state.lines.get(ask.id);
  if (known) {
    box.innerHTML = known;
    list.open = true;
  }
  list.addEventListener('toggle', async () => {
    if (!list.open) return state.lines.delete(ask.id);
    if (box.childElementCount) return undefined;
    box.textContent = 'Reading…';
    try {
      const answer = checked(
        await get(`/api/asks/${encodeURIComponent(ask.id)}/lines`),
        { lines: 'array' },
        'lines',
        LINE,
      );
      box.innerHTML = linesHtml(answer.lines);
      if (list.open) state.lines.set(ask.id, box.innerHTML);
    } catch (error) {
      box.textContent = errorText(error);
    }
    return undefined;
  });
  card.insertBefore(list, acts);
}

/** The console does not answer: the last questions stay, greyed, with the time they were read.
 * @param {string} why */
function drawOld(why) {
  state.unchanged = 0;
  const seen = state.readAt ? ` Last read at ${clock(state.readAt)}.` : '';
  el.said.textContent = `${why}${seen} This page keeps trying.`;
  el.asks.classList.add('old');
  for (const button of el.asks.querySelectorAll('button')) button.disabled = true;
}

/** Without the key there is nothing to keep trying: the page says what to open and stops.
 * @param {ApiError} error */
function locked(error) {
  el.asks.innerHTML = '';
  state.drawn = '';
  el.said.textContent = 'Open the link shown on the live run page; it carries the inbox key.';
  say(error.code === 'INBOX_KEY' ? '' : error.message);
}

async function poll() {
  clearTimeout(state.timer);
  const isNewest = reading();
  try {
    const inbox = checked(await get('/api/inbox'), INBOX, 'asks', ASK);
    if (!isNewest()) return; // a later read has been asked for: this answer is older
    state.failures = 0;
    state.readAt = new Date();
    if (!state.sending) draw(inbox);
  } catch (error) {
    if (!isNewest()) return;
    if (error instanceof ApiError && [401, 403].includes(error.status)) return locked(error);
    state.failures += 1;
    drawOld(errorText(error));
  }
  state.timer = window.setTimeout(poll, nextWait(state));
}

/** @param {HTMLButtonElement} button */
async function reply(button) {
  const id = button.closest('section')?.dataset.ask;
  const ask = state.asks.find((a) => a.id === id);
  if (!ask || state.sending) return;
  state.sending = true;
  say('');
  // the other answers of this question; a question on another card can still be read
  for (const other of el.asks.querySelectorAll('button')) other.disabled = true;
  const body = { ...replyTo(button.dataset.act), revision: ask.revision, shown_at: ask.shown_at };
  try {
    await press(button, () => post(`/api/asks/${encodeURIComponent(ask.id)}/answer`, body));
  } catch (error) {
    const closed = error instanceof ApiError && ['NO_OPEN_QUESTION', 'ASK_CLOSED'].includes(error.code);
    say(closed ? 'This question is already answered.' : `Not sent. ${errorText(error)}`);
  }
  state.sending = false;
  state.drawn = '';
  poll();
}

el.asks.onclick = (event) => {
  const button = /** @type {HTMLElement} */ (event.target).closest('button');
  if (button) reply(button);
};
el.stop.onclick = async () => {
  if (state.sending) return;
  say('');
  const resume = state.stopped;
  try {
    await press(
      el.stop,
      () => post(resume ? '/api/resume' : '/api/stop', { source: 'Stop button on the phone inbox' }),
      {
        done: resume ? 'Resumed' : 'Stopped',
      },
    );
  } catch (error) {
    say(`Not sent. ${errorText(error)}`);
  }
  el.stop.disabled = false;
  delete el.stop.dataset.state;
  state.drawn = '';
  poll();
};
// a phone taken out of a pocket shows the present, not the last read
document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(state.timer);
  else poll();
});

takeKey();
poll();
