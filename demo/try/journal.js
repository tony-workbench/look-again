// The two saved records of the browser order: this app's own journal (S), and the suppliers' order books
// (BOOKS). They stand in for two systems, so the app can ask a supplier what it has after a restart.
import { STAGES, UNITS } from './content.js';

/**
 * @typedef {import('./offers.js').Offer} Offer
 * @typedef {import('./offers.js').Planned} Planned
 * @typedef {{ sup: string, qty: number, price: number, key: string }} Placed
 * @typedef {{
 *   n: number, kind?: string, part: string, name: string, per: number, qty: number, target: number, status: string,
 *   offers: Offer[] | null, plan: Planned[] | null, orders: Placed[], lateAnswered?: string, rushFee?: number,
 * }} Line
 * @typedef {{
 *   kind: 'stock' | 'price' | 'late', line: number, sup: string, have?: number, rest?: number,
 *   other?: { sup: string, price: number, lead: number }, approved?: number, confirmed?: number,
 *   qty?: number, lead?: number, fee?: number,
 * }} Ask one question to the manager
 * @typedef {{
 *   stage: string, units: number, lines: Line[], log: { text: string, kind: string }[],
 *   signed: { manager?: boolean, director?: boolean }, crashes: number, lookups: number, asked: number,
 *   ask: Ask | null, week: number, running: boolean, plugged: boolean, saved: number,
 *   sample: boolean, recovered: string[] | null, twin: { line: number, usd: number }[], recoverShown: boolean,
 * }} Order
 * @typedef {{ line: number, sup: string, qty: number, price: number, times?: number }} Received
 */

const KEY = 'lookagain.try.v1';
const BOOKS_KEY = 'lookagain.try.suppliers.v1';
const LOG_ROWS = 400;

/** @returns {Order} */
const fresh = () => ({
  stage: 'parts',
  units: UNITS.first,
  lines: [],
  log: [],
  signed: {},
  crashes: 0,
  lookups: 0,
  asked: 0,
  ask: null,
  week: 0,
  running: false,
  plugged: false,
  saved: 0,
  recovered: null,
  twin: [],
  recoverShown: false,
  sample: false,
});
/** @returns {{ received: Record<string, Received>, stock: Record<string, number> }} */
const emptyBooks = () => ({ received: {}, stock: {} });

/** @param {string} key @returns {any} */
function read(key) {
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch {
    return null; // storage is turned off, or what it holds is not ours
  }
}
/** A saved order this page can carry on with; anything else starts over. @param {any} order */
const usable = (order) =>
  (order?.stage === 'letters' || STAGES.some(([name]) => name === order?.stage)) &&
  Array.isArray(order.lines) &&
  Array.isArray(order.log) &&
  (order.stage === 'parts' || order.lines.length > 0);

const kept = read(KEY);
/** The order and everything this app knows about it. @type {Order} */
export const S = { ...fresh(), ...(usable(kept) ? kept : {}) };
/** What the suppliers know: the orders they got, and the stock that moved. */
export const BOOKS = { ...emptyBooks(), ...(usable(kept) ? read(BOOKS_KEY) : {}) };
/** `failed`: the browser would not keep the last save, so closing the tab would lose the order. */
export const storage = { failed: false };

export function save() {
  try {
    localStorage.setItem(KEY, JSON.stringify(S));
    localStorage.setItem(BOOKS_KEY, JSON.stringify(BOOKS));
    storage.failed = false;
  } catch {
    storage.failed = true; // full or turned off
  }
}
/** Forget everything and start with an empty order. */
export function reset() {
  Object.assign(S, fresh());
  Object.assign(BOOKS, emptyBooks());
  try {
    localStorage.removeItem(KEY);
    localStorage.removeItem(BOOKS_KEY);
  } catch {
    // nothing was kept, so there is nothing to remove
  }
}
/** One line in the log. @param {string} text @param {'' | 'ok' | 'warn' | 'bad'} [kind] */
export function note(text, kind = '') {
  S.log.push({ text, kind });
  if (S.log.length > LOG_ROWS) S.log.shift();
}

/** The supplier's side: it keeps every order it gets under the order's key, so it can be asked later. */
export const supplier = {
  /** @param {string} key @param {Received} order */
  receive(key, order) {
    const times = (BOOKS.received[key]?.times || 0) + 1; // an order sent twice is delivered and paid twice
    BOOKS.received[key] = { ...order, times };
    save();
  },
  /** @param {string} key @returns {Received | null} */
  lookup: (key) => BOOKS.received[key] || null,
};
/** @param {Line} line @param {string} sup */
export const stockNow = (line, sup) => BOOKS.stock[`${line.n}:${sup}`] ?? line.offers.find((o) => o.sup === sup).stock;
/** @param {Line} line @param {string} sup @param {number} pieces */
export const setStock = (line, sup, pieces) => {
  BOOKS.stock[`${line.n}:${sup}`] = pieces;
};
