// The order itself: offers, signatures, orders one by one, the restart, the questions and the deliveries.
// It changes the journal and tells the page to draw through the `page` functions; it never touches the page.
import { usd, num } from './format.js';
import { BUILD_WEEK, DIRECTOR_OVER, RISE, RISE_AT, SAMPLE, STEP_MS, SUPPLIERS, supplierName } from './content.js';
import { BOOKS, S, note, reset, save, setStock, stockNow, storage, supplier } from './journal.js';
import { offersFor, planFor } from './offers.js';

/** @typedef {import('./journal.js').Line} Line */
/** @typedef {import('./journal.js').Ask} Ask */
/** @typedef {import('./offers.js').Planned} Planned */

/** What the page does when the order moves: `render` draws everything, `progress` the squares and the side,
 * `powerOff` goes dark and loads the page again. */
export const page = { render() {}, progress() {}, powerOff() {} };
/** `plug`: cut the power at the next order. */
export const control = { plug: false };

/** @param {number} ms */
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
let working = false;
let round = 0; // grows with Start over, so a loop from before stops

export const total = () => S.lines.reduce((a, l) => a + (l.plan || []).reduce((b, o) => b + o.qty * o.price, 0), 0);
export const needsDirector = () => total() > DIRECTOR_OVER;
export const ordered = () => S.lines.filter((l) => l.status === 'ordered').length;

// ---------- the list and the offers ----------
/** @param {import('./parts-list.js').Part[]} list @param {number} units @param {boolean} [sample] the e-bike of the recorded run */
export function startOrder(list, units, sample = false) {
  reset();
  S.sample = sample;
  S.units = units;
  // toFixed: 0.07 x 100 is 7 pieces, not the 8 that 7.000000000000001 rounds up to; at least 1, never an empty order
  S.lines = list.map((p, i) => ({
    n: i + 1,
    ...p,
    qty: Math.max(1, Math.ceil(+(p.per * units).toFixed(6))),
    offers: null,
    plan: null,
    orders: [],
    status: 'new',
  }));
  note(`Parts list: ${num(S.lines.length)} lines for ${num(units)} units`);
  S.stage = 'offers';
  save();
  page.render();
  readOffers();
}
const OFFERS_AT_ONCE = 6;
const OFFERS_PAUSE_MS = 40;
/** The sample's offers, moved so that the one picked costs what it cost in the recorded run. @param {Line} line */
function asRecorded(line) {
  const offers = offersFor(line);
  const picked = planFor({ qty: line.qty, offers })[0].price;
  const moved = (/** @type {number} */ price) => +((price * line.target) / picked).toFixed(line.target < 10 ? 4 : 2);
  return offers.map((o) => ({ ...o, price: moved(o.price) }));
}
export async function readOffers() {
  const mine = round;
  const todo = S.lines.filter((l) => !l.offers);
  for (const [i, line] of todo.entries()) {
    line.offers = S.sample ? asRecorded(line) : offersFor(line);
    line.plan = planFor({ qty: line.qty, offers: line.offers });
    line.status = 'offered';
    if (i % OFFERS_AT_ONCE !== OFFERS_AT_ONCE - 1 && i !== todo.length - 1) continue;
    page.progress();
    await sleep(OFFERS_PAUSE_MS);
    if (mine !== round) return;
  }
  note(`Read ${num(S.lines.length * SUPPLIERS.length)} offers from ${SUPPLIERS.length} suppliers`);
  save();
  page.render();
}

// ---------- signatures ----------
export function askForSignatures() {
  S.stage = 'approve';
  note('Sent for signatures');
  save();
  page.render();
}
/** @param {'manager' | 'director'} who */
export function sign(who) {
  S.signed[who] = true;
  note(`${who === 'manager' ? 'Purchasing manager' : 'Operations director'} signed ${usd(total())}`, 'ok');
  if (S.signed.manager && (S.signed.director || !needsDirector())) {
    S.stage = 'order';
    S.running = true;
    note('Ordering started');
  }
  save();
  page.render();
  if (S.stage === 'order') work();
}

// ---------- ordering, line by line ----------
/** The one line whose supplier confirms more than was signed. */
const risingLine = () => (S.sample ? SAMPLE.rises : S.lines[Math.floor(S.lines.length * RISE_AT)]?.n);

const stepMs = () => (S.sample ? SAMPLE.stepMs : STEP_MS);
/** Sends one planned order. 'sent': answered as signed; 'held': something else happened first.
 * @param {Line} line @param {Planned} order @param {number} mine @returns {Promise<'sent' | 'held'>} */
async function send(line, order, mine) {
  order.key = `L${line.n}-${line.plan.indexOf(order)}-${order.sup}`; // one key per planned order, even two to one supplier
  line.status = 'sending';
  note(`Line ${line.n}: order sent to ${supplierName(order.sup)}`);
  save();
  page.progress();
  await sleep(stepMs() / 2);
  if (mine !== round) return 'held';
  const rises = line.n === risingLine() && !order.priceAnswered;
  const confirmed = rises ? +(order.price * RISE).toFixed(order.price < 10 ? 4 : 2) : order.price;
  supplier.receive(order.key, { line: line.n, sup: order.sup, qty: order.qty, price: confirmed });
  if (control.plug && !storage.failed) {
    pullPlug(line); // the supplier has this order, but the answer never reached us
    return 'held';
  }
  await sleep(stepMs() / 2);
  if (mine !== round) return 'held';
  if (confirmed > order.price) {
    askPrice(line, order, confirmed);
    return 'held';
  }
  place(line, order);
  return 'sent';
}
/** The order is confirmed: written into the line's own record. @param {Line} line @param {Planned} order */
function place(line, order) {
  order.done = true;
  line.orders.push({ sup: order.sup, qty: order.qty, price: order.price, key: order.key });
}
/** Orders every line that is signed and not ordered. Before each one: is the stock still there? */
export async function work() {
  if (working) return;
  working = true;
  const mine = round;
  try {
    for (const line of S.lines) {
      if (!S.running || S.ask) return;
      if (line.status === 'ordered') continue;
      const short = line.plan.find((o) => !o.done && !o.decided && stockNow(line, o.sup) < o.qty - (o.backorder || 0));
      if (short) return askStock(line, short);
      for (const order of line.plan) {
        if (!order.done && (await send(line, order, mine)) === 'held') return;
      }
      line.status = 'ordered';
      note(`Line ${line.n}: ${line.orders.map((o) => `${num(o.qty)} from ${supplierName(o.sup)}`).join(' + ')}`, 'ok');
      save();
      page.progress();
    }
    everythingOrdered();
  } finally {
    working = false;
  }
}
function everythingOrdered() {
  S.running = false;
  S.week = 0;
  note('Every line ordered');
  if (S.sample) {
    S.stage = 'letters';
    save();
    return page.render();
  }
  toDeliveries();
}
function toDeliveries() {
  S.stage = 'deliver';
  askLate();
  save();
  page.render();
}
/** The visitor has seen the letters. */
export function lettersRead() {
  if (S.stage === 'letters') toDeliveries();
}

// ---------- the power cut and the way back ----------
/** @param {Line} line */
function pullPlug(line) {
  S.crashes++;
  S.plugged = true;
  note(`Power cut while line ${line.n}'s order was out`, 'bad');
  save();
  page.powerOff();
}
/** One order that went out without an answer: ask its supplier before sending again.
 * @param {Line} line @param {Planned} order @returns {string} what happened, in one sentence */
function lookUp(line, order) {
  const name = supplierName(order.sup);
  const got = supplier.lookup(order.key);
  if (!got) {
    delete order.key;
    return `Line ${line.n}: ${name} never got it, sending it now`;
  }
  S.lookups++;
  S.twin.push({ line: line.n, usd: got.qty * got.price }); // a plain restart sends this one again
  if (got.price > order.price && !order.priceAnswered) {
    S.ask = {
      kind: 'price',
      line: line.n,
      sup: order.sup,
      approved: order.price,
      confirmed: got.price,
      qty: order.qty,
    };
    return `Line ${line.n}: asked ${name}, it has the order at a higher price: one question, nothing sent again`;
  }
  place(line, order);
  return `Line ${line.n}: asked ${name}, it has the order, nothing sent again`;
}
const SOLD_OUT_AFTER = 10; // a few lines on, so the way back stays readable
const SOLD_OUT_LEAVES = 0.4;
/** After a restart: the journal says which orders went out without an answer. */
export function recover() {
  const said = [];
  if (!S.plugged) {
    S.crashes++;
    note('The page closed while it was ordering', 'bad');
  }
  S.plugged = false;
  S.twin = [];
  for (const line of S.lines) {
    for (const order of line.plan || []) if (order.key && !order.done) said.push(lookUp(line, order));
    if (line.status === 'sending') line.status = line.plan.every((o) => o.done) ? 'ordered' : 'offered';
  }
  // the world kept moving while it was down: one supplier sold most of the stock of a line not yet ordered
  const open = S.lines.filter((l) => l.status !== 'ordered');
  const next = (S.sample && open.find((l) => l.n === SAMPLE.soldOut)) || open[SOLD_OUT_AFTER];
  if (next) {
    const first = next.plan[0];
    setStock(next, first.sup, Math.floor(first.qty * (S.sample ? SAMPLE.leaves : SOLD_OUT_LEAVES)));
    said.push(`While it was down, ${supplierName(first.sup)} sold most of line ${next.n}'s stock`);
  }
  said.push(`${S.signed.director ? 'Both signatures' : 'The signature is'} kept: nobody signs again`);
  S.recovered = said;
  S.recoverShown = true;
  S.saved += S.twin.reduce((a, x) => a + x.usd, 0);
  for (const text of said) note(text);
  save();
}

// ---------- questions to the manager ----------
/** @param {Ask} question @param {string} text */
function ask(question, text) {
  S.ask = question;
  if (text) note(text, 'warn');
  save();
  page.render();
}
/** @param {Line} line @param {Planned} order */
function askStock(line, order) {
  const have = stockNow(line, order.sup);
  const rest = order.qty - have;
  // with nothing left here a split would send an order for 0 pieces, so it is not offered
  const other = line.offers
    .filter((x) => have > 0 && x.sup !== order.sup && stockNow(line, x.sup) >= rest)
    .sort((a, b) => a.price - b.price)[0];
  ask(
    {
      kind: 'stock',
      line: line.n,
      sup: order.sup,
      have,
      rest,
      other: other && { sup: other.sup, price: other.price, lead: other.lead },
    },
    `Line ${line.n}: ${supplierName(order.sup)} now has only ${num(have)}: asking the manager`,
  );
}
/** @param {Line} line @param {Planned} order @param {number} confirmed */
function askPrice(line, order, confirmed) {
  ask(
    { kind: 'price', line: line.n, sup: order.sup, approved: order.price, confirmed, qty: order.qty },
    `Line ${line.n}: ${supplierName(order.sup)} confirmed ${usd(confirmed)}, signed for ${usd(order.price)}: asking the manager`,
  );
}
const RUSH_SHARE = 0.06;
const RUSH_BASE = 150;
/** The next part that would arrive after production starts, as a question. True when there is one. */
export function askLate() {
  /** @param {Line} line @param {{ sup: string }} order */
  const leadOf = (line, order) => line.plan.find((p) => p.sup === order.sup)?.lead ?? 0;
  for (const line of S.lines) {
    const late = line.lateAnswered ? null : line.orders.find((o) => leadOf(line, o) > BUILD_WEEK);
    if (!late) continue;
    S.ask = {
      kind: 'late',
      line: line.n,
      sup: late.sup,
      lead: leadOf(line, late),
      fee: Math.round(late.qty * late.price * RUSH_SHARE + RUSH_BASE),
    };
    save();
    return true;
  }
  return false;
}

/** @type {Record<Ask['kind'], (question: Ask, line: Line, choice: string) => void>} */
const ANSWERS = {
  stock(a, line, choice) {
    const order = line.plan.find((p) => p.sup === a.sup);
    order.decided = true;
    if (choice === 'split' && a.other) {
      order.qty = a.have;
      line.plan.push({ ...a.other, qty: a.rest, decided: true });
      note(
        `Manager: split line ${line.n}: ${num(a.have)} from ${supplierName(a.sup)}, ${num(a.rest)} from ${supplierName(a.other.sup)}`,
        'ok',
      );
      return;
    }
    order.backorder = a.rest;
    order.lead = Math.max(order.lead, 2);
    setStock(line, a.sup, order.qty);
    note(`Manager: line ${line.n} waits for ${supplierName(a.sup)}'s backorder`, 'ok');
  },
  price(a, line, choice) {
    const order = line.plan.find((p) => p.sup === a.sup && !p.done);
    order.priceAnswered = true;
    if (choice === 'accept') order.price = a.confirmed;
    BOOKS.received[order.key].price = order.price;
    place(line, order);
    if (line.plan.every((p) => p.done)) line.status = 'ordered';
    const said =
      choice === 'accept' ? `pay ${usd(a.confirmed)}` : `${supplierName(a.sup)} bills the signed ${usd(a.approved)}`;
    note(`Manager: ${said} on line ${line.n}`, 'ok');
  },
  late(a, line, choice) {
    line.lateAnswered = choice;
    if (choice !== 'rush') {
      note(`Manager: line ${line.n} arrives week ${a.lead}, production waits`, 'ok');
      return;
    }
    for (const p of line.plan) p.lead = Math.min(p.lead, BUILD_WEEK - (p.backorder ? 2 : 0));
    line.rushFee = a.fee;
    note(`Manager: rush line ${line.n} for ${usd(a.fee)}`, 'ok');
  },
};
/** @param {string} choice */
export function answer(choice) {
  const question = S.ask;
  if (!question) return; // answered already: a second press does nothing
  ANSWERS[question.kind](
    question,
    S.lines.find((l) => l.n === question.line),
    choice,
  );
  S.asked++;
  S.ask = null;
  if (S.stage === 'deliver') askLate();
  save();
  page.render();
  if (S.stage === 'order') work();
}

// ---------- deliveries ----------
/** The week the last piece of a line arrives. @param {Line} line */
export const arrives = (line) => Math.max(1, ...line.plan.map((p) => (p.lead || 0) + (p.backorder ? 2 : 0)));
export const buildWeek = () => S.lines.reduce((week, l) => Math.max(week, arrives(l)), BUILD_WEEK);
export const delivered = () => S.lines.filter((l) => arrives(l) <= S.week).length;
export function nextWeek() {
  S.week++;
  note(`Week ${S.week}: ${S.lines.filter((l) => arrives(l) === S.week).length} lines delivered`);
  save();
  page.render();
}
/** Orders the suppliers got beyond the ones in our own record: 0 when nothing went out twice. */
export const sentTwice = () => {
  const got = Object.values(BOOKS.received).reduce((a, r) => a + (r.times ?? 1), 0);
  return Math.max(0, got - S.lines.reduce((a, l) => a + l.orders.length, 0));
};
export const spent = () =>
  S.lines.reduce((a, l) => a + l.orders.reduce((b, o) => b + o.qty * o.price, 0) + (l.rushFee || 0), 0);

export function startOver() {
  round++;
  control.plug = false;
  reset();
  page.render();
}
