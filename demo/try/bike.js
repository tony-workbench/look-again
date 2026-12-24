// The e-bike of the sample list: a pale picture whose pieces fill in as their lines are ordered.
import { piecesOf } from '../shared/pieces.js';

/** @typedef {import('./journal.js').Line} Line */
/** @typedef {{ id: string, box: [number, number, number, number] }} Piece */

const PICTURE = { width: 1800, height: 1004 };
/** @type {Piece[] | null} */
let pieces = null; // back to front, as they are drawn
/** @type {Promise<void> | null} */
let drawing = null;

/** Draws the pale bike once; done when every picture of it can be painted. @param {HTMLElement} place */
export function drawBike(place) {
  drawing ??= draw(place).catch((error) => {
    drawing = null; // the next one tries again
    throw error;
  });
  return drawing;
}
/** @param {HTMLElement} place */
async function draw(place) {
  if (!pieces) {
    const response = await fetch('img/parts/parts.json');
    const parts = await response.json();
    pieces = parts.order.map((/** @type {string} */ id) => parts.pieces.find((/** @type {Piece} */ p) => p.id === id));
  }
  const image = (/** @type {string} */ name) =>
    `<img src="img/parts/${name}.webp" alt="" width="${PICTURE.width}" height="${PICTURE.height}">`;
  const made = document.createElement('template');
  made.innerHTML = `<div class="ghost">${image('bike')}</div>${pieces
    .map((p) => `<div class="pc" data-piece="${p.id}">${image(`piece-${p.id}`)}</div>`)
    .join('')}<i class="spot" hidden></i>`;
  const bike = document.importNode(made.content, true);
  // decoded before they are in the page, so the bike never starts as an empty box
  await Promise.all([...bike.querySelectorAll('img')].map((picture) => picture.decode()));
  place.replaceChildren(bike);
}
/** Fills each piece as far as its lines are done, and rings the one a question is about.
 * @param {HTMLElement} place @param {Line[]} lines @param {(line: Line) => boolean} done @param {Line} [asked] */
export function paintBike(place, lines, done, asked) {
  if (!pieces || !place.firstChild) return;
  /** @type {Record<string, { all: number, done: number }>} */
  const count = {};
  for (const line of lines)
    for (const id of piecesOf(line.n, line.kind)) {
      count[id] ??= { all: 0, done: 0 };
      count[id].all++;
      if (done(line)) count[id].done++;
    }
  for (const piece of /** @type {NodeListOf<HTMLElement>} */ (place.querySelectorAll('.pc'))) {
    const c = count[piece.dataset.piece];
    piece.style.opacity = c ? String(c.done / c.all) : '0';
  }
  const spot = /** @type {HTMLElement} */ (place.querySelector('.spot'));
  const at = asked && pieces.find((p) => p.id === piecesOf(asked.n, asked.kind)[0]);
  spot.hidden = !at;
  if (!at) return;
  const [x0, y0, x1, y1] = at.box;
  const share = (/** @type {number} */ part, /** @type {number} */ whole) => `${((100 * part) / whole).toFixed(1)}%`;
  spot.style.left = share(x0 - 24, PICTURE.width);
  spot.style.top = share(y0 - 24, PICTURE.height);
  spot.style.width = share(x1 - x0 + 48, PICTURE.width);
  spot.style.height = share(y1 - y0 + 48, PICTURE.height);
}
/** The close-up photo of the piece a line belongs to, or nothing. @param {Line} line */
export function closeUp(line) {
  const [id] = piecesOf(line.n, line.kind);
  return id ? `<img class="close" src="img/parts/close-${id}.webp" alt="">` : '';
}
