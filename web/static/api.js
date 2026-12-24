// Every request of the console and the phone inbox goes through here: the inbox key, a time limit, the
// check that an answer has the fields the page reads, and one kind of error with a sentence to show.

export const OFFLINE = 'The console is not answering. Start it with python -m lookagain.web, then try again.';
const STRANGE = 'The console sent something this page cannot read. Reload the page.';
const TIME_LIMIT_MS = 15000;

/** A refused or missing answer. `status` is 0 when nothing answered at all. */
export class ApiError extends Error {
  /** @param {string} message @param {number} status @param {string} [code] */
  constructor(message, status, code = '') {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/** The fields a page reads from an answer, each with its type; `?` marks one that may be missing or null.
 * @typedef {Record<string, string>} Shape */
/** @param {unknown} value @param {string} type */
function fits(value, type) {
  if (type.endsWith('?')) return value == null || fits(value, type.slice(0, -1));
  if (type === 'array') return Array.isArray(value);
  if (type === 'object') return typeof value === 'object' && value !== null && !Array.isArray(value);
  return typeof value === type;
}
/** The answer itself when every field fits, else an ApiError.
 * @param {any} answer @param {Shape} shape @param {string} [list] the field that holds the rows @param {Shape} [row] */
export function checked(answer, shape, list, row) {
  const wrong = (/** @type {any} */ item, /** @type {Shape} */ fields) =>
    !fits(item, 'object') || Object.entries(fields).some(([name, type]) => !fits(item[name], type));
  if (wrong(answer, shape)) throw new ApiError(STRANGE, 200, 'BAD_SHAPE');
  if (list && row && answer[list].some((/** @type {any} */ item) => wrong(item, row)))
    throw new ApiError(STRANGE, 200, 'BAD_SHAPE');
  return answer;
}

let key = '';
/** The inbox key of this tab; it goes with every request as a header. @param {string} value */
export const useKey = (value) => {
  key = value;
};

/** @param {string} path @param {RequestInit} [options] @returns {Promise<any>} */
async function request(path, options = {}) {
  const headers = {
    ...(options.body ? { 'content-type': 'application/json' } : {}),
    ...(key ? { 'x-inbox-key': key } : {}),
  };
  let response;
  try {
    response = await fetch(path, { ...options, headers, signal: AbortSignal.timeout(TIME_LIMIT_MS) });
  } catch {
    throw new ApiError(OFFLINE, 0, 'OFFLINE');
  }
  const answer = await response.json().catch(() => null);
  if (!response.ok) {
    const detail =
      typeof answer?.detail === 'string' ? answer.detail : `The console refused this (${response.status}).`;
    throw new ApiError(detail, response.status, answer?.code || '');
  }
  if (answer === null) throw new ApiError(STRANGE, response.status, 'BAD_SHAPE');
  return answer;
}
/** @param {string} path */
export const get = (path) => request(path);
/** @param {string} path @param {object} body */
export const post = (path, body) => request(path, { method: 'POST', body: JSON.stringify(body) });

const FIRST_MS = 2000;
const CALM_MS = 4000;
const LONGEST_MS = 30000;
/** How long to wait before the next read: 2 seconds, 4 once nothing has changed for a while, and twice
 * as long after each failure, up to 30 seconds.
 * @param {{ unchanged: number, failures: number }} seen */
export function nextWait({ unchanged, failures }) {
  if (failures) return Math.min(FIRST_MS * 2 ** failures, LONGEST_MS);
  return unchanged >= 5 ? CALM_MS : FIRST_MS;
}
