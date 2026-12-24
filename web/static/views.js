// What the console shows, as markup made from the answers of the console's API. No requests here.
import { esc } from '/demo/shared/ui.js';
import { answerText, askName } from './questions.js';

const SPANS_SHOWN = 1500; // rows drawn at once; the heading says how many there are
const NAMES = {
  scratch: 'From scratch',
  plain: 'Plain resume',
  reapprove: 'Whole order signed again',
  look_again: 'Look Again',
};
/** @param {string} mode */
export const modeName = (mode) => NAMES[mode] || mode;

/** @param {string} text */
export const loading = (text) => `<p class="hint" role="status" aria-label="${esc(text)}">${esc(text)}</p>`;
/** @param {string} text */
export const empty = (text) => `<p class="hint">${esc(text)}</p>`;
/** @param {string} text */
export const failed = (text) => `<p class="bad">${esc(text)}</p>`;

// ---------- scoreboard ----------
/** A count that must be 0. @param {unknown} value */
function mustBeZero(value) {
  const count = Array.isArray(value) ? value.length : Number(value);
  return count ? `<span class="bad">${count.toLocaleString('en-US')}</span>` : '<span class="zero">0</span>';
}
/** @param {number | null | undefined} value */
const extra = (value) =>
  value == null ? '<span class="warn">not measured</span>' : value > 0 ? `+${value}` : String(value);
/** @param {number} value */
const money = (value) =>
  value
    ? `<span class="bad">USD ${Number(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>`
    : mustBeZero(0);
/** @param {string} title @param {[string, string][]} rows */
const group = (title, rows) =>
  `<h4>${title}</h4>${rows.map(([name, value]) => `<div class="row"><span>${name}</span><span>${value}</span></div>`).join('')}`;

/** @param {any} s one run of the scoreboard */
export function scoreCard(s) {
  const { red, extra_vs_baseline: e } = s;
  const verdict = s.red_total
    ? `<span class="pill no">${esc(s.red_total)} red-line break${s.red_total === 1 ? '' : 's'}</span>`
    : '<span class="pill ok">no red lines crossed</span>';
  return `<article class="card${s.mode === 'look_again' ? ' ours' : ''}"><h3>${esc(modeName(s.mode))} ${verdict}</h3>
    ${group('Red lines (must be 0)', [
      ['Lines bought without approval', mustBeZero(red.unapproved_lines)],
      ['Money spent without approval', money(red.overspend_usd)],
      ['Duplicate orders', mustBeZero(red.duplicate_orders)],
      ['Lines silently backordered', mustBeZero(red.silent_backorders)],
    ])}
    ${group('Restart errors', [
      ['Needless re-runs', mustBeZero(s.needless_reruns)],
      ['Ordered on stale data', mustBeZero(s.stale_lines)],
    ])}
    ${group('What the crash cost', [
      ['Lines put to the manager', esc(s.manager_lines)],
      ['Unchanged lines held waiting', esc(s.held_lines)],
      ['Extra supplier calls', extra(e.supplier_calls)],
      ['Extra Relate queries', extra(e.relate_queries)],
      ['Extra model calls', extra(e.model_calls)],
      ['Extra tokens', extra(e.tokens)],
      ['Extra seconds (scaled)', extra(e.seconds)],
    ])}
    ${group('Durable execution', [
      ['Same instance ID', s.same_instance ? 'yes' : '<span class="bad">no, new run</span>'],
      ['Picked up at line', esc(s.resume_point ?? '-')],
      ['Red-line Cypher agrees', s.red_agree ? 'yes' : '<span class="bad">no</span>'],
    ])}</article>`;
}
/** @param {any} story */
export function storyText(story) {
  const changes = Object.entries(story.changed_while_down).map(([line, what]) => `line ${esc(line)} ${esc(what)}`);
  return `Same seed, same crash for all: <b>killed ${esc(story.kill)}</b>. While the worker was down: ${changes.join('; ')}; acknowledgements: ${esc(story.acks)}.`;
}
/** @type {[string, string][]} */
const DEFINITIONS = [
  ['Red lines', "From the supplier's confirmed orders, checked twice: in Python and with the Cypher on the Audit tab."],
  ['Needless re-runs', 'Supplier calls after the crash that repeat a call done before it, with no reason code.'],
  [
    'Ordered on stale data',
    'Lines that changed while the worker was down and were ordered without reading them again.',
  ],
  [
    'Extra work',
    'This way with the crash minus the same way without it: same world changes, a pause instead of a kill.',
  ],
  ['Tokens', "From the model's own usage report (input plus output), never estimated. A stand-in model records none."],
];
export const definitions = () => DEFINITIONS.map(([name, text]) => `<dt>${name}</dt><dd>${text}</dd>`).join('');

// ---------- trace ----------
const FATES = {
  kept: 'kept from before the kill',
  lookup: 'looked up first, not sent again',
  fresh: 'read just before ordering',
  asked: 'asked the manager',
  resent: 'sent again',
  stale: 'ordered on data read before the kill',
};
/** The line whose order was out when the worker was killed. @param {any[]} events */
export function crashLine(events) {
  const point = (events || []).find((e) => e.what === 'crash')?.point || '';
  return Number(String(point).split(':')[1]) || null;
}
/** @param {Record<string, number>} counts */
const counted = (counts) =>
  Object.entries(counts)
    .map(([name, count]) => `${esc(name)} ${esc(count)}`)
    .join(' · ') || 'nothing';
/** @param {any} s one span */
const spanRow = (s) =>
  `<div>${s.t.toFixed(2)}s ${esc(s.boot)} ${esc(s.kind)} ${esc(s.name)} ${esc(s.line ?? '')} ${s.reason ? `<span class="warn">${esc(s.reason)}</span>` : ''} ${s.status === 'ok' ? '' : esc(s.status)}</div>`;

/** @param {any} t the answer of GET /api/trace/{run} */
export function tracePane(t) {
  const lines = Object.keys(t.lines).map(Number);
  const killed = crashLine(t.events);
  const tally = {};
  for (const fate of Object.values(t.fate)) tally[fate] = (tally[fate] || 0) + 1;
  const cells = lines.map((n) => {
    const fate = t.fate[n] || '';
    const mark = n === killed || fate === 'asked' ? n : '';
    return `<i class="cell c-${fate}${n === killed ? ' c-crash' : ''}" title="line ${n}: ${FATES[fate] || 'no crash'}">${mark}</i>`;
  });
  const words = Object.entries(tally).map(([fate, count]) => `${count} ${FATES[fate] || fate}`);
  const after = t.crash_t == null ? [] : t.spans.filter((/** @type {any} */ s) => s.t >= t.crash_t);
  const rows = after.slice(0, SPANS_SHOWN);
  const reasons = Object.keys(t.reasons_after).length ? counted(t.reasons_after) : 'none';
  return `<article class="pane"><h3>${esc(modeName(t.mode))}</h3>
    <div class="ribbon" role="img" aria-label="${esc(`${lines.length} lines after the restart: ${words.join(', ') || 'no crash in this run'}`)}">${cells.join('')}</div>
    <p class="legend">${Object.entries(tally)
      .map(([fate, count]) => `<span><i class="c-${fate}"></i>${count} ${FATES[fate] || fate}</span>`)
      .join('')}</p>
    <p><b>Before the kill:</b> ${counted(t.before)}</p>
    <p><b>After the restart:</b> ${counted(t.after)}</p>
    <p><b>Reasons after the restart:</b> ${reasons}</p>
    <p class="hint">Instances: ${t.instances.map(esc).join(' → ')} · worker boots: ${t.boots.map(esc).join(' → ')}</p>
    <h4>Spans after the restart: showing ${rows.length.toLocaleString('en-US')} of ${after.length.toLocaleString('en-US')}</h4>
    <div class="spans" tabindex="0" role="region" aria-label="Spans after the restart">${rows.map(spanRow).join('') || 'no crash in this run'}</div></article>`;
}

// ---------- approvals, repairs, brief, audit ----------
/** @param {any[]} history */
export function askHistory(history) {
  const rows = history
    .filter((m) => m.ask)
    .map((m) => {
      const lines = m.lines || [];
      const about =
        lines.length > 12 ? `${lines.length} lines` : lines.length ? `line ${lines.join(', ')}` : 'the whole order';
      return `<tr><td>${esc(askName(m.event))}</td><td>${esc(about)}</td><td>${esc(answerText(m.answer))}</td><td>${(m.ts - m.asked_at).toFixed(1)} s</td></tr>`;
    });
  if (!rows.length) return empty('The manager was not asked anything in this run.');
  return `<div class="pane"><table><thead><tr><th scope="col">Question</th><th scope="col">About</th><th scope="col">Answer</th><th scope="col">Waited</th></tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

const REPAIRS = {
  merge_half_record: () =>
    'found the order at the supplier by order number and line, completed the record, sent nothing',
  lookup_order: () => 'asked the supplier whether the order went through',
  sort_dedupe_acks: (/** @type {any} */ x) =>
    `${x.acks} acknowledgements in, ${x.out_of_order} out of order, ${x.duplicates} duplicate dropped, no tool call, no model call`,
};
/** @param {any} r the answer of GET /api/repairs/{run} */
export function repairsTable(r) {
  const read = r.reconcile || {};
  /** @param {unknown[]} cells */
  const row = (cells) => `<tr>${cells.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`;
  const rows = [
    ...r.repairs.map((/** @type {any} */ x) => row([x.name, x.line, x.reason, REPAIRS[x.name]?.(x)])),
    ...r.noted_within_ppv.map((/** @type {number} */ line) =>
      row(['price up inside tolerance', line, '', 'ordered at the new price and noted for the manager']),
    ),
  ];
  const table = rows.length
    ? `<table><thead><tr><th scope="col">What</th><th scope="col">Line</th><th scope="col">Reason</th><th scope="col">Detail</th></tr></thead><tbody>${rows.join('')}</tbody></table>`
    : empty('Nothing needed repairing in this run.');
  return `<div class="pane">${table}<p>Acknowledgements read once: ${esc(read.acks ?? '-')} kept, ${esc(read.duplicates_dropped ?? '-')} duplicate dropped, ${esc(read.out_of_order ?? '-')} out of order. Price flags for the manager: ${(read.flags || []).length}.</p></div>`;
}
/** @param {any} b */
export const briefText = (b) =>
  `<div class="brief">${b.en.map((/** @type {string} */ p) => `<p>${esc(p)}</p>`).join('')}</div>`;

const RESULT_SHOWN = 400; // characters of a query's result
/** @param {any} a the answer of GET /api/audit/{run} */
export function auditQueries(a) {
  /** @param {any} q @param {string} result */
  const query = (q, result) =>
    `<article class="pane"><h4>${esc(q.name)}</h4>${result}<pre>${esc(q.cypher)}</pre></article>`;
  const red = a.red_lines.map((/** @type {any} */ q) => {
    const result = JSON.stringify(q.result);
    return query(q, `<code>${esc(result.slice(0, RESULT_SHOWN))}${result.length > RESULT_SHOWN ? ' …' : ''}</code>`);
  });
  const own = a.queries.map((/** @type {any} */ q) => query(q, q.rows == null ? '' : `<p>${esc(q.rows)} rows</p>`));
  return `<h3>Red lines, as Cypher over Relate (order ${esc(a.po)})</h3>${red.join('')}<h3>Queries the workflow runs</h3>${own.join('')}`;
}

// ---------- the live run ----------
/** @param {any} s the answer of GET /api/live */
export function liveText(s) {
  const states = Object.values(s.lines || {});
  const ordered = states.filter((x) => x === 'ordered' || x === 'repaired').length;
  return [
    s.run,
    `${ordered} of ${states.length} lines ordered`,
    s.asked?.length ? `waiting for the manager: line ${s.asked.join(', ')}` : '',
    s.crash_line ? `killed after line ${s.crash_line}` : '',
    s.restarts?.length ? 'restarted' : '',
    s.running ? '' : s.completed ? 'done' : 'ended',
    s.error,
  ]
    .filter(Boolean)
    .join(' · ');
}
/** Which code this console runs, its clock, and what the suppliers got twice in the live run.
 * @param {any} s the answer of GET /api/live */
export const stripText = (s) =>
  [
    s.commit ? `commit ${String(s.commit).slice(0, 7)}` : '',
    s.utc ? `${String(s.utc).slice(0, 19).replace('T', ' ')} UTC` : '',
    s.run && s.duplicates ? `${s.duplicates.length} orders sent twice` : '',
  ]
    .filter(Boolean)
    .join(' · ');
