// The questions of a run, turned into the fields of the shared card (demo/shared/card.js).

/** @typedef {import('../../demo/shared/card.js').Question} Question */
/** @typedef {import('../../demo/shared/card.js').Action} Action */

const NONE = '–';
/** @param {unknown} value */
export const usd = (value) => {
  if (value == null) return NONE;
  const cents = Number.isInteger(Number(value)) ? 0 : 2;
  const amount = Number(value).toLocaleString('en-US', { minimumFractionDigits: cents, maximumFractionDigits: 4 });
  return `USD ${amount}`; // a small part can cost less than a cent, so up to four places
};
/** @param {unknown} value */
const shown = (value) => String(value ?? NONE);
const SUPPLIERS = { dk: 'primary supplier', alt: 'second approved supplier' };
/** The name of a fact, with the supplier it is about when the question names one.
 * @param {string} label @param {{ dist?: string, supplier?: string } | null} [about] */
const from = (label, about) => {
  const supplier = about?.supplier || SUPPLIERS[about?.dist];
  return supplier ? `${label} · ${supplier}` : label;
};

/** The options code wrote on the card. Doing nothing yet is the quiet one.
 * @param {any[]} options @returns {Action[]} */
const choices = (options) =>
  (options || []).map((o) => ({
    id: o.id,
    text: o.text,
    small: o.extra_usd > 0 ? `${usd(o.extra_usd)} more than approved` : '',
    quiet: ['skip', 'start_later'].includes(o.id),
  }));
/** @type {Action[]} */
const SIGNATURE = [
  { id: 'sign', text: 'Sign' },
  { id: 'refuse', text: 'Do not sign', quiet: true },
];

/** The lines ordered in more pieces than the build needs, one fact each; many lines become one fact.
 * @param {{ line: number, need: number, qty: number, extra_usd: number }[] | null} [lines]
 * @returns {[string, string][]} */
function minimums(lines) {
  if (!lines?.length) return [];
  const extra = lines.reduce((sum, x) => sum + x.extra_usd, 0);
  if (lines.length > 3) return [[`Minimum order above the need, ${lines.length} lines`, `${usd(extra)} more`]];
  return lines.map((x) => [
    `Line ${x.line}, minimum order`,
    `${x.qty.toLocaleString('en-US')} pieces, needs ${x.need.toLocaleString('en-US')}, ${usd(x.extra_usd)} more`,
  ]);
}

/** @param {{ extra_usd?: number | null }} ask @returns {[string, string][]} */
const difference = ({ extra_usd: extra }) =>
  extra ? [[extra > 0 ? 'More than approved' : 'Less than approved', usd(Math.abs(extra))]] : [];
/** @param {{ qty: number, unit_price: number }} order */
export const priced = (order) => `${order.qty.toLocaleString('en-US')} × ${usd(order.unit_price)}`;
/** The minimum orders that the list of changed lines does not show already. @param {any} ask */
const otherMinimums = (ask) => {
  const listed = new Set((ask.moved || []).map((x) => x.line));
  return minimums(ask.minimum_orders?.filter((x) => !listed.has(x.line)));
};
/** The changed lines as facts, for the console: approved, then now. @param {any[]} [lines] @returns {[string, string][]} */
const movedFacts = (lines) =>
  (lines || []).map((x) => {
    /** @param {any} o */
    const at = (o) => `${priced(o)}, ${SUPPLIERS[o.dist] || o.dist}`;
    const now = x.now.map(at).join(' and ') || 'not ordered';
    return [`Line ${x.line} changed`, [`${at(x.approved)} → ${now}`, ...(x.why || [])].join(' · ')];
  });

/** @param {any} ask @returns {Question} */
function signature(ask) {
  const second = ask.event === 'director_line';
  const summary = ask.package_summary;
  /** @type {[string, string][]} */
  const facts = summary
    ? [
        ['Lines', shown(summary.lines)],
        ['Compared', shown(summary.compared_lines)],
        ['One supplier only', shown(summary.sole_source_lines)],
      ]
    : [];
  for (const [name, record] of Object.entries(summary?.suppliers || {})) {
    facts.push([
      `${SUPPLIERS[name] || name}, ${shown(record.deliveries)} deliveries`,
      `${shown(record.on_time_pct)}% on time`,
    ]);
  }
  facts.push(...otherMinimums(ask));
  facts.push(...difference(ask));
  return {
    head: second ? 'Second signature' : askName(ask.event),
    line: second ? ask.line : null,
    title: second ? ask.choice : `The whole order, ${usd(ask.total)}`,
    facts,
    actions: SIGNATURE,
  };
}

/** @param {any} ask @returns {Question} */
function late(ask) {
  const d = ask.delivery || {};
  return {
    title: ask.title,
    facts: [
      [from('Arrives', d), `week ${shown(d.eta_week)}`],
      ['Build starts', `week ${shown(d.start_week)}`],
    ],
    actions: choices(ask.options),
  };
}

/** @param {any} ask @returns {Question} */
function unknown(ask) {
  return {
    title: ask.title,
    facts: ask.order?.qty
      ? [
          [from('Sent', ask.order), `${ask.order.qty} × ${usd(ask.order.unit_price)}`],
          ['Answer', 'none · not found'],
        ]
      : [],
    rules: [ask.note].filter(Boolean),
    actions: choices(ask.options),
  };
}

/** @param {any} ask @returns {Question} */
function changed(ask) {
  const { approved, now } = ask;
  return {
    title: ask.title,
    facts: [
      [from('Approved', approved), `${usd(approved?.unit_price)} × ${shown(approved?.qty)}`],
      [
        from('Now', now),
        now?.unit_price == null ? 'no confirmed price' : `${usd(now.unit_price)} · ${shown(now.stock)} in stock`,
      ],
      ...(ask.placed || []).map(
        (p) =>
          /** @type {[string, string]} */ ([
            from(p.confirmed ? 'Ordered already' : 'Sent, not confirmed', p),
            shown(p.qty),
          ]),
      ),
    ],
    rules: [ask.rule || []].flat(),
    actions: choices(ask.options),
  };
}

const KINDS = { sign: signature, late, unknown };
/** One question of GET /api/inbox as the fields of a card. @param {any} ask @returns {Question} */
export function question(ask) {
  return {
    id: ask.id,
    head: ask.part || '',
    line: ask.line,
    answerBy: ask.answer_by,
    who: ask.escalated
      ? `For the ${ask.for}: nobody answered in time`
      : ask.can_answer === false
        ? `Waits for the ${ask.for}`
        : '',
    ...(KINDS[ask.kind] || changed)(ask),
    ...(ask.can_answer === false ? { actions: [] } : {}),
  };
}

/** Whether the whole order is approved again: its changed lines are shown first. @param {any} ask */
export const signsAgain = (ask) => ['po_reapproval', 'director_reapproval'].includes(ask.event);
/** Whether the question is a signature on the whole order, which has a list of lines to open. @param {any} ask */
export const signsAll = (ask) => ['po_approval', 'director_approval'].includes(ask.event) || signsAgain(ask);

/** What the pressed button sends. @param {string} action */
export const replyTo = (action) =>
  action === 'sign' ? { approve: true } : action === 'refuse' ? { approve: false } : { option: action };

const NAMES = {
  po_approval: 'Approve the order',
  director_approval: 'Second signature on the order',
  director_line: 'Second signature on one line',
  po_reapproval: 'Approve the whole order again',
  director_reapproval: 'Second signature on the whole order',
  decision: 'A line changed',
  replan: 'A part will be late',
};
/** The plain name of a question. @param {string} event */
export function askName(event) {
  if (NAMES[event]) return NAMES[event];
  if (String(event).startsWith('unknown_')) return 'An order got no answer';
  if (String(event).startsWith('ack_review_')) return 'A confirmation to check';
  return event;
}
/** What the person answered. @param {any} answer */
export function answerText(answer) {
  if (!answer) return 'no answer';
  const who = answer.by ? ` (${answer.by})` : '';
  if (answer.option) return `chose ${answer.option}${who}`;
  return (answer.approve ? 'signed' : 'did not sign') + who;
}
/** @param {number[]} lines */
const which = (lines) => (lines.length > 10 ? `${lines.length} lines` : lines.length ? `line ${lines.join(', ')}` : '');
/** One open question of GET /api/asks (the full record of the order) as the fields of a card.
 * @param {any} ask @returns {Question} */
export function openQuestion(ask) {
  const card = ask.card || {};
  const signs = ['po_approval', 'director_approval', 'director_line', 'po_reapproval', 'director_reapproval'].includes(
    ask.event,
  );
  const facts = /** @type {[string, string][]} */ (card.total ? [['Total', usd(card.total)]] : []);
  if (card.moved) facts.push(...difference(card));
  facts.push(...movedFacts(card.moved), ...otherMinimums(card));
  return {
    id: ask.id,
    head: [askName(ask.event), which(ask.lines || [])].filter(Boolean).join(' · '),
    who: ask.level ? `For the ${ask.level}` : '',
    answerBy: ask.answer_by,
    title: card.title || card.summary || askName(ask.event),
    facts,
    actions: signs ? SIGNATURE : choices(card.options_full),
  };
}
