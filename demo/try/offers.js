// The simulated suppliers' offers, and the plan made from them. Every number comes from a seed made of
// the part number, so the same list always gets the same offers.
import { BUILD_WEEK, SUPPLIERS } from './content.js';

/**
 * @typedef {{ sup: string, price: number, stock: number, lead: number }} Offer
 * @typedef {{
 *   sup: string, qty: number, price: number, lead: number, backorder?: number,
 *   key?: string, done?: boolean, decided?: boolean, priceAnswered?: boolean,
 * }} Planned an order that is planned, and later sent under its key
 */

/** @param {string} text @returns {() => number} numbers from 0 to 1 */
function seeded(text) {
  let h = 2166136261;
  for (const c of text) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}
/** @param {{ part: string, qty: number, target: number }} line @returns {Offer[]} */
export function offersFor(line) {
  const r = seeded(line.part);
  const base = line.target || +(2 + r() * 120).toFixed(2);
  const slow = r() < 0.025;
  return SUPPLIERS.map((s) => {
    const price = +(base * (0.9 + r() * 0.24)).toFixed(base < 10 ? 4 : 2);
    const stock = Math.round(line.qty * (r() < 0.12 ? 0.3 + r() * 0.6 : 1.1 + r() * 2.5));
    const lead = slow ? 4 + Math.floor(r() * 2) : r() < 0.7 ? 0 : 1 + Math.floor(r() * 2);
    return { sup: s.id, price, stock, lead };
  });
}
/** The plan for one line: the cheapest supplier that has it all in time, or a split between the cheapest ones.
 * @param {{ qty: number, offers: Offer[] }} line @returns {Planned[]} */
export function planFor(line) {
  const inTime = line.offers.filter((o) => o.lead <= BUILD_WEEK);
  const pool = (inTime.length ? inTime : line.offers).slice().sort((a, b) => a.price - b.price);
  const whole = pool.find((o) => o.stock >= line.qty);
  if (whole) return [{ sup: whole.sup, qty: line.qty, price: whole.price, lead: whole.lead }];
  /** @type {Planned[]} */
  const plan = [];
  let left = line.qty;
  for (const o of pool) {
    const qty = Math.min(left, o.stock);
    if (!qty) continue;
    plan.push({ sup: o.sup, qty, price: o.price, lead: o.lead });
    left -= qty;
  }
  if (left && !plan.length) plan.push({ sup: pool[0].sup, qty: 0, price: pool[0].price, lead: pool[0].lead });
  if (left) {
    plan[0].qty += left;
    plan[0].backorder = left;
  }
  return plan;
}
