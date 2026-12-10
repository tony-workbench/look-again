// Look Again, static demo. Every number on this page is read from data/*.json, which
// scripts/build_demo.py writes from the recorded runs. Nothing here calls a service.

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const cache = {};
const get = (name) => cache[name] ??= fetch('data/' + name).then(r => { if (!r.ok) throw new Error(name + ' ' + r.status); return r.json(); });
const RUNS = ['s0-scratch', 's0-plain', 's0-reapprove', 's0-look_again'];

// ---------- the bike, put together part by part ----------
// The photo is split into its parts by Seedream 5.5 (scripts/layer_parts.py, then scripts/build_parts.js
// writes img/parts/). The bike starts as a pale outline; when the last line of a piece is ordered, the piece flies in and snaps into place. A line in
// doubt shows a card (what it is, how many, where it goes) with a dotted line to its empty place, which
// glows in the part's own shape.
const VB = [-70, -110, 1940, 1200];
const LINE_PIECE = { 16: 'saddle', 17: 'saddle', 18: 'saddle', 122: 'cockpit', 123: 'cockpit', 124: 'cockpit', 127: 'light_f', 128: 'light_r',
  46: 'fender_f', 48: 'fender_f', 47: 'fender_r', 49: 'fender_r', 57: 'fender_r', 50: 'rack', 51: 'rack', 59: 'rack', 52: 'light_f', 54: 'light_f',
  58: 'light_f', 53: 'light_r', 55: 'light_r', 56: 'wheel_f', 136: 'wheel_f', 138: 'wheel_f', 143: 'wheel_f', 146: 'wheel_f', 149: 'wheel_f',
  140: ['wheel_f', 'wheel_r'], 141: ['wheel_f', 'wheel_r'], 142: ['wheel_f', 'wheel_r'], 148: ['wheel_f', 'wheel_r'] };
const KIND_PIECE = { frame: 'frame', cockpit: 'cockpit', brakes: 'brake_f', drivetrain: 'drive', accessories: 'rack', electrical: 'battery', wheels: 'wheel_r' };
const BOX = { fasteners: 'Screws and bolts', labels: 'Labels and manual', packaging: 'Packaging', 'final assembly': 'Assembly supplies' };
const DONE = (v) => !['not_ordered', 'pending', 'asked', undefined].includes(v);
let P = null, ASM = { done: {} };
const lineOf = (ln) => D.boards.look_again.lines.find(x => x.line === ln);
const piecesOf = (ln) => { const v = LINE_PIECE[ln] ?? KIND_PIECE[lineOf(ln)?.kind]; return v == null ? [] : [].concat(v); };
async function asmInit() {
  P = await (await fetch('img/parts/parts.json')).json();
  const back = P.order || P.pieces.map(p => p.id);   // drawn back to front: a wheel behind its fender
  P.lines = {}; for (const l of D.boards.look_again.lines) for (const id of piecesOf(l.line)) (P.lines[id] ||= []).push(l.line);
  const img = (id, cls = '') => `<image href="img/parts/${id}.webp" width="${P.w}" height="${P.h}" class="${cls}"/>`;
  $('#rpPhoto').innerHTML = `<svg id="asm" viewBox="${VB.join(' ')}" role="img" aria-label="The EB-1 e-bike, put together part by part as its parts are ordered">
    <defs>${['att', 'ok'].map(k => `<filter id="glow-${k}" x="-10%" y="-10%" width="120%" height="120%"><feMorphology in="SourceAlpha" operator="dilate" radius="5" result="m"/><feGaussianBlur in="m" stdDeviation="7" result="b"/><feFlood class="fl-${k}"/><feComposite in2="b" operator="in" result="c"/><feComposite in="c" in2="SourceAlpha" operator="out"/></filter>`).join('')}</defs>
    ${img('bike', 'ghost')}<g id="asmSlots"></g>
    ${back.map(id => P.pieces.find(p => p.id === id)).map(p => `<g class="pc" id="pc-${p.id}" style="transform:translate(${p.off[0]}px,${p.off[1]}px)">${img('piece-' + p.id)}</g>`).join('')}
    <g id="asmLinks"></g><g id="asmTags"></g></svg><div id="rpPins"></div><div class="inbox" id="rpBox"></div>`;
}
// As a piece snaps on, its name shows next to it for a moment.
function tag(p) {
  const [x0, y0, x1] = p.box, w = p.name.length * 19 + 40, g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
  g.setAttribute('class', 'tag'); g.setAttribute('transform', `translate(${Math.min(VB[0] + VB[2] - w, Math.max(VB[0], (x0 + x1) / 2 - w / 2))},${Math.max(VB[1] + 4, y0 - 70)})`);
  g.innerHTML = `<rect width="${w}" height="54" rx="27"/><text x="${w / 2}" y="37">${esc(p.name)}</text>`;
  $('#asmTags').append(g); setTimeout(() => g.remove(), 1400);
}
// map: line -> state; focus: line -> 'pending' | 'asked' | 'repaired' (and, live, orders: line -> order ids)
function paintAsm(map, focus = {}) {
  if (!P) return;
  const ent = Object.entries(focus).filter(([l]) => l !== 'orders');
  const hold = new Set(ent.filter(([, v]) => v !== 'repaired').flatMap(([l]) => piecesOf(+l)));
  const fixed = new Set(ent.filter(([, v]) => v === 'repaired').flatMap(([l]) => piecesOf(+l)));   // found at the supplier: it goes on now
  // A piece in doubt waits inside its card (top left of the picture), so it flies to the bike from there.
  const CARD = [VB[0] + VB[2] * .17, VB[1] + VB[3] * .1];
  const snapped = [];
  for (const p of P.pieces) {
    const ls = P.lines[p.id] || [], all = ls.length && ls.every(l => DONE(map[l])), held = hold.has(p.id), home = (all || fixed.has(p.id)) && !held;
    const [x0, y0, x1, y1] = p.box, [x, y] = home ? [0, 0] : held ? [CARD[0] - (x0 + x1) / 2, CARD[1] - (y0 + y1) / 2] : p.off, el = $('#pc-' + p.id);
    el.style.transform = `translate(${x}px,${y}px)`;
    el.style.opacity = home ? 1 : 0;   // not ordered yet: only its pale outline on the bike shows
    if (home && !ASM.done[p.id]) { el.classList.remove('snap'); void el.getBBox(); el.classList.add('snap'); snapped.push(p); }
    ASM.done[p.id] = home;
  }
  if (!ent.length && snapped.length <= 2) snapped.forEach(tag);   // a jump to the end snaps everything at once: no names then
  // One card at a time, so cards never cover each other: the part that needs attention first.
  // Its place on the bike is marked; a dotted line runs from the card to that place.
  const att = ent.find(([, v]) => v !== 'repaired'), [card, st] = att || ent[ent.length - 1] || [];
  const slots = ent.map(([l, s]) => { const p = P.pieces.find(x => x.id === piecesOf(+l)[0]); if (!p) return '';
    const k = s === 'repaired' ? 'ok' : 'att';   // the empty place, in the part's own shape
    return `<image class="slot ${k}" href="img/parts/piece-${p.id}.webp" width="${P.w}" height="${P.h}" filter="url(#glow-${k})"/>`; });
  $('#asmSlots').innerHTML = slots.join(''); $('#asmLinks').innerHTML = ''; $('#rpPins').innerHTML = '';
  const ln = card && lineOf(+card), id = card && piecesOf(+card)[0], p = id && P.pieces.find(x => x.id === id);
  if (ln && p) {
    const W = { pending: 'Sent, but no answer recorded', asked: 'Changed while it was down: waiting for the manager', repaired: 'Already ordered (order #{o}), not ordered again' };
    const order = focus.orders ? (focus.orders[card] || [])[0] : D.s?.orders?.find(o => o.line === +card)?.order_id;
    $('#rpPins').innerHTML = `<div class="part ${st === 'repaired' ? 'ok' : 'att'}">
      <img src="img/parts/close-${id}.webp" alt=""><div><b>${esc(ln.name)} <i>×${ln.qty}</i></b><small>goes on: ${esc((ln.designators || [])[0] || p.name.toLowerCase())}</small>
      <span>${W[st].replace('{o}', order ?? '')}</span></div></div>`;
    if (st !== 'repaired') {   // the line starts at the card edge nearest the empty place
      const svg = $('#asm').getBoundingClientRect(), c = $('#rpPins .part').getBoundingClientRect(), k = VB[2] / svg.width;
      const [x0, y0, x1, y1] = p.box, tx = (x0 + x1) / 2, ty = (y0 + y1) / 2;
      const cx = Math.max(c.left, Math.min(c.right, svg.left + (tx - VB[0]) / k)), cy = c.top >= svg.bottom - 2 ? svg.bottom : c.bottom;   // on a phone the card sits under the picture
      $('#asmLinks').innerHTML = `<line class="link" x1="${(cx - svg.left) * k + VB[0]}" y1="${(cy - svg.top) * k + VB[1]}" x2="${tx}" y2="${ty}"/>`;
    }
  }
  // parts with no place on the bike: they go in the box
  $('#rpBox').innerHTML = '<p>In the box</p>' + Object.entries(BOX).map(([kind, name]) => {
    const ls = D.boards.look_again.lines.filter(x => x.kind === kind), n = ls.filter(x => DONE(map[x.line])).length;
    return `<span class="${n === ls.length ? 'full' : ''}">${name} <b>${n}/${ls.length}</b></span>`; }).join('');
  $('#rpPhoto').classList.toggle('complete', P.pieces.every(p => ASM.done[p.id]));
}

// ---------- replay: the recorded run, step by step, as a picture ----------
// All numbers come from data/replay.json (counted from the run's own trace) and the other
// recorded files.
let D = null, scene = 0, playing = null, anim = null;
function stopAnim() { if (anim) clearTimeout(anim); anim = null; }
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);

// Six steps, one message each, played on a picture of the e-bike the plant builds. The bike
// is put together as its parts are ordered; one card names the part the step is about. Every value comes from the recorded run.
// Three colours only: ordered, needs attention, not yet.
const WORD = { pending: ['att', 'Sent, but no answer recorded'], asked: ['att', 'Waiting for the manager'], repaired: ['ok', 'Already ordered (order #{o}), not ordered again'] };
function paintBike(map, t) {
  paintAsm(map, Object.fromEntries([123, 131].filter(l => WORD[map[l]]).map(l => [l, map[l]])));
  progress(map); clock(t);
}
function clock(t, C = D.r.clock) {
  const X = (v) => (v / C.end * 100).toFixed(2) + '%';
  const now = Math.min(t, C.end), down = (C.restart - C.crash).toFixed(1), pick = C.first_after == null ? '…' : (C.first_after - C.restart).toFixed(2);
  const seg = (a, b, cls) => now > a ? `<i class="${cls}" style="left:${X(a)};width:${X(Math.min(now, b) - a)}"></i>` : '';
  $('#rpClock').innerHTML = `<div class="ck">${seg(0, C.crash, 'w1')}${seg(C.crash, C.restart, 'dn')}${seg(C.restart, C.end, 'w2')}<b class="now" style="left:${X(now)}"></b></div>
    <div class="ckl"><span>${t >= C.restart ? `down <b>${down} s</b> · picked up <b>${pick} s</b> after restarting` : t >= C.crash ? '<b class="bad">down</b>' : 'running'}</span><span>${now.toFixed(0)} s of ${C.end.toFixed(0)} s</span></div>`;
}
function progress(map, board = D.boards.look_again) {
  const lines = D.boards.look_again.lines, done = (l) => !['not_ordered', 'pending', 'asked'].includes(map[l.line]);
  const n = lines.filter(done).length, bikes = n === lines.length && board ? Math.min(...floorRows(board).map(r => r.now)) : 0;
  $('#rpFloor').innerHTML = `<div class="pg"><b>${n}</b><span>of 161 parts ordered</span><div class="bar"><i style="width:${n / 161 * 100}%"></i></div></div>
    <div class="pg"><b class="${bikes === 500 ? 'zero' : ''}">${bikes}</b><span>of 500 bikes can be built</span><div class="bar"><i style="width:${bikes / 5}%"></i></div></div>`;
}
function steps() {
  const s = D.s;
  const o123 = s.orders.find(x => x.line === 123), r131 = s.results['131'];
  const all = (f) => Object.fromEntries(range(1, 161).map(l => [l, f(l)]));
  const before = (l, k) => l <= 122 ? k : l === 123 ? 'pending' : 'not_ordered';
  const after = (l) => l <= 122 ? 'kept' : l === 123 ? 'repaired' : l === 131 ? 'asked' : l === 140 ? 'noted' : 'fresh';
  return [
    { short: 'Ordering parts', status: ['RUNNING', ''], t: 'Ordering the parts for 500 e-bikes', big: `<b>122</b> of 161 parts ordered`,
      enter() { const m = all(() => 'not_ordered'), C = D.r.clock; let l = 0;
        const tick = () => { if (++l > 122) { anim = null; return; } m[l] = 'ordered'; paintBike(m, C.crash * l / 123); anim = setTimeout(tick, 30); }; tick(); } },
    { short: 'Computer goes down', status: ['DOWN', 'down'], t: 'The computer goes down right after the display order goes out', bad: true, big: '500 displays: did the supplier get the order? <b>Nobody knows.</b>',
      enter() { paintBike(all(l => before(l, 'ordered')), D.r.clock.crash); } },
    { short: 'Back where it stopped', status: ['RUNNING AGAIN', 'back'], t: 'It comes back and carries on where it stopped', big: `the parts already ordered stay ordered · <b>nothing</b> is done twice`,
      enter() { paintBike(all(l => before(l, 'kept')), D.r.clock.restart); } },
    { short: 'Displays checked, not reordered', status: ['RUNNING AGAIN', 'back'], t: 'Displays: it asks the supplier before ordering again', big: `order <b>#${o123?.order_id}</b> is there, so it is <b>not</b> ordered again`,
      gate: 123, enter() { paintBike(all(l => l === 123 ? 'repaired' : before(l, 'kept')), D.r.clock.first_after); } },
    { short: 'One question: batteries', status: ['WAITING FOR THE MANAGER', 'back'], t: 'Batteries changed while it was down: one question', big: `only <b>120</b> in stock now · the manager chose: <b>${esc(r131.decision)}</b> between two suppliers`,
      rel: true, enter() { paintBike(all(after), D.r.seconds.ask131); } },
    { short: 'All ordered', status: [s.build ? 'ALL ORDERED' : 'COMPLETED', s.build ? 'back' : 'done'], t: 'Every part ordered: 500 bikes', big: `<b class="zero">0</b> parts bought twice · <b class="zero">0</b> work done twice`, wide: true,
      enter() { paintBike(all(() => 'ordered'), D.r.clock.end); } },
    ...(s.build ? [
      { short: 'Late parts: one card each', status: ['FOLLOWING DELIVERIES', 'back'], t: `${s.build.replans.length} parts would arrive after production starts`, late: true,
        big: s.build.replans.map(x => `line <b>${x.line}</b>: ${esc(x.decision === 'expedite' ? 'expedite' : 'start later')}${x.approvers?.length > 1 ? ' (director signed too)' : ''}`).join(' · ') + ` · each paid <b>once</b>`,
        enter() { paintBike(all(() => 'ordered'), D.r.clock.end); } },
      { short: 'Clear to build', status: ['CLEAR TO BUILD', 'done'], t: 'Every piece is in: production can start', wide: false,
        big: `<b class="zero">${s.build.bikes_buildable}</b> of 500 bikes can be built · production starts in week <b>${s.build.start_week}</b>${s.build.start_week === s.build.start_week_planned ? ', as planned' : ''}`,
        enter() { paintBike(all(() => 'ordered'), D.r.clock.end); } }] : []),
  ];
}
function compare() {
  const usd = (v) => '$' + Math.round(v).toLocaleString('en-US');
  const rows = [['scratch', 'Start over'], ['plain', 'Just carry on'], ['reapprove', 'Re-approve everything'], ['look_again', 'Look Again']].map(([m, n]) => {
    const r = D.sb.runs.find(x => x.mode === m), d = r.red.duplicate_orders, b = Math.min(...floorRows(D.boards[m]).map(x => x.now)), o = r.red.overspend_usd || 0;
    return `<div class="way ${m === 'look_again' ? 'ours' : ''}"><span>${n}</span><b class="${b < 500 ? 'bad' : ''}">${b}</b><i>bikes</i><b class="${d ? 'bad' : 'zero'}">${d}</b><i>bought twice</i><b class="${o ? 'bad' : 'zero'}">${usd(o)}</b><i>spent without approval</i><b>${r.manager_lines}</b><i>re-asked</i></div>`; });
  return `<div class="ways"><p>Same crash, four ways</p>${rows.join('')}</div>`;
}
// What Rulegate answered before an order on this line, and the rule it named (from the run's trace).
const SAID = { do_first: 'Do first', allow: 'Allow', block: 'Block' }, FIRST = { 'order.lookup': 'look the order up', approve: 'ask the manager' };
function gateOf(line, kind) { return (D.s.rules?.[line]?.checks || []).find(c => c.decision === kind); }
function gateCard(line) {
  const c = gateOf(line, 'do_first'); if (!c) return '';
  const r = c.rules[0];
  return `<div class="gate"><p>Rulegate, before resending line ${line}</p><div><b class="att">${SAID[c.decision]}: ${esc(c.first.map(f => FIRST[f] || f).join(', '))}</b>
    <q>${esc(r.text)}</q><small>${esc(r.at)}</small></div></div>`;
}
// Step 7: the late parts, as the tracker followed them (Rulegate's rule 9 and who signed).
function lateCard() {
  const b = D.s.build, p = D.s.package;
  const rows = b.replans.map(x => `<span><em>Line ${x.line}</em>${x.decision === 'expedite' ? `pay to expedite: <b>$${(+x.extra_usd).toLocaleString('en-US')}</b>` : 'start later'} · signed by ${esc((x.approvers || []).join(' and '))} · paid <b>${x.paid}</b>×</span>`);
  const pk = p ? `<span><em>Approved on</em>a package: <b>${p.lines}</b> lines, <b>${p.compared_lines}</b> with offers compared</span>` : '';
  return `<div class="chain"><p>Rule 9: pay to expedite only after the manager's answer for that line, and only once</p><div>${pk}${rows.join('')}</div></div>`;
}
// Step 5: how it knew, as Relate walked it for line 131 (the run's graph, read back by build_demo.py).
function relChain() {
  const w = D.why, rd = w.reads || [], before = rd.find(x => !x.changed), after = rd.find(x => x.changed);
  const ap = (w.approvals || [])[0], ask = (w.asks || []).find(a => a.kind === 'line'), dec = ask && JSON.parse(ask.answer || '{}').option;
  const ord = (w.orders || []).slice().sort((a, b) => b.qty - a.qty);
  // Rulegate's answer as the graph keeps it: a Decision node linked to the rule line it named.
  const gd = (w.decisions || []).find(d => d.decision === 'do_first'), tg = gateOf(131, 'do_first');
  const rule = gd ? (gd.rules || [])[0] : tg && tg.rules[0].at;
  const box = [ap && ['Receipt', `Approved: <b>${ap.qty}</b> at $${ap.unit_price}`], before && ['Offer', `Read before the crash: <b>${before.stock.toLocaleString('en-US')}</b> in stock`],
    after && ['Offer', `Read again after it: <b>${after.stock}</b> in stock`],
    (gd || tg) && ['Decision', `Rulegate: <b>ask the manager</b>${rule ? ` <small>(${esc(rule)})</small>` : ''}`],
    dec && ['Ask', `Asked the manager: <b>${esc(dec)}</b>`],
    ord.length && ['Order', `Ordered: ${ord.map(o => `<b>${o.qty}</b> (#${o.order_id})`).join(' + ')}`]].filter(Boolean);
  return `<div class="chain"><p>How it knew: line 131's path in the run's graph in Relate</p><div>${box.map(([k, x]) => `<span><em>${k}</em>${x}</span>`).join('<i>→</i>')}</div></div>`;
}
// The workflow map, drawn from the run's records (flow.json): the steps in three lanes (before the
// crash, after the restart, the deliveries) with the crash as a red break between them. Each card has
// its count, who did it (dots) and the Durable Workflow pieces it uses (tags). A click opens that step.
const SP = { diagrid: 'Diagrid Catalyst', relate: 'Relate', rulegate: 'Rulegate', crewai: 'CrewAI', nasiko: 'Nasiko' };
const AT = [['read', 'match', 'package', 'approve', 'order'], ['crash'], ['resume'], ['lookup'], ['card'], ['acks', 'done'], ['track', 'late'], ['build']];
const LANES = [['Before the crash', ['read', 'match', 'package', 'approve', 'order']], ['crash'],
  ['After the restart', ['resume', 'lookup', 'card', 'acks', 'done']], ['The deliveries', ['track', 'late', 'build']]];
// One drawing per step, and one small mark per Durable Workflow piece (named once, in the legend).
const svg = (d, cls = '') => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
const PIC = {
  read: '<rect x="5" y="3" width="14" height="18" rx="2"/><path d="M9 8h6M9 12h6M9 16h3"/>',
  match: '<path d="M4 8h13l-3-3M20 16H7l3 3"/>',
  package: '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2.5h6V4M9 13l2 2 4-4.5"/>',
  approve: '<circle cx="10" cy="8" r="3.5"/><path d="M3.5 20c.8-4 3.4-6 6.5-6 1.5 0 2.8.4 3.9 1.3M15 19l2 2 4-4.5"/>',
  order: '<path d="M3 4h2.2l2.2 11h10.8l2-8H6.3"/><circle cx="9" cy="19.5" r="1.4"/><circle cx="17" cy="19.5" r="1.4"/>',
  crash: '<path d="M12 3v8"/><path d="M6.4 6.8a8 8 0 1 0 11.2 0"/>',
  resume: '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4 3.5V7h3.5"/><path d="M12 8v4l2.8 1.8"/>',
  lookup: '<circle cx="10.5" cy="10.5" r="6"/><path d="M20 20l-5-5"/>',
  card: '<rect x="6.5" y="2" width="11" height="20" rx="2.2"/><path d="M9.5 7h5M9.5 10.5h5M10.5 18h3"/>',
  acks: '<circle cx="12" cy="12" r="9"/><path d="M8 12.2l2.8 2.8 5.2-6"/>',
  done: '<path d="M5.5 21V4M5.5 4H17l-2.2 4 2.2 4H5.5"/>',
  track: '<path d="M2.5 6.5h11v9h-11zM13.5 9.5h4.2l3 3v3h-7.2"/><circle cx="6.5" cy="17.5" r="1.7"/><circle cx="17" cy="17.5" r="1.7"/>',
  late: '<circle cx="12" cy="13" r="8"/><path d="M12 8.5V13l3 2M9.5 2.5h5"/>',
  build: '<circle cx="5.5" cy="16" r="3.8"/><circle cx="18.5" cy="16" r="3.8"/><path d="M5.5 16l4-7.5h5.5l3.5 7.5M9.5 8.5l2.6 7.5H5.5M13.5 5.5h2.2l-.7 3"/>',
};
const PIECES = [[/activit/, 'activity', '<path d="M13 3L5.5 13.5h5.5l-1 7.5 7.5-10.5h-5.5z"/>'],
  [/retry policy/, 'retry policy', '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M20 3.5V7h-3.5"/>'],
  [/external event/, 'external event', '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M3.5 7l8.5 6 8.5-6"/>'],
  [/durable timer/, 'durable timer', '<circle cx="12" cy="13.5" r="7"/><path d="M12 13.5V10M9.5 3h5"/>'],
  [/child workflow/, 'child workflow', '<circle cx="6" cy="5.5" r="2"/><circle cx="6" cy="18.5" r="2"/><circle cx="18" cy="12" r="2"/><path d="M6 7.5v9M8 5.5c5.5 0 8 2 8 4.5"/>'],
  [/continue-as-new/, 'continue-as-new', '<path d="M16.5 2.5l3 3-3 3M4 11V9.5a4 4 0 0 1 4-4h11.5M7.5 21.5l-3-3 3-3M20 13v1.5a4 4 0 0 1-4 4H4.5"/>'],
  [/replay/, 'replay from history', '<path d="M11 18.5v-13L4 12zM20 18.5v-13L13 12z"/>'],
  [/output|result returned/, 'workflow output', '<path d="M12 15V3.5M8 7.5l4-4 4 4M4.5 13v5.5A2 2 0 0 0 6.5 20.5h11a2 2 0 0 0 2-2V13"/>']];
const pieces = (d) => PIECES.filter(([re]) => re.test(d || ''));
function flowMap(k) {
  const F = D.f; if (!F) return;
  const on = new Set(AT[k] || []), seen = new Set(AT.slice(0, k).flat()), byId = Object.fromEntries(F.nodes.map(n => [n.id, n]));
  const num = (v) => typeof v === 'number' ? v.toLocaleString('en-US') : esc(v);
  const state = (id) => on.has(id) ? 'on' : seen.has(id) ? 'seen' : '';
  const stepOf = (id) => AT.findIndex(a => a.includes(id));
  const card = (n) => `<li class="${n.kind} ${state(n.id)}"><button data-k="${stepOf(n.id)}" title="${esc(n.label)}: ${esc(n.durable || '')}${n.by.length ? ' · ' + esc(n.by.map(b => SP[b]).join(', ')) : ''}">
      <span class="top"><span class="pic">${svg(PIC[n.id] || '')}</span><span class="dots">${n.by.map(b => `<i class="sp-${b}"></i>`).join('')}</span></span>
      <span class="n"><em>${num(n.n)}</em> ${esc(n.unit)}</span><b>${esc(n.label)}</b>
      ${n.where ? `<span class="where">${svg(PIC.card)} phone</span>` : ''}
      <span class="marks">${pieces(n.durable).map(([, t, d]) => `<i title="${t}">${svg(d)}</i>`).join('')}</span></button></li>`;
  const lanes = LANES.map(([name, ids]) => {
    if (name === 'crash') { const c = byId.crash;
      return `<button class="break ${state('crash')}" data-k="${stepOf('crash')}"><span class="pic">${svg(PIC.crash)}</span><b>${esc(c.label)}</b><span>worker killed · history kept by Catalyst</span></button>`; }
    return `<div class="lane"><span class="lname">${name}</span><ol style="--n:${ids.length}">${ids.map(id => card(byId[id])).join('')}</ol></div>`; }).join('');
  $('#rpFlow').innerHTML = `<p class="flowhead">Dapr Workflow on Diagrid Catalyst · click a step to see it in the run</p><div class="fm">${lanes}</div>
    <div class="legend"><p>${Object.entries(SP).map(([k, v]) => `<span><i class="sp-${k}"></i>${v}</span>`).join('')}</p>
    <p class="pieces">${PIECES.map(([, t, d]) => `<span>${svg(d)}${t}</span>`).join('')}</p></div>`;
  $('#rpFlow').querySelectorAll('[data-k]').forEach(b => b.onclick = () => { stopPlay(); location.hash = 'story/' + (+b.dataset.k + 1); });
  const P = F.proof, S = F.stop;
  const tiles = [[P.decisions_wrong, `of <b>${num(P.decisions)}</b> Rulegate decisions come out different`],
    [P.chain_problems, `breaks in the hash chain of <b>${num(P.records)}</b> trace records`],
    [P.not_covered, `of <b>${num(P.orders)}</b> orders went out without approval`],
    [P.sent_twice, 'orders sent twice'],
    [P.boots, 'workers, <b>one</b> workflow instance', true]];
  if (S) tiles.push([S.duplicates, `bought twice after Stop (<b>${S.paused}</b> paused, back in <b>${S.held_s} s</b>)`]);
  const tick = svg('<circle cx="12" cy="12" r="9"/><path d="M8 12.2l2.8 2.8 5.2-6"/>');
  $('#rpProof').innerHTML = `<p>Made again from the trace alone</p><div>${tiles.map(([v, t, plain]) =>
    `<span class="${plain || !v ? 'good' : 'bad'}">${tick}<em>${num(v)}</em><small>${t}</small></span>`).join('')}</div>`;
}
// Where a person steps in: the manager's phone and the Stop button. What Catalyst and Nasiko hold is in the app cards.
function watchRow() {
  const c = D.s.card131?.card, S = D.f?.stop;
  const chose = D.s.results['131'].decision;
  const tiles = [
    c && `<div class="wt" id="wPhone"><p>The manager's phone</p><div class="phone-card"><b>${esc(c.title)}</b>${c.options.map(o => `<span class="${o.id === chose ? 'pick' : ''}">${esc(o.id)}</span>`).join('')}</div><small>one card, only for the line that changed</small></div>`,
    S && `<div class="wt" id="wStop"><p>The Stop button</p><div class="stopbtn">Stop</div><small>anyone can press it: Catalyst pauses every running workflow until Resume</small></div>`,
  ].filter(Boolean);
  $('#rpWatch').innerHTML = `<p>Where a person steps in</p><div>${tiles.join('')}</div>`;
}
// Proof of use: each app, where the run used it and what it holds for this run (apps.json).
function appsRow() {
  const A = D.apps; if (!A) return;
  const num = (v) => typeof v === 'number' ? v.toLocaleString('en-US') : /^[\d\s\/]+$/.test(String(v)) ? esc(String(v).replace(/\d{4,}/g, d => (+d).toLocaleString('en-US'))) : esc(v);
  const wide = (v) => typeof v === 'string' && !/^[\d\s\/.,$]+$/.test(v) && v.length > 16;
  const rows = (hs) => `<dl>${hs.map(([k, v]) => `<dt class="${wide(v) ? 'long' : ''}">${esc(k)}</dt><dd class="${wide(v) ? 'long' : ''}">${num(v)}</dd>`).join('')}</dl>`;
  $('#rpApps').innerHTML = `<div>${A.map(a => `<div class="app" id="app-${a.id}">
    <h3><i class="sp-${a.id}"></i>${esc(a.name)}</h3>
    <ul class="use">${a.used_for.map(u => `<li>${esc(u)}</li>`).join('')}</ul>
    <small class="src">${esc(a.source || '')}</small>
    ${rows(a.holds.slice(0, 5))}${a.holds.length > 5 ? `<details><summary>${a.holds.length - 5} more records</summary>${rows(a.holds.slice(5))}</details>` : ''}
    ${a.query ? `<code>${esc(a.query)}</code>` : ''}</div>`).join('')}</div>`;
}
function go(i) {
  const S = steps(); scene = Math.max(0, Math.min(S.length - 1, i)); const st = S[scene];
  $('#rpNo').textContent = `${scene + 1} / ${S.length}`;
  $('#rpMsg').textContent = st.t; $('#rpMsg').className = st.bad ? 'bad' : '';
  $('#rpBig').innerHTML = st.big;
  $('#rpWide').innerHTML = st.wide ? compare() : st.rel ? relChain() : st.gate ? gateCard(st.gate) : st.late ? lateCard() : '';

  $('#rpDots').innerHTML = S.map((x, k) => `<li><button class="${k === scene ? 'on' : ''} ${k < scene ? 'seen' : ''} ${k <= scene && x.bad ? 'bad' : ''}" data-k="${k}"><i>${k < scene && !x.bad ? '✓' : k + 1}</i>${esc(x.short)}</button></li>`).join('');
  const stt = st.status; $('#rpStatus').textContent = stt[0]; $('#rpStatus').className = 'status ' + stt[1];
  $('#rpDots').querySelectorAll('[data-k]').forEach(d => d.onclick = () => { stopPlay(); go(+d.dataset.k); });
  $('#rpBack').disabled = scene === 0; $('#rpNext').disabled = scene === S.length - 1;
  stopAnim(); st.enter(); flowMap(scene);
}
function startPlay() {
  playing = true; $('#rpPlay').textContent = 'Pause'; if (scene >= steps().length - 1) scene = -1;
  const next = () => { if (!playing) return; go(scene + 1); if (scene >= steps().length - 1) { stopPlay(); return; } playing = setTimeout(next, scene === 0 ? 5200 : 3800); };
  next();
}
function stopPlay() { if (playing && playing !== true) clearTimeout(playing); playing = null; const b = $('#rpPlay'); if (b) b.textContent = 'Play'; }
async function start() {
  const [r, s, sb, why, f, apps, ap, ...bs] = await Promise.all([get('replay.json'), get('story.json'), get('scoreboard.json'), get('why__131.json'), get('flow.json').catch(() => null), get('apps.json').catch(() => null), get('approvals.json').catch(() => null), ...RUNS.map(x => get(`board__${x}.json`))]);
  D = { r, s, sb, why, f, apps, ap, boards: Object.fromEntries(bs.map(d => [d.mode, d])) };
  await asmInit();
  $('#rpBack').onclick = () => { stopPlay(); go(scene - 1); };
  $('#rpNext').onclick = () => { stopPlay(); go(scene + 1); };
  $('#rpPlay').onclick = () => playing ? stopPlay() : startPlay();
  addEventListener('keydown', (e) => {
    if (view() !== 'story') return;
    if (e.key === 'ArrowRight') { stopPlay(); go(scene + 1); } if (e.key === 'ArrowLeft') { stopPlay(); go(scene - 1); } });
  watchRow(); appsRow(); approvalsView();
  show(view());
  if (LIVE) return liveStart();
  addEventListener('hashchange', () => { stopPlay(); show(view()); if (view() === 'story') go(step()); });
  go(step());
}
const step = () => (+location.hash.split('/')[1] || 1) - 1;   // #story/5 opens step 5

// ---------- the approvals: who signed what, what an approval allows, when nobody answers ----------
// From the recorded runs (approvals.json): the main run's questions in order, in seconds from its start,
// line 131's two scoped approvals, and the break run where nobody answered (a reminder, then the deputy).
const ROLE = { 'purchasing manager': ['M', 'mgr'], 'operations director': ['D', 'dir'], 'deputy purchasing manager': ['DM', 'dep'], 'plant controller': ['PC', 'dep'] };
function approvalsView() {
  const A = D.ap; if (!A) return;
  const usd = (v) => '$' + (+v).toLocaleString('en-US', { maximumFractionDigits: 0 });
  const who = (by) => { const [ini, cls] = ROLE[by] || ['?', 'mgr']; return `<span class="av ${cls}" title="${esc(by)}">${ini}</span>`; };
  const ans = (a) => `<span class="ans ${a.answer === 'signed' ? 'ok' : 'pick'}">${a.answer === 'signed' ? svg('<path d="M5 12.5l4.5 4.5L19 7"/>') + 'signed' : esc(a.answer)}</span>`;
  const row = (a) => `<li><span class="t">${a.asked_s.toFixed(0)} s</span>${who(a.by)}<div class="q"><b>${esc(a.what)}${a.line ? ` <i>line ${a.line}</i>` : ''}</b>
      ${a.event === 'po_approval' ? `<span class="chips"><span><em>${A.package.lines}</em> lines</span><span><em>${A.package.compared_lines}</em> with offers compared</span><span><em>${usd(A.package.total_usd)}</em></span></span>` : ''}
      ${a.extra_usd ? `<span class="chips"><span><em>${usd(a.extra_usd)}</em> over its approval: above ${usd(A.policy.line_director_usd)}, so the director too</span></span>` : ''}
      <small>${esc(a.by)} · answered on the phone in ${a.waited_s} s</small></div>${ans(a)}</li>`;
  const before = A.asks.filter(a => a.asked_s < A.crash_s), after = A.asks.filter(a => a.asked_s >= A.crash_s);
  $('#apTimeline').innerHTML = `<p class="ap-h">The recorded run, in order: every question went to a person's phone</p><ol>${before.map(row).join('')}
    <li class="crash"><span class="t">${A.crash_s.toFixed(0)} s</span><span class="av bad">${svg(PIC.crash)}</span><div class="q"><b>Computer goes down</b><small>the approvals are kept in Relate; nobody signs again</small></div></li>
    ${after.map(row).join('')}</ol>`;
  const [v1, v2] = A.line131;
  const lim = (x) => `<span><em>${x.qty}</em> pieces</span><span>at most <em>${usd(x.unit_price)}</em> a piece</span><span>${x.backorder_ok ? 'backorder allowed' : '<em>no</em> backorder'}</span><span>good for <em>${A.policy.approval_h} h</em></span>`;
  $('#apScope').innerHTML = `<p class="ap-h">What one approval allows</p>
    <div class="rc"><span class="v">v${v1.version}</span><b>Line 131, the batteries</b><div class="chips">${lim(v1)}</div><small>${esc(v1.by)}</small></div>
    <div class="arrow">${svg('<path d="M12 4v15M6 13l6 6 6-6"/>')}stock fell to 120 · the manager chose</div>
    <div class="rc"><span class="v">v${v2.version}</span><b>${esc(v2.decision)}: two suppliers</b><div class="chips">${lim(v2)}</div><small>${esc(v2.by)}</small></div>
    <p class="note">Each order carries these limits. The supplier refuses it if the price or stock moved since.</p>`;
  const P = A.policy, n = A.nobody;
  $('#apNobody').innerHTML = `<p class="ap-h">When nobody answers</p>
    <ol class="track"><li>${svg(PIC.card)}<b>asked</b></li><li>${svg('<path d="M6 8a6 6 0 1 1 12 0c0 7 3 8 3 8H3s3-1 3-8M10 20a2 2 0 0 0 4 0"/>')}<b>reminder</b><small>${P.remind_h} h</small></li>
      <li>${svg('<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-4 3.4-6 6.5-6s5.7 2 6.5 6M16 6h6M19 3l3 3-3 3"/>')}<b>the deputy</b><small>${P.deputy_h} h</small></li>
      <li class="end">${svg('<circle cx="12" cy="12" r="9"/><path d="M8 8l8 8M16 8l-8 8"/>')}<b>expires</b><small>${P.expire_h} h</small></li></ol>
    ${n.length ? `<p class="sub">A recorded break run where nobody answered (hours shown as seconds):</p><ul class="nb">${n.map(x => `<li>${who(x.by)}<span><b>${esc(x.what)}</b><small>reminder at ${x.remind_s} s · passed to the ${esc(x.to)} at ${x.deputy_s} s · ${esc(x.by)} signed</small></span></li>`).join('')}</ul>` : ''}`;
  $('#apUnknown').innerHTML = `<p class="ap-h">An order nobody can confirm</p>
    <div class="phone"><b>Did the supplier get the order for line 123?</b>
      <small>Sent, no answer, not found by the lookups. It may still land: ask the supplier.</small>
      <span class="btn">The supplier has it: send nothing</span><span class="btn quiet">It does not: look once more, then send</span></div>
    <p class="note">Only that line waits for this card; the rest of the order goes on. Same reminder, deputy and expiry.</p>`;
  const B = A.brakes;
  if (B) {
    const ICON = { spend: '<path d="M12 3v18M17 7.5c0-1.9-2.2-3-5-3s-5 1.1-5 3 2.2 2.7 5 3.4 5 1.5 5 3.6-2.2 3-5 3-5-1.1-5-3"/>',
      outside_approval: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 9l6 6M15 9l-6 6"/>',
      order_rate: '<path d="M4 15a8 8 0 1 1 16 0M12 15l4-5"/><path d="M3 19h18"/>',
      supplier_errors: '<path d="M4 12h4l2-5 4 10 2-5h4"/>',
      tokens: '<rect x="4" y="5" width="16" height="12" rx="2"/><path d="M8 21h8M12 17v4"/>' };
    const NAME = { spend: 'Spend', outside_approval: 'Outside approval', order_rate: 'Order rate', supplier_errors: 'Supplier errors', tokens: 'Model tokens' };
    const STEP = { stop_pressed: '<rect x="6" y="6" width="12" height="12" rx="2"/>', crash: PIC.crash, resumed: '<path d="M8 5l11 7-11 7z"/>',
      finished: '<path d="M5 12.5l4.5 4.5L19 7"/>', restart: '<path d="M4 12a8 8 0 1 0 3-6.2M4 4v4h4"/>' };
    $('#apBrakes').innerHTML = `<p class="ap-h">Automatic brakes: each one presses Stop by itself</p>
      <div class="brakes">${B.list.map(b => `<div class="bk${b.id === B.tripped ? ' hit' : ''}">${svg(ICON[b.id] || '')}<b>${NAME[b.id] || esc(b.id)}</b><small>${esc(b.limit)}</small>${b.id === B.tripped ? '<span class="tag">tripped in a recorded run</span>' : ''}</div>`).join('')}</div>
      <p class="sub">The recorded run: the supplier failed ${B.line ? `line ${B.line}'s` : ''} calls three times in a row</p>
      <ol class="track bt">${B.steps.map(s => `<li class="${s.kind}">${svg(STEP[s.kind] || STEP.restart)}<b>${esc(s.what)}</b><small>${s.s.toFixed(0)} s</small></li>`).join('')}</ol>
      <p class="note">While stopped nothing goes out: no order, no expedite, no card. Even a restart stays stopped until a person presses Resume.</p>`;
  }
  const C = A.price;
  if (C) {
    const pick = C.options.find(o => o.id === C.answer.option);
    $('#apPrice').innerHTML = `<p class="ap-h">The supplier confirms a higher price</p>
      <div class="pp"><div class="cmp"><span>approved<b>$${C.approved.unit_price}</b></span>${svg('<path d="M4 12h15M14 6l6 6-6 6"/>')}<span class="up">confirmed<b>$${C.now.unit_price}</b></span></div>
      <div class="phone"><b>${esc(C.title)}</b><small>${esc(C.note || '')}</small>
        ${C.options.map(o => `<span class="btn${o.id === C.answer.option ? '' : ' quiet'}">${esc(o.text)}</span>`).join('')}</div></div>
      <p class="note">Nothing over the approval is paid on its own. In the recorded run the ${esc(C.answer.by)} chose “${esc(pick ? pick.text.split(' (')[0] : C.answer.option)}” in ${C.waited_s} s.</p>`;
  }
}

// ---------- four screens: the run, the workflow, the approvals, the apps ----------
const VIEWS = { story: '#story', workflow: '#vWorkflow', approvals: '#vApprovals', apps: '#vApps' };
const view = () => { const v = location.hash.slice(1).split('/')[0]; return VIEWS[v] ? v : 'story'; };
function show(v) {
  for (const [k, sel] of Object.entries(VIEWS)) $(sel).hidden = k !== v;
  document.querySelectorAll('.views a').forEach(a => a.dataset.view === v ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
}
// For the video recorder: bring up the screen an element is on.
window.showViewFor = (el) => { const sec = el && el.closest('[data-view]'); if (sec) show(sec.dataset.view); };

// ---------- bikes that can be built ----------
// From the recorded orders: for each part, how many of the 500 bikes the confirmed, in-stock
// quantity covers, and anything bought beyond the bill of materials.
function floorRows(d, N = 500) {
  return d.lines.map(l => {
    const per = l.qty / N, got = l.orders.reduce((a, o) => a + o.qty, 0), back = l.orders.reduce((a, o) => a + (o.backorder || 0), 0);
    const now = Math.min(N, Math.floor((got - back) / per)), extra = Math.max(0, got - l.qty);
    const extraUsd = extra ? l.orders.slice(1).reduce((a, o) => a + o.qty * o.charged_unit_price, 0) : 0;
    return { l, per, got, back, now, extra, extraUsd };
  });
}
// ---------- live: the same page following a run that is going on now ----------
// Opened from the operator console (python -m lookagain.web, /demo/?live). The presenter starts a
// run and pulls the plug; the worker kills itself right after the next order goes out, the
// harness starts a new one, and the page draws what the run's trace, graph and supplier say.
const LIVE = new URLSearchParams(location.search).has('live');
const liveEntry = $('#live-entry');
if (LIVE) {
  liveEntry.textContent = 'Recorded run';
  liveEntry.href = 'live.html';
} else if (['localhost', '127.0.0.1', '[::1]'].includes(location.hostname)) {
  liveEntry.textContent = 'Start live mode';
  liveEntry.href = 'live.html?live';
}
let LV = { stopped: false, plugged: false, board: null, shown: -1, since: 0, asked: [], looked: [], pend: [] };
function liveStart() {
  $('.sim').textContent = 'Purchase order EB-1 · 500 e-bikes · live · supplier, manager, prices and stock are simulated';
  $('.rpctl').innerHTML = '<button id="lvStart" class="primary">Start the run</button><button id="lvPlug" class="plug" disabled>Pull the plug</button><button id="lvStop" class="stop">Stop every order</button><label class="phone"><input type="checkbox" id="lvBreak123"> Break after sending line 123</label><label class="phone"><input type="checkbox" id="lvPhone"> I answer as the manager on my phone</label><p id="lvLink" class="phonelink"></p>';
  const post = async (u, b) => {
    try {
      const r = await fetch(u, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(b) });
      LV.requestError = r.ok ? '' : (await r.json()).detail;
    } catch (e) { LV.requestError = e.message; }
  };
  $('#lvStart').onclick = async () => {
    LV = { plugged: false, board: null, shown: -1, since: 0, asked: [], looked: [], pend: [] };
    await post('/api/live', { phone: $('#lvPhone').checked, break_at_123: $('#lvBreak123').checked });
  };
  $('#lvPhone').onchange = async () => {   // the phone opens the inbox link; it carries the key
    if (!$('#lvPhone').checked) { $('#lvLink').textContent = ''; return; }
    const d = await (await fetch('/api/inbox/link')).json();
    $('#lvLink').innerHTML = d.link ? `On the phone, open <b>${esc(d.link)}</b>` : esc(d.why);
  };
  $('#lvPlug').onclick = async () => { LV.plugged = true; $('#lvPlug').disabled = true; await post('/api/live/plug', { when: 'next_send' }); };
  $('#lvStop').onclick = async () => { await post(LV.stopped ? '/api/resume' : '/api/stop', { source: 'Stop button on the demo page' }); };
  const poll = async () => { try { liveDraw(await (await fetch('/api/live')).json()); } catch (e) { $('#rpBig').textContent = 'The console is not answering: ' + e.message; } setTimeout(poll, 400); };
  poll();
}
// Each step the run reaches stays on screen for at least 2.5 s, so a room can read it.
function liveDraw(s) {
  const L = D.boards.look_again.lines, name = (ln) => L.find(x => x.line === ln)?.name || `line ${ln}`;
  const map = { ...(s.lines || {}) }, n = Object.values(map).filter(v => v === 'ordered' || v === 'repaired').length;
  const crashed = (s.crashes || []).length > 0, add = (a, xs) => xs.forEach(x => a.includes(x) || a.push(x));
  add(LV.pend, Object.keys(map).filter(k => map[k] === 'pending').map(Number));
  add(LV.looked, s.looked_up || []); add(LV.asked, s.asked || []);
  const reached = !s.run ? [-1] : [0, ...(crashed ? [1, ...(s.phase === 'down' ? [] : [2])] : []),
    ...(crashed && LV.looked.length && s.phase !== 'down' ? [3] : []), ...(crashed && LV.asked.length ? [4] : []), ...(s.phase === 'done' ? [5] : [])];
  if (!s.run) { LV.shown = -1; }
  else if (LV.shown < 0) { LV.shown = 0; LV.since = Date.now(); }
  else { const next = reached.find(k => k > LV.shown); if (next !== undefined && Date.now() - LV.since >= 2500) { LV.shown = next; LV.since = Date.now(); } }
  const k = LV.shown, l3 = s.crash_line ?? LV.looked.at(-1) ?? LV.pend.at(-1), o3 = (s.orders?.[l3] || [])[0], a4 = LV.asked[0];
  const V = {
    [-1]: [['READY', ''], 'Press Start: it orders the parts for 500 e-bikes', 'Then pull the plug while it runs.', {}],
    0: [[s.phase === 'waiting' && !crashed ? 'WAITING FOR APPROVAL' : 'RUNNING', ''], 'Ordering the parts for 500 e-bikes', `<b>${n}</b> of 161 parts ordered`, {}],
    1: [['DOWN', 'down'], 'The computer is down', l3 ? `${esc(name(l3))}: did the supplier get the order? <b>Nobody knows.</b>` : `<b>${n}</b> parts ordered when it went down`, l3 ? { [l3]: 'pending' } : {}],
    2: [['RUNNING AGAIN', 'back'], 'It is back and carries on where it stopped', `the parts already ordered stay ordered · <b>nothing</b> is done twice`, {}],
    3: [['RUNNING AGAIN', 'back'], `${esc(name(l3))}: it asks the supplier before ordering again`, `order <b>#${o3}</b> is there, so it is <b>not</b> ordered again`, { [l3]: 'repaired' }],
    4: [['WAITING FOR THE MANAGER', 'back'], `${esc(name(a4))} changed while it was down: one question`, 'the manager decides; the other parts carry on', { [a4]: 'asked' }],
    5: [[s.completed ? 'COMPLETED' : 'ENDED', s.completed ? 'done' : 'down'], s.completed ? `Every part ordered${s.duplicates?.length ? ', but something was bought twice' : ''}` : 'The run ended before completion',
      `<b class="${s.duplicates?.length ? 'bad' : 'zero'}">${s.duplicates?.length || 0}</b> parts bought twice · <b>${s.kept}</b> orders kept from before the crash`, {}],
  }[k];
  let [st, t, big, calls] = V;
  if (LV.requestError || s.error) { st = ['ERROR', 'down']; big = esc(LV.requestError || s.error); }
  LV.stopped = !!s.stopped;   // the kill switch: every order and model call waits where it is
  if (s.stopped) { st = ['STOPPED', 'down']; t = 'Stopped: every order waits until you resume'; big = `${esc(s.stopped.source || '')}: ${esc(s.stopped.reason || '')}`; }
  else if (s.stop_sync) { st = ['STOP NOT IN SYNC', 'down']; t = 'Stop cannot be read from Catalyst: orders and expedites wait'; big = esc(s.stop_sync.reason || ''); }
  $('#lvStop').textContent = s.stopped ? 'Resume' : 'Stop every order'; $('#lvStop').classList.toggle('on', !!s.stopped);
  $('#rpStatus').textContent = st[0]; $('#rpStatus').className = 'status ' + st[1];
  $('#rpMsg').textContent = t; $('#rpMsg').className = k === 1 ? 'bad' : ''; $('#rpBig').innerHTML = big;
  const S = ['Ordering parts', 'Computer goes down', 'Back where it stopped', 'Checked, not reordered', 'One question', 'All ordered'];
  $('#rpDots').innerHTML = S.map((x, i) => `<li><button class="${i === k ? 'on' : ''} ${i < k ? 'seen' : ''} ${i === 1 && k >= 1 ? 'bad' : ''}" disabled><i>${i < k && i !== 1 ? '✓' : i + 1}</i>${x}</button></li>`).join('');
  paintAsm(map, Object.assign(Object.fromEntries(Object.entries(calls).filter(([l]) => +l)), { orders: s.orders }));
  if (k === 5 && !s.running && !LV.board) { LV.board = 'loading'; fetch(`/api/board/${s.run}`).then(r => r.ok ? r.json() : null).then(b => { LV.board = b; }).catch(() => { LV.board = null; }); }
  progress(map, LV.board && LV.board !== 'loading' ? LV.board : null);
  const C = { crash: s.crashes?.[0] ?? 1e9, restart: s.restarts?.[0] ?? 1e9, first_after: s.first_after, end: Math.max(30, s.now || 0) };
  if (s.run) clock(s.now || 0, C); else $('#rpClock').innerHTML = '';
  $('#lvStart').disabled = !!s.running; $('#lvPlug').disabled = !s.running || crashed;
  $('#lvBreak123').disabled = !!s.running;
  $('#lvPlug').textContent = crashed && s.running ? 'Plug pulled' : !s.running ? 'Pull the plug' : LV.plugged ? 'Stops after the next order…' : 'Pull the plug';
}

start().catch(e => $('#story').insertAdjacentHTML('beforeend', `<p class="bad">${esc(e.message)}</p>`));
