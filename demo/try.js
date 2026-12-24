// Look Again in the browser: order a parts list from simulated suppliers, sign it, place the orders,
// pull the plug halfway, and watch it pick up where it stopped without ordering anything twice.
// This file draws the page and passes on presses. The order itself is in try/order.js, the saved
// records in try/journal.js, the names and limits in try/content.js.
import { cardHtml } from './shared/card.js';
import { $, errorText, esc } from './shared/ui.js';
import {
  BUILD_WEEK,
  DELIVERY_LEGEND,
  DIRECTOR_OVER,
  NOT_SAVED,
  ORDER_LEGEND,
  RESUME_MS,
  SAMPLE,
  STAGES,
  SUPPLIERS,
  UNITS,
  supplierName,
} from './try/content.js';
import { num, usd } from './try/format.js';
import { S, save, stockNow, storage } from './try/journal.js';
import { closeUp, drawBike, paintBike } from './try/bike.js';
import { drawLetters, loadLetters } from './try/letters.js';
import * as order from './try/order.js';
import { parseList, readFile } from './try/parts-list.js';

/** @typedef {import('./try/journal.js').Line} Line */
/** @typedef {{ text: string, press: (() => void) | null, look?: string }} Button a button; without `press` it is only shown */

// Links to scenes of the recorded walkthrough (demo/#crash) moved with it.
if (location.hash.length > 1) location.replace(`walkthrough.html${location.hash}`);

const NAMES = /** @type {const} */ ([
  'main',
  'stages',
  'restart',
  'scene',
  'sample',
  'ownList',
  'again',
  'stageBody',
  'bike',
  'grid',
  'pickLine',
  'pick',
  'legend',
  'detailBelow',
  'status',
  'title',
  'big',
  'card',
  'act',
  'detail',
  'log',
  'off',
  'notice',
  'otherTab',
]);
const el = /** @type {Record<(typeof NAMES)[number], HTMLElement>} */ (
  Object.fromEntries(NAMES.map((id) => [id, $(`#${id}`)]))
);
const BIKE_MS = 1500; // the longest a page waits for the bike's pictures
const bikeReady = () =>
  Promise.race([drawBike(el.bike), new Promise((done) => setTimeout(done, BIKE_MS))]).catch(() => {}); // render() hides it
const view = { picked: 0, used: false, buttons: '', at: '', squares: '', typing: false }; // the line whose offers are open; whether the action area was filled; what is in it; what was drawn last; the squares that are there

// ---------- the squares and the steps ----------
/** Text is set only when it changes, so a screen reader hears each message once. @param {HTMLElement} place @param {string} html */
function put(place, html) {
  if (place.dataset.html === html) return;
  place.dataset.html = html;
  place.innerHTML = html;
}
/** @param {Line} line */
function look(line) {
  if (S.ask?.line === line.n) return 'ask';
  if (S.stage !== 'deliver') return line.status;
  if (order.arrives(line) <= S.week) return 'in';
  return order.arrives(line) > BUILD_WEEK ? 'late' : 'ordered';
}
function paintGrid() {
  // the squares are made once and then only change their look, so a press during the ordering is never lost
  const names = S.lines.map((l) => `Line ${l.n}: ${l.name}`);
  if (view.squares !== names.join('\n')) {
    view.squares = names.join('\n');
    el.grid.innerHTML = S.lines
      .map((l, i) => `<button data-n="${l.n}" title="${esc(names[i])}" aria-label="${esc(names[i])}"></button>`)
      .join('');
  }
  for (const [i, line] of S.lines.entries()) {
    const now = `cell ${look(line)}${line.n === view.picked ? ' sel' : ''}`;
    if (el.grid.children[i].className !== now) el.grid.children[i].className = now;
  }
  if (S.sample) paintBike(el.bike, S.lines, isDone, S.lines[(S.ask?.line ?? 0) - 1]);
}
/** On the bike: ordered, and later delivered. @param {Line} line */
const isDone = (line) =>
  S.stage === 'deliver' && S.week ? order.arrives(line) <= S.week : line.status === 'ordered' || S.stage === 'deliver';
/** @param {number} n */
const cell = (n) => $(`.cell[data-n="${n}"]`, el.grid);
/** The list of lines for a finger. It is filled once for each parts list, because filling it closes it. */
function paintPick() {
  const list = /** @type {HTMLSelectElement} */ (el.pick);
  el.pickLine.hidden = !S.lines.length;
  if (list.options.length !== S.lines.length + 1) {
    list.replaceChildren(
      new Option('Choose', '0'),
      ...S.lines.map((l) => new Option(`Line ${l.n}: ${l.name}`, String(l.n))),
    );
  }
  list.value = String(view.picked);
}
function paintLegend() {
  const shown = new Set(S.lines.map(look));
  const names = (S.stage === 'deliver' ? DELIVERY_LEGEND : ORDER_LEGEND).filter(([look]) => shown.has(look));
  const squares = names.map(([look, text]) => `<span><i class="cell ${look}"></i>${text}</span>`).join('');
  const html = S.stage === 'parts' ? '' : `${squares}<span class="tip">Press a square to see its offers</span>`;
  put(el.legend, html);
}
function paintSteps() {
  const now = S.stage === 'letters' ? 'deliver' : S.stage;
  const at = STAGES.findIndex(([name]) => name === now);
  el.stages.innerHTML = STAGES.map(
    ([, text], i) =>
      `<li class="${i < at ? 'done' : i === at ? 'now' : ''}"${i === at ? ' aria-current="step"' : ''}>${text}</li>`,
  ).join('');
}
function paintLog() {
  const newest = S.log.slice(-60).reverse();
  el.log.innerHTML = newest.map((x) => `<li class="${esc(x.kind)}">${esc(x.text)}</li>`).join('');
}

// ---------- the side: one message, one action ----------
/** @param {string} status @param {string} look @param {string} title @param {string} big */
function say(status, look, title, big) {
  put(el.status, status);
  el.status.className = `status ${look}`;
  put(el.title, title);
  el.big.innerHTML = big;
}
/** @param {HTMLElement} place @param {Button[]} list */
function addButtons(place, list) {
  for (const { text, press, look } of list) {
    const button = document.createElement('button');
    button.textContent = text;
    if (look) button.className = look;
    if (press) button.onclick = press;
    else button.disabled = true;
    place.appendChild(button);
  }
}
/** The side is redrawn after every order; the buttons stay in place unless they changed, so a press is never lost.
 * @param {Button[]} list @param {string} [hint] */
function act(list, hint = '') {
  view.used = true;
  const now = JSON.stringify([list.map((b) => [b.text, !!b.press, b.look]), hint]);
  if (view.buttons === now) return;
  view.buttons = now;
  el.act.innerHTML = '';
  addButtons(el.act, list);
  if (hint) el.act.insertAdjacentHTML('beforeend', `<p class="hint">${esc(hint)}</p>`);
}
function side() {
  view.used = false;
  const before = document.activeElement;
  const typing =
    view.typing || before === el.title || el.act.contains(before) || el.card.contains(before) || before === el.sample;
  drawSide();
  if (!typing || S.stage === 'parts') return;
  view.typing = false;
  // The pressed button is gone: the keyboard goes to the next marked button, else to the message. Never by itself to
  // the plug or to an answer, so a key held down cuts no power and answers nothing.
  const now = document.activeElement;
  const next = /** @type {HTMLElement} */ (document.querySelector('#act button.primary:not(:disabled)')) || el.title;
  if ((now === document.body || now === el.title || now === el.sample) && now !== next)
    next.focus({ preventScroll: true });
}
/** A supplier was asked and a question came up at once: first what happened, then, after "Go on", the question. */
const askNow = () => S.ask && !(resting && S.recoverShown);
function drawSide() {
  if (elsewhere) {
    put(el.card, '');
    el.act.innerHTML = view.buttons = '';
    return say('', '', 'This order is open in another tab', 'Go on there, or close that tab and it goes on here.');
  }
  if (S.stage !== 'order' || askNow() || !S.recoverShown) put(el.card, '');
  SIDES[S.stage]();
  el.notice.textContent = storage.failed ? NOT_SAVED : '';
  if (view.used) return;
  el.act.innerHTML = '';
  view.buttons = '';
}
const SIDES = {
  parts: () => say('Parts', '', '', ''), // the first screen has its own words
  offers() {
    const all = S.lines.length;
    const read = S.lines.filter((l) => l.offers).length;
    const count = `<b>${read}</b> of ${all} lines · ${SUPPLIERS.length} suppliers`;
    if (read < all) return say('', '', 'Reading supplier offers', count);
    const splits = S.lines.filter((l) => l.plan.length > 1).length;
    const split = splits ? ` · ${splits} line${splits === 1 ? '' : 's'} split between suppliers` : '';
    say('', '', 'Best offer picked for every line', `${count}<br><b>${usd(order.total())}</b>${split}`);
    act([{ text: 'Send for signatures', press: order.askForSignatures, look: 'primary' }]);
  },
  approve() {
    const director = order.needsDirector();
    const why = director ? `<br>over ${usd(DIRECTOR_OVER)}: the director signs too` : '';
    say('', '', 'Sign the whole order', `<b>${S.lines.length}</b> lines · <b>${usd(order.total())}</b>${why}`);
    const { manager, director: second } = S.signed;
    /** @type {Button[]} */
    const list = [
      manager
        ? { text: '✓ Purchasing manager signed', press: null }
        : { text: 'Sign as purchasing manager', press: () => order.sign('manager'), look: 'primary' },
    ];
    if (director && second) list.push({ text: '✓ Director signed', press: null });
    else if (director)
      list.push({
        text: 'Sign as operations director',
        press: manager ? () => order.sign('director') : null,
        look: manager ? 'primary' : '',
      });
    act(list);
  },
  order() {
    const all = S.lines.length;
    const done = order.ordered();
    const bar = `<span class="bar"><i style="width:${((100 * done) / all).toFixed(1)}%"></i></span>`;
    if (askNow())
      say(
        'Waiting for you',
        'warn',
        'One question',
        `Only line ${S.ask.line} waits. ${done} of ${all} lines ordered.${bar}`,
      );
    else if (S.recoverShown)
      say(
        'Back where it stopped',
        'done',
        S.twin.length ? 'It asked. Nothing is bought twice.' : 'Nothing was out. It just goes on.',
        `<b>${done}</b> of ${all} lines ordered${bar}`,
      );
    else say('', '', 'Ordering line by line', `<b>${done}</b> of ${all} lines ordered${bar}`);
    if (askNow()) return question();
    if (S.recoverShown) put(el.card, thread() + twoWays());
    if (storage.failed)
      return act(
        [{ text: 'Pull the plug', press: null, look: 'plug' }],
        'Off while this browser cannot save the order.',
      );
    if (resting) return act([{ text: 'Go on ordering', press: goOn, look: 'primary' }]);
    const armed = order.control.plug;
    act(
      [
        {
          text: armed ? 'Cutting the power at the next order…' : S.crashes ? 'Pull the plug again' : 'Pull the plug',
          press: armed ? null : pullPlug,
          look: 'plug',
        },
      ],
      S.crashes
        ? ''
        : 'Cuts the power right after an order goes out, before its answer comes back. Closing the tab works too.',
    );
  },
  letters() {
    say('', '', 'A clear yes goes through.<br>A question becomes one card.', '');
    act([{ text: 'On to the deliveries', press: order.lettersRead, look: 'primary' }]);
  },
  deliver() {
    if (S.ask) {
      say('Waiting for you', 'warn', 'A part will be late', `Production starts in week ${BUILD_WEEK}.`);
      return question();
    }
    const week = order.buildWeek();
    if (S.week >= week) return finished();
    say(
      '',
      '',
      S.week ? `Week ${S.week}` : 'Every line ordered',
      `<b>${order.delivered()}</b> of ${S.lines.length} lines delivered<br>production starts in week <b>${week}</b>`,
    );
    act([{ text: S.week ? 'Next week' : 'Start the deliveries', press: order.nextWeek, look: 'primary' }]);
  },
};
let resting = 0; // after a restart: the timer until the ordering goes on
function goOn() {
  clearTimeout(resting);
  resting = 0;
  S.recoverShown = false;
  if (S.stage !== 'order') return; // started over meanwhile
  if (!S.ask) order.work();
  side();
}
function pullPlug() {
  order.control.plug = true;
  side();
}
/** What went on around the power cut, in the words of the first screen. Only when a supplier had the order. */
function thread() {
  if (!S.twin.length) return '';
  const line = S.lines[S.twin[0].line - 1];
  return `<div class="thread"><p class="say">Order ${num(line.qty)} × ${esc(line.name)}</p><p class="cut">Power cut. No reply.</p>
    <p class="say ask">Did you already get my order?</p><p class="say yes">Yes. We have it.</p></div>`;
}
/** The same restart without the journal: every order that was out when the power went is sent again. */
function twoWays() {
  if (!S.twin.length) return '';
  const twice = S.twin.reduce((a, x) => a + x.usd, 0);
  const lines = S.twin.map((x) => x.line).join(', ');
  return `<div class="twin" role="group" aria-label="The same restart, two ways"><div class="ghost"><em>A plain restart</em><b>${usd(twice)}</b><small>line ${lines} sent again, paid twice</small></div>
    <div class="ours"><em>Look Again</em><b>$0</b><small>asked the supplier first</small></div></div>`;
}
function finished() {
  /** @param {number} n @param {string} one @param {string} many */
  const count = (n, one, many) => `<b>${n}</b> ${n === 1 ? one : many}`;
  const saved = `<li><b class="zero">${usd(S.saved)}</b> not paid twice</li>`;
  say(
    'Clear to build',
    'done',
    `${num(S.units)} of ${num(S.units)} units can be built`,
    `production starts in week <b>${order.buildWeek()}</b> · ${usd(order.spent())} spent`,
  );
  const facts = `<ul class="facts"><li><b class="zero">${order.sentTwice()}</b> orders sent twice</li>
    <li>${count(S.crashes, 'power cut', 'power cuts')} · ${count(S.lookups, 'order', 'orders')} looked up instead of sent again</li>
    <li>${count(S.asked, 'question', 'questions')} answered by the manager</li>${S.saved ? saved : ''}</ul>`;
  put(el.card, facts);
  act([{ text: 'Order another list', press: order.startOver, look: 'primary' }]);
  if (!$('a', el.act)) el.act.insertAdjacentHTML('beforeend', '<a href="live.html#workflow">Look under the hood</a>');
}

// ---------- the manager's question ----------
/** @param {string} name */
const owned = (name) => (name.endsWith('s') ? `${name}'` : `${name}'s`);
/** @type {Record<import('./try/journal.js').Ask['kind'], (a: import('./try/journal.js').Ask) => import('./shared/card.js').Question>} */
const QUESTIONS = {
  stock: (a) => ({
    title: `${supplierName(a.sup)} has only ${num(a.have)} left`,
    facts: [
      ['Needed', num(a.have + a.rest)],
      ['Left', num(a.have)],
    ],
    rules: ['The stock moved while it was down.'],
    actions: [
      ...(a.other
        ? [{ id: 'split', text: `Split: ${num(a.rest)} from ${supplierName(a.other.sup)} at ${usd(a.other.price)}` }]
        : []),
      { id: 'wait', text: `Wait for ${owned(supplierName(a.sup))} backorder`, quiet: true },
    ],
  }),
  price: (a) => ({
    title: `${supplierName(a.sup)} confirmed a higher price`,
    facts: [
      ['Signed', `${usd(a.approved)} × ${num(a.qty)}`],
      ['Confirmed', usd(a.confirmed)],
    ],
    rules: ['Nothing above what was signed is paid without you.'],
    actions: [
      { id: 'hold', text: `Bill the signed ${usd(a.approved)}` },
      { id: 'accept', text: `Pay ${usd(a.confirmed)} (+${usd((a.confirmed - a.approved) * a.qty)})`, quiet: true },
    ],
  }),
  late: (a) => ({
    title: `It arrives in week ${a.lead}`,
    facts: [
      ['Supplier', supplierName(a.sup)],
      ['Build starts', `week ${BUILD_WEEK}`],
    ],
    actions: [
      { id: 'rush', text: `Rush it for ${usd(a.fee)}` },
      { id: 'wait', text: `Start production in week ${a.lead}`, quiet: true },
    ],
  }),
};
function question() {
  const line = S.lines.find((l) => l.n === S.ask.line);
  const html = `<div class="phone">${S.sample ? closeUp(line) : ''}${cardHtml({ head: line.name, line: line.n, ...QUESTIONS[S.ask.kind](S.ask) })}</div>`;
  put(el.card, html);
}

// ---------- one line's offers ----------
/** Beside the squares on a wide screen, right under them on a phone, where the side sits above.
 * @param {number} n */
function detail(n) {
  const line = S.lines.find((l) => l.n === n);
  if (!line) return;
  const narrow = matchMedia('(max-width:900px)').matches;
  const place = narrow ? el.detailBelow : el.detail;
  el.detail.innerHTML = el.detailBelow.innerHTML = '';
  el.grid.querySelector('.sel')?.classList.remove('sel');
  view.picked = n;
  paintPick();
  cell(n)?.classList.add('sel');
  const rows = (line.offers || []).map((o) => {
    const mine = line.plan.filter((p) => p.sup === o.sup);
    const pieces = mine.reduce((a, p) => a + p.qty, 0);
    return `<tr class="${pieces ? 'pick' : ''}"><td>${supplierName(o.sup)}</td><td>${usd(o.price)}</td><td>${num(stockNow(line, o.sup))}</td><td>${o.lead ? `${o.lead} wk` : 'now'}</td><td>${pieces ? num(pieces) : ''}</td></tr>`;
  });
  const heads = ['Supplier', 'Price', 'Stock', 'Lead', 'Buy'].map((h) => `<th scope="col">${h}</th>`).join('');
  place.innerHTML = `<div class="dt"><b>Line ${line.n} · ${esc(line.name)}</b><small>${esc(line.part)} · ${num(line.qty)} needed</small>
    ${rows.length ? `<table><thead><tr>${heads}</tr></thead><tbody>${rows.join('')}</tbody></table>` : '<small>Offers not read yet.</small>'}
    <div class="step"><button data-step="-1"${n === 1 ? ' disabled' : ''}>Previous line</button><button data-step="1"${n === S.lines.length ? ' disabled' : ''}>Next line</button><button data-step="0">Close</button></div></div>`;
  if (narrow)
    place.scrollIntoView({
      block: 'nearest',
      behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth',
    });
}
function closeDetail() {
  el.detail.innerHTML = el.detailBelow.innerHTML = '';
  el.grid.querySelector('.sel')?.classList.remove('sel');
  view.picked = 0;
  paintPick();
}
/** @param {MouseEvent} event */
function step(event) {
  const pressed = /** @type {HTMLElement} */ (event.target).closest('button');
  const by = Number(pressed?.dataset.step ?? NaN);
  const from = view.picked;
  if (by === 0) {
    closeDetail();
    cell(from)?.focus();
  }
  if (!by) return;
  detail(from + by);
  /** @type {HTMLElement} */ (document.querySelector(`[data-step="${by}"]:not(:disabled)`))?.focus({
    preventScroll: true,
  });
}

// ---------- step 1: the list ----------
const OTHER_TAB = new Error('An order is open in another tab. Go on there, or close that tab first.');
/** Beside the button that was pressed, and only for as long as it is true. @param {HTMLElement} place */
function sayOtherTab(place) {
  place.textContent = OTHER_TAB.message;
  navigator.locks.request('lookagain.order', { mode: 'shared' }, () => {
    if (place.textContent === OTHER_TAB.message) place.textContent = '';
  });
}
const LOADER = `<div class="load">
  <h2>Order your own list</h2>
  <label class="units">Units to build <input id="units" required type="number" inputmode="numeric" min="1" max="${UNITS.most}"></label>
  <div class="own"><label for="paste"><b>Paste your parts</b></label><small id="format">one part per line: part number, name, quantity per unit, target price (optional)</small>
    <p id="listError" role="alert"></p>
    <textarea id="paste" rows="6" aria-describedby="format listError" placeholder="EB1-FRM-001, Frame, 1, 95&#10;EB1-BLT-M5, Bolt M5x12, 24, 0.04"></textarea>
    <span class="row"><input type="file" aria-label="Upload a parts list" id="file" accept=".csv,.tsv,.txt"><button id="usePaste">Use this list</button></span></div>
</div>`;
async function sampleList() {
  const response = await fetch(SAMPLE.file);
  const board = await response.json();
  return board.lines.map((/** @type {any} */ l) => ({
    part: l.mpn,
    name: l.name,
    per: l.qty / SAMPLE.units,
    target: l.approved_price,
    kind: l.kind,
  }));
}
function drawLoader() {
  if (S.stage !== 'parts') {
    el.stageBody.innerHTML = '';
    if (S.stage === 'letters' && !elsewhere) drawLetters(el.stageBody).catch(order.lettersRead); // no letters to show: go on
    return;
  }
  el.stageBody.innerHTML = LOADER;
  const units = /** @type {HTMLInputElement} */ ($('#units'));
  const paste = /** @type {HTMLTextAreaElement} */ ($('#paste'));
  const upload = /** @type {HTMLInputElement} */ ($('#file'));
  const sample = /** @type {HTMLButtonElement} */ (el.sample);
  const use = /** @type {HTMLButtonElement} */ ($('#usePaste'));
  const error = $('#listError');
  units.value = String(S.units);
  sample.disabled = false;
  /** @param {string} text */
  const wrong = (text) => {
    error.textContent = text;
    paste.classList.toggle('err', !!text);
    paste.setAttribute('aria-invalid', String(!!text));
  };
  /** Nothing can be pressed twice while a list loads. @param {() => Promise<void>} work
   * @param {HTMLElement} place where another tab's order is mentioned */
  const busy = async (work, place = error) => {
    const all = [units, paste, upload, sample, use];
    const pressed = /** @type {HTMLElement} */ (document.activeElement);
    for (const x of all) x.disabled = true;
    el.otherTab.textContent = '';
    try {
      await work();
    } catch (e) {
      if (e === OTHER_TAB) sayOtherTab(place);
      else wrong(errorText(e));
    }
    for (const x of all) x.disabled = false;
    if (S.stage === 'parts' && document.activeElement === document.body) pressed.focus({ preventScroll: true });
  };
  sample.onclick = (event) => {
    if (!units.reportValidity()) return;
    view.typing = event.detail === 0; // pressed with a key: the keyboard goes along
    busy(async () => {
      const [list] = await Promise.all([sampleList(), bikeReady()]).catch(() => {
        throw new Error('The sample could not be loaded. Try again, or paste your list.');
      });
      if (!(await takeOrder())) throw OTHER_TAB;
      if (sample.checkVisibility()) order.startOrder(list, units.valueAsNumber, true);
    }, el.otherTab);
  };
  upload.onchange = () => {
    const file = upload.files[0];
    if (!file) return;
    busy(async () => {
      try {
        paste.value = await readFile(file);
        wrong('');
      } finally {
        upload.value = ''; // the same file can be picked again
      }
    });
  };
  use.onclick = (event) => {
    if (!units.reportValidity()) return;
    view.typing = event.detail === 0;
    busy(async () => {
      try {
        const list = parseList(paste.value);
        if (!(await takeOrder())) throw OTHER_TAB;
        order.startOrder(list, units.valueAsNumber);
      } catch (e) {
        if (e !== OTHER_TAB) {
          paste.disabled = false;
          paste.focus();
        }
        throw e;
      }
    });
  };
}

// ---------- start: carry on from wherever it was ----------
function render() {
  const at = [S.stage, S.ask?.line, S.week].join();
  if (S.stage === 'parts' && letGo) letGo = void letGo(); // the order is over: another tab may start one
  if (view.at !== at) scrollTo(0, 0); // on a phone the new message is above
  view.at = at;
  closeDetail();
  el.main.dataset.stage = S.stage;
  if (S.sample && S.stage === 'order') loadLetters().catch(() => {}); // there when the last line is ordered
  el.restart.hidden = S.stage === 'parts' || elsewhere;
  el.bike.hidden = !S.sample || S.stage === 'parts' || S.stage === 'letters';
  if (!el.bike.hidden && !el.bike.firstChild)
    drawBike(el.bike)
      .then(paintGrid)
      .catch(() => (el.bike.hidden = true)); // the squares show the same
  paintSteps();
  drawLoader();
  paintGrid();
  paintLegend();
  paintPick();
  side();
  paintLog();
  document.documentElement.classList.remove('waiting');
}
const DARK_MS = 1700;
Object.assign(order.page, {
  render,
  progress() {
    paintGrid();
    paintLegend();
    side();
    paintLog();
  },
  powerOff() {
    el.off.hidden = false;
    setTimeout(() => location.reload(), DARK_MS);
  },
});
$('.skip').onclick = (event) => {
  event.preventDefault(); // no #main in the address: a hash opens the walkthrough
  el.main.focus();
};
el.again.onclick = () => {
  el.scene.classList.remove('play');
  void el.scene.offsetWidth; // the browser has to see the class gone before it can start again
  el.scene.classList.add('play');
};
addEventListener('keydown', (event) => {
  const held = event.repeat && event.key === 'Enter';
  if (held && /** @type {HTMLElement} */ (event.target).closest?.('button')) event.preventDefault(); // one press, one step
});
el.ownList.onclick = () => {
  $('.stage').scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth' });
  $('#paste').focus({ preventScroll: true });
};
el.restart.onclick = () => {
  if (S.stage === 'order' && !confirm('Start over? The order in progress is cleared.')) return;
  clearTimeout(resting);
  resting = 0;
  order.startOver();
};
el.grid.onclick = (event) => {
  const square = /** @type {HTMLElement} */ (event.target).closest('.cell');
  if (square) detail(Number(square.getAttribute('data-n')));
};
el.pick.onchange = () => {
  const n = Number(/** @type {HTMLSelectElement} */ (el.pick).value);
  if (n) detail(n);
  else closeDetail();
};
el.detail.onclick = el.detailBelow.onclick = step;
el.card.onclick = (event) => {
  const choice = /** @type {HTMLElement} */ (event.target).closest('[data-act]')?.getAttribute('data-act');
  if (!choice || elsewhere) return;
  order.answer(choice);
};

/** One tab orders at a time: two of them would write over each other's journal. */
let elsewhere = false;
let letGo = null; // ends this tab's hold on the order
const LOCK_MS = 700; // a page that was just left lets go within this time
/** @param {boolean} [wait] keep asking; when the other tab lets go, this page is loaded again
 * @returns {Promise<boolean>} whether the order is this tab's */
function takeOrder(wait = false) {
  if (letGo || !navigator.locks) return Promise.resolve(true);
  return new Promise((answer) => {
    const asking = new AbortController();
    const waited = setTimeout(() => {
      if (!wait) asking.abort();
      answer(false);
    }, LOCK_MS);
    const held = () => {
      if (elsewhere) location.reload();
      clearTimeout(waited);
      answer(true);
      return new Promise((done) => (letGo = done));
    };
    navigator.locks.request('lookagain.order', { signal: asking.signal }, held).catch(() => answer(false));
  });
}
async function start() {
  const bike = S.sample && S.stage !== 'parts' ? bikeReady() : null;
  if (S.stage !== 'parts') elsewhere = !(await takeOrder(true));
  await bike;
  if (elsewhere) return render();
  const cutOff = S.stage === 'order' && S.running && !S.ask;
  if (cutOff) {
    order.recover();
    resting = 1; // the first drawing already offers to go on
  } else if (S.stage === 'deliver' && !S.ask) order.askLate();
  save(); // also finds out whether this browser keeps anything
  render();
  if (S.stage === 'offers' && S.lines.some((l) => !l.offers)) order.readOffers();
  if (cutOff) resting = window.setTimeout(goOn, RESUME_MS);
}
start();
