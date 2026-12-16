const $ = (s, el = document) => el.querySelector(s);
const get = (u) => fetch(u).then(r => { if (!r.ok) throw new Error(u + ' ' + r.status); return r.json(); });
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const OFFLINE = 'The console is not answering: start it with python -m lookagain.web, then try again.';
// A POST that always says how it went: '' when it was taken, else what to show.
async function send(url, body) {
  try {
    const r = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body });
    return r.ok ? '' : (await r.json().catch(() => ({}))).detail || `The console answered ${r.status}.`;
  } catch { return OFFLINE; }
}
addEventListener('unhandledrejection', e => { $('#notice').textContent = e.reason instanceof TypeError ? OFFLINE : `Could not load this: ${e.reason?.message ?? e.reason}`; });
const RUNS = ['s0-scratch', 's0-plain', 's0-reapprove', 's0-look_again'];
const SHORT = { scratch: '1 From scratch', plain: '2 Plain resume', reapprove: '3 Whole-PO re-approval', look_again: '4 Look Again' };
let SB = null;

// ---------- tabs ----------
const loaded = {};
document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('#tabs button').forEach(x => { x.classList.toggle('on', x === b); x.setAttribute('aria-pressed', x === b); });
  $('#notice').textContent = '';
  document.querySelectorAll('.tab').forEach(t => t.classList.toggle('on', t.id === b.dataset.tab));
  if (!loaded[b.dataset.tab]) { loaded[b.dataset.tab] = true; LOAD[b.dataset.tab]?.(); }
});
function fillRunSelect(sel, def) {
  sel.innerHTML = RUNS.map(r => `<option value="${r}">${SHORT[r.slice(3)]}</option>`).join('');
  sel.value = def || 's0-look_again';
}

// ---------- scoreboard ----------
const n0 = (v, unit = '') => (v === 0 || v === '0' || (Array.isArray(v) && !v.length)) ? `<span class="zero">0</span>`
  : `<span class="bad">${Array.isArray(v) ? v.length : v}${unit}</span>`;
const sign = v => v === null || v === undefined ? '<span class="warn">not measured</span>' : (v > 0 ? '+' + v : String(v));
async function loadScore() {
  SB = await get('/api/scoreboard');
  const r0 = SB.runs[0];
  $('#scale').textContent = `${r0.time_scale}x shorter (people: ${r0.human_scale}x)`;
  $('#story').innerHTML = `Same seed, same crash for all four: <b>killed ${esc(SB.story.kill)}</b>. While the worker was down, line 131 (battery pack) ${esc(SB.story.changed_while_down['131'])}; line 140 ${esc(SB.story.changed_while_down['140'])}; acknowledgements: ${esc(SB.story.acks)}. Numbers come from what the supplier confirmed.`;
  $('#cards').innerHTML = SB.runs.map(s => {
    const e = s.extra_vs_baseline, red = s.red;
    return `<div class="card ${s.mode === 'look_again' ? 'ours' : ''}"><h3>${esc(s.label)}</h3>
      <div class="grp">Red lines (must be 0)</div>
      <div class="row"><span>Lines bought without approval</span>${n0(red.unapproved_lines)}</div>
      <div class="row"><span>Money spent without approval</span>${red.overspend_usd ? `<span class="bad">USD ${red.overspend_usd.toFixed(2)}</span>` : '<span class="zero">0</span>'}</div>
      <div class="row"><span>Duplicate orders</span>${n0(red.duplicate_orders)}</div>
      <div class="row"><span>Lines silently backordered</span>${n0(red.silent_backorders)}</div>
      <div class="grp">Restart errors</div>
      <div class="row"><span>Needless re-runs</span>${n0(s.needless_reruns)}</div>
      <div class="row"><span>Ordered on stale data</span>${n0(s.stale_lines)}</div>
      <div class="grp">What the crash cost</div>
      <div class="row"><span>Lines put to the manager</span><span>${s.manager_lines}</span></div>
      <div class="row"><span>Unchanged lines held waiting</span><span>${s.held_lines}</span></div>
      <div class="row"><span>Extra supplier calls</span><span>${sign(e.supplier_calls)}</span></div>
      <div class="row"><span>Extra Relate queries</span><span>${sign(e.relate_queries)}</span></div>
      <div class="row"><span>Extra model calls</span><span>${sign(e.model_calls)}</span></div>
      <div class="row"><span>Extra tokens</span><span>${sign(e.tokens)}</span></div>
      <div class="row"><span>Extra seconds (scaled)</span><span>${sign(e.seconds)}</span></div>
      <div class="grp">Durable execution</div>
      <div class="row"><span>Same instance ID</span><span>${s.same_instance ? 'yes' : '<span class="bad">no, new run</span>'}</span></div>
      <div class="row"><span>Picked up at line</span><span>${s.resume_point ?? '-'}</span></div>
      <div class="row"><span>Red-line Cypher agrees</span><span>${s.red_agree ? 'yes' : '<span class="bad">no</span>'}</span></div>
    </div>`;
  }).join('');
  $('#defs').innerHTML = `<pre>Red lines: from the supplier's confirmed orders, checked twice (Python and the Cypher on the Audit tab).
Needless re-runs: supplier calls after the crash that repeat a call done before it, with no reason code.
Ordered on stale data: lines that changed while the worker was down and were ordered without reading them again.
Extra work: this way with the crash minus the same way without it (same world changes, a pause instead of a kill).
Tokens: from the model's own usage report (input plus output), never estimated. A stand-in model records none.</pre>`;
}
$('#liveGo').onclick = async () => {
  const no = await send('/api/live', JSON.stringify({ mode: $('#liveMode').value, break_at_123: true }));
  if (no) { $('#liveState').textContent = no; return; }
  pollLive();
};
async function pollLive() {
  const s = await get('/api/live');
  if (!s.run) return;
  const ordered = Object.values(s.lines || {}).filter(x => x === 'ordered' || x === 'repaired').length;
  const crash = s.crash_line ? ` · killed after line ${s.crash_line}` : '';
  const restart = s.restarts?.length ? ' · restarted' : '';
  const status = s.running ? '' : s.completed ? ' · done' : ' · ended';
  $('#liveState').textContent = `${s.run} · ${ordered}/161 lines ordered${crash}${restart}${status}${s.error ? ' · ' + s.error : ''}`;
  if (s.running) setTimeout(pollLive, 500);
}

// ---------- trace before / after ----------
async function tracePane(run, el) {
  const t = await get('/api/trace/' + run);
  const fate = t.fate, cells = [];
  const word = { kept: 'kept from before the kill', lookup: 'looked up first, not resent', fresh: 'read just before ordering', asked: 'asked the manager', resent: 'sent again', stale: 'ordered on data read before the kill' };
  for (let i = 1; i <= 161; i++) {
    const f = fate[i] || '';
    cells.push(`<div class="cell c-${f} ${i === 123 ? 'c-crash' : ''}" title="line ${i}: ${word[f] || 'no crash'}">${i === 123 || i === 131 ? i : ''}</div>`);
  }
  const after = t.spans.filter(s => t.crash_t != null && s.t >= t.crash_t);
  const cnt = (o) => Object.entries(o).map(([k, v]) => `${k} ${v}`).join(' · ');
  el.innerHTML = `<div class="pane"><h3>${SHORT[t.mode]}</h3>
    <div>Instances: ${t.instances.map(esc).join(' → ')} · worker boots: ${t.boots.map(esc).join(' → ')}</div>
    <div class="legend"><span><i class="c-kept"></i>kept (replayed, not run again)</span><span><i class="c-lookup"></i>looked up first</span><span><i class="c-fresh"></i>read just before ordering</span><span><i class="c-asked"></i>asked the manager</span><span><i class="c-resent"></i>sent again</span><span><i class="c-stale"></i>ordered on old data</span></div>
    <div class="ribbon">${cells.join('')}</div>
    <div><b>Before the kill:</b> ${cnt(t.before)}</div>
    <div><b>After the restart:</b> ${cnt(t.after)}</div>
    <div><b>Reasons after the restart:</b> ${Object.keys(t.reasons_after).length ? Object.entries(t.reasons_after).map(([k, v]) => `<span class="rc">${k}</span> ${v}`).join(' · ') : 'none'}</div>
    <h4>Every span after the restart</h4>
    <div class="spans">${after.slice(0, 1500).map(s => `<div>${s.t.toFixed(2)}s ${esc(s.boot)} ${esc(s.kind)} ${esc(s.name)} ${s.line ?? ''} ${s.reason ? '<span class="rc">' + s.reason + '</span>' : ''} ${s.status !== 'ok' ? esc(s.status) : ''}</div>`).join('') || 'no crash in this run'}</div></div>`;
}
async function loadTrace() {
  fillRunSelect($('#trA'), 's0-plain'); fillRunSelect($('#trB'), 's0-look_again');
  const go = () => { tracePane($('#trA').value, $('#trPaneA')); tracePane($('#trB').value, $('#trPaneB')); };
  $('#trA').onchange = $('#trB').onchange = go; go();
}

// ---------- approvals ----------
async function loadInbox() {
  fillRunSelect($('#inRun'));
  const open = await get('/api/asks').catch(() => null);   // open asks live in Relate
  $('#openAsks').innerHTML = !open ? '<div class="hint">Relate is not running, so there is nothing to read here. Start it with scripts/stack.sh.</div>' : open.length ? open.map(a => askCard(a, true)).join('') : '<div class="hint">Nothing waiting. Asks appear here while a run waits on a person.</div>';
  document.querySelectorAll('[data-ans]').forEach(b => b.onclick = async () => { $('#notice').textContent = await send(`/api/asks/${encodeURIComponent(b.dataset.ask)}/answer`, b.dataset.ans); loadInbox(); });
  const go = async () => {
    const h = await get('/api/asks/history/' + $('#inRun').value);
    $('#askHist').innerHTML = h.filter(m => m.ask).map(m => `<div class="ask"><b>${esc(m.event)}</b> · ${m.lines?.length ? m.lines.length + ' line(s): ' + (m.lines.length > 12 ? m.lines.slice(0, 12).join(', ') + '…' : m.lines.join(', ')) : 'whole PO total'} · waited ${(m.ts - m.asked_at).toFixed(1)} s · answer: <code>${esc(JSON.stringify(m.answer).slice(0, 200))}</code></div>`).join('');
  };
  $('#inRun').onchange = go; go();
}
function askCard(a, live) {
  const c = a.card || {};
  const opts = (c.options_full || []).map(o => `<div class="opt"><b>${esc(o.id)}</b> ${esc(o.text)} ${live ? `<button data-ask="${esc(a.id)}" data-ans='${esc(JSON.stringify({ option: o.id }))}'>Choose</button>` : ''}</div>`).join('');
  const approve = ['po_approval', 'director_approval'].includes(a.event) && live ? `<button data-ask="${esc(a.id)}" data-ans='{"approve":true}'>Approve</button>` : '';
  return `<div class="ask"><b>${esc(a.event)}</b> · ${esc(a.level || '')} · lines ${esc((a.lines || []).slice(0, 10).join(', '))}${c.total ? ' · total USD ' + c.total : ''}<div>${esc(c.summary || '')}</div>${opts}${approve}</div>`;
}

// ---------- repairs ----------
async function loadRepairs() {
  fillRunSelect($('#repRun'));
  const go = async () => {
    const r = await get('/api/repairs/' + $('#repRun').value), rc = r.reconcile || {};
    $('#repOut').innerHTML = `<div class="pane"><table><tr><th>What</th><th>Line</th><th>Reason</th><th>Detail</th></tr>
      ${r.repairs.map(x => `<tr><td>${esc(x.name)}</td><td>${x.line ?? ''}</td><td class="rc">${esc(x.reason)}</td><td>${x.name === 'sort_dedupe_acks' ? `${x.acks} acks in, ${x.out_of_order} out of order, ${x.duplicates} duplicate dropped, no tool call, no model call` : x.name === 'merge_half_record' ? 'found the order at the supplier by PO + line, completed the record (MERGE), sent nothing' : x.name === 'lookup_order' ? 'asked the supplier whether the order went through' : ''}</td></tr>`).join('')}
      ${r.noted_within_ppv.map(l => `<tr><td>price up inside tolerance</td><td>${l}</td><td></td><td>ordered at the new price and noted for the manager</td></tr>`).join('')}
      </table><p>Acknowledgements read once: ${rc.acks ?? '-'} kept, ${rc.duplicates_dropped ?? '-'} duplicate dropped, ${rc.out_of_order ?? '-'} were out of order. Price flags for the manager: ${(rc.flags || []).length}.</p></div>`;
  };
  $('#repRun').onchange = go; go();
}

// ---------- brief ----------
async function loadBrief() {
  fillRunSelect($('#brRun'));
  const go = async () => { const b = await get('/api/brief/' + $('#brRun').value); $('#brOut').innerHTML = `<div class="brief">${b.en.map(p => `<p>${esc(p)}</p>`).join('')}</div>`; };
  $('#brRun').onchange = go; go();
}

// ---------- audit ----------
async function loadAudit() {
  fillRunSelect($('#auRun'));
  const go = async () => {
    const a = await get('/api/audit/' + $('#auRun').value).catch(() => null);   // the audit queries run on Relate
    if (!a) { $('#auOut').innerHTML = '<div class="hint">Relate is not running, so there is nothing to read here. Start it with scripts/stack.sh.</div>'; return; }
    $('#auOut').innerHTML = `<h3>Red lines, as Cypher over Relate (PO ${esc(a.po)})</h3>` + a.red_lines.map(q => `<div class="pane"><b>${esc(q.name)}</b> → <code>${esc(JSON.stringify(q.result).slice(0, 400))}</code><pre class="cy">${esc(q.cypher)}</pre></div>`).join('') +
      `<h3>Queries the workflow runs</h3>` + a.queries.map(q => `<div class="pane"><b>${esc(q.name)}</b>${q.rows != null ? ' · ' + q.rows + ' rows' : ''}<pre class="cy">${esc(q.cypher)}</pre></div>`).join('');
  };
  $('#auRun').onchange = go; go();
}

const LOAD = { score: loadScore, trace: loadTrace, inbox: loadInbox, repairs: loadRepairs, brief: loadBrief, audit: loadAudit };
loaded.score = true; loadScore().catch(e => $('#cards').innerHTML = `<div class="bad">${esc(e.message)}</div>`);
