// One question to a person as a card. The three pages give it the same fields, so a question looks and
// works the same on the phone, in the console and on the public page.
import { clock, esc } from './ui.js';

/**
 * @typedef {{ id: string, text: string, small?: string, quiet?: boolean }} Action
 * @typedef {{
 *   id?: string, head?: string, line?: number | string | null, title: string, who?: string,
 *   answerBy?: string | null, facts?: [string, string][], rules?: string[], actions?: Action[],
 * }} Question
 */

/** @param {Action} action */
const button = ({ id, text, small, quiet }) =>
  `<button class="qbtn${quiet ? ' quiet' : ''}" data-act="${esc(id)}">${esc(text)}${small ? ` <small>${esc(small)}</small>` : ''}</button>`;

/** @param {Question} q */
export function cardHtml(q) {
  const head = [q.head, q.line == null ? '' : `line ${q.line}`].filter(Boolean).join(' · ');
  const by = q.answerBy ? clock(q.answerBy) : '';
  const facts = (q.facts || []).map(([name, value]) => `<span>${esc(name)}<b>${esc(value)}</b></span>`).join('');
  return `<section class="qcard"${q.id ? ` data-ask="${esc(q.id)}"` : ''}>
    ${q.who ? `<p class="qfor">${esc(q.who)}</p>` : ''}
    ${head || by ? `<p class="qhead"><span>${esc(head)}</span>${by ? `<span class="qby">Answer by <time datetime="${esc(q.answerBy)}">${esc(by)}</time></span>` : ''}</p>` : ''}
    <h2 class="qtitle">${esc(q.title)}</h2>
    ${facts ? `<div class="qfacts">${facts}</div>` : ''}
    ${(q.rules || []).map((rule) => `<p class="qrule">${esc(rule)}</p>`).join('')}
    ${q.actions?.length ? `<div class="qacts">${q.actions.map(button).join('')}</div>` : ''}
  </section>`;
}
