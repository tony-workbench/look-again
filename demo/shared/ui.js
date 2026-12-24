// Small helpers the public page, the console and the phone inbox share.

/** The first element that matches. The page's own markup always holds it.
 * @param {string} selector @param {ParentNode} [root] @returns {HTMLElement} */
export const $ = (selector, root = document) => /** @type {HTMLElement} */ (root.querySelector(selector));

const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
/** Text made safe to put into markup. @param {unknown} value */
export const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ENTITIES[c]);

export const TRY_AGAIN = 'Something went wrong. Try again.';

/** What to show a person for anything that was thrown: a refused reply, an Error, or a plain value.
 * @param {unknown} error */
export function errorText(error) {
  if (error instanceof TypeError && /fetch|network|load failed/i.test(error.message))
    return 'No answer from the network. Try again.';
  if (error instanceof Error) return error.message || TRY_AGAIN;
  if (typeof error === 'string') return error || TRY_AGAIN;
  if (typeof error === 'number') return `${TRY_AGAIN} (${error})`;
  return TRY_AGAIN;
}

/** A clock time on this device, with the day when it is not today. @param {string | number | Date} at */
export function clock(at, now = new Date()) {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return '';
  const time = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  if (date.toDateString() === now.toDateString()) return time;
  return `${date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}, ${time}`;
}

/** One press of a button that sends something: Sending, then Sent, or the old label back when it failed.
 * @template T
 * @param {HTMLButtonElement} button
 * @param {() => Promise<T>} work
 * @param {{ busy?: string, done?: string }} [labels]
 * @returns {Promise<T>} */
export async function press(button, work, { busy = 'Sending…', done = 'Sent' } = {}) {
  const label = button.innerHTML;
  button.disabled = true;
  button.dataset.state = 'sending';
  button.setAttribute('aria-busy', 'true');
  button.textContent = busy;
  try {
    const answer = await work();
    button.dataset.state = 'sent';
    button.textContent = done;
    return answer;
  } catch (error) {
    delete button.dataset.state;
    button.innerHTML = label;
    button.disabled = false;
    throw error;
  } finally {
    button.removeAttribute('aria-busy');
  }
}

/** Marks the newest request for a place on the page. The function it returns says whether it still is
 * the newest, so a slow earlier answer is dropped instead of drawn. */
export function newest() {
  let current = 0;
  return () => {
    const mine = ++current;
    return () => mine === current;
  };
}
