// The screen between the last order and the deliveries: three test letters and what became of each.
import { esc } from '../shared/ui.js';

/** @typedef {{ line: number, qty: number, note: string, price: number | null, asks: boolean }} Letter */

const CHECK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7"/></svg>';
/** The words of a letter that decide what happens to it are marked. @type {Record<number, string>} */
const DECIDES = {
  57: 'We confirm line 57 for the full 400 at $9.60 each',
  13: 'zinc finish at $1.40 or the black finish at $1.62',
  71: 'Which revision are we building to?',
};
/** What the manager is asked, in short. @type {Record<number, string>} */
const ASKED = { 13: 'Zinc at $1.40 or black at $1.62?', 71: 'Build to rev B or rev C?' };

/** @param {Letter} letter */
function row(letter) {
  const words = esc(DECIDES[letter.line]);
  const note = esc(letter.note).replace(words, `<mark>${words}</mark>`);
  const outcome = letter.asks
    ? `<div class="to card"><em>Your turn</em><b>${esc(ASKED[letter.line])}</b></div>`
    : `<div class="to through">${CHECK}<b>Goes straight through</b><small>nobody is asked</small></div>`;
  return `<li class="${letter.asks ? 'asks' : ''}"><blockquote>${note}</blockquote>${outcome}</li>`;
}
/** @type {Promise<{ letters: Letter[] }> | null} */
let loading = null;
export const loadLetters = () => (loading ||= fetch('data/letters.json').then((response) => response.json()));
/** @param {HTMLElement} place */
export async function drawLetters(place) {
  const { letters } = await loadLetters();
  place.innerHTML = `<ul class="letters">${letters.map(row).join('')}</ul>
    <p class="source">Test letters, written for an exam. No supplier sent them. The outcomes are recorded.</p>`;
}
