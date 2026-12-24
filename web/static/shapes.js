// What the console page reads from each answer of the API. An answer that lacks a field, or has it in another
// type, stops with one sentence before anything is drawn.
import { checked } from './api.js';

/** @typedef {import('./api.js').Shape} Shape */

const RUN = { run: 'string', mode: 'string', red: 'object', extra_vs_baseline: 'object' };
const LIVE = {
  running: 'boolean',
  run: 'string?',
  completed: 'boolean?',
  error: 'string?',
  lines: 'object?',
  asked: 'array?',
  crash_line: 'number?',
  restarts: 'array?',
  duplicates: 'array?',
  commit: 'string?',
  utc: 'string?',
};
const ASK = { id: 'string', event: 'string', card: 'object', revision: 'string?' };
const ASKED = {
  event: 'string',
  ask: 'string?',
  answer: 'object?',
  lines: 'array?',
  ts: 'number',
  asked_at: 'number?',
};
const TRACE = {
  mode: 'string',
  lines: 'object',
  fate: 'object',
  events: 'array',
  spans: 'array',
  crash_t: 'number?',
  before: 'object',
  after: 'object',
  reasons_after: 'object',
  instances: 'array',
  boots: 'array',
};
const SPAN = { t: 'number', kind: 'string', name: 'string', boot: 'string?', status: 'string?' };
const REPAIRS = { repairs: 'array', noted_within_ppv: 'array', reconcile: 'object?' };
const QUERY = { name: 'string', cypher: 'string' };
const AUDIT = { po: 'string', red_lines: 'array', queries: 'array' };

/** An answer that is a list. @param {Shape} row */
const rows = (row) => (/** @type {any} */ answer) => checked({ rows: answer }, { rows: 'array' }, 'rows', row).rows;

/** Each takes an answer and gives it back, or throws an ApiError. */
export const read = {
  scoreboard: (/** @type {any} */ a) => checked(a, { runs: 'array', story: 'object' }, 'runs', RUN),
  live: (/** @type {any} */ a) => checked(a, LIVE),
  asks: rows(ASK),
  history: rows(ASKED),
  trace: (/** @type {any} */ a) => checked(a, TRACE, 'spans', SPAN),
  repairs: (/** @type {any} */ a) => checked(a, REPAIRS, 'repairs', { name: 'string' }),
  brief: (/** @type {any} */ a) => checked(a, { en: 'array' }),
  audit: (/** @type {any} */ a) => checked(checked(a, AUDIT, 'red_lines', QUERY), AUDIT, 'queries', QUERY),
};
