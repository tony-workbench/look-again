// What the browser order is about: the suppliers, the steps, the limits and the words around them.
// try.js holds the behaviour; change a name or a number here.

export const SUPPLIERS = [
  { id: 'north', name: 'North Parts' },
  { id: 'coast', name: 'Coastal Supply' },
  { id: 'delta', name: 'Delta Components' },
];
/** @param {string} id */
export const supplierName = (id) => SUPPLIERS.find((s) => s.id === id)?.name || id;

/** @type {[string, string][]} */
export const STAGES = [
  ['parts', 'Parts'],
  ['offers', 'Offers'],
  ['approve', 'Approve'],
  ['order', 'Order'],
  ['deliver', 'Deliver'],
];
export const BUILD_WEEK = 3; // production starts in week 3: parts arriving later hold it up
export const DIRECTOR_OVER = 100000; // orders above this need a second signature
export const STEP_MS = 140; // time to send one order and hear back
export const RESUME_MS = 30000; // time to read what happened before the ordering goes on by itself
export const RISE = 1.08; // the one line whose supplier confirms a higher price, and by how much
export const RISE_AT = 0.3; // how far down the list that line is

/** The sample list: the parts of the recorded e-bike order, whose quantities are for 500 units. The same lines
 * change as in the recorded runs: the battery is down to 120 of 500, the axle nuts cost more. */
export const SAMPLE = {
  file: 'data/board__s0-look_again.json',
  units: 500,
  soldOut: 131,
  leaves: 0.24,
  rises: 150,
  stepMs: 90,
};
export const UNITS = { first: 500, most: 100000 };
/** An uploaded or pasted list. */
export const LIST = { rows: 1000, perUnit: 100000, bytes: 1024 * 1024, types: ['.csv', '.tsv', '.txt'] };

/** What the colours of the squares mean. @type {[string, string][]} */
export const ORDER_LEGEND = [
  ['new', 'waiting'],
  ['offered', 'offers read'],
  ['sending', 'order out'],
  ['ordered', 'ordered'],
  ['ask', 'question'],
];
/** @type {[string, string][]} */
export const DELIVERY_LEGEND = [
  ['in', 'delivered'],
  ['ordered', 'on the way'],
  ['late', `after week ${BUILD_WEEK}`],
  ['ask', 'question'],
];
export const NOT_SAVED =
  'This browser cannot save the order: its storage is full or turned off. Carry on, but keep this tab open.';
