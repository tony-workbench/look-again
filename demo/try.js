// Look Again in the browser: order a parts list from simulated suppliers, sign it, place the orders,
// pull the plug halfway, and watch it pick up where it stopped without ordering anything twice.
// Two saved records stand in for two systems: this app's own journal, and the suppliers' order books.
// Pulling the plug reloads the page between "the supplier got the order" and "we saw the answer".

// Links to scenes of the recorded walkthrough (demo/#crash) moved with it.
if (location.hash.length > 1) location.replace('walkthrough.html' + location.hash);

const $ = (s) => document.querySelector(s);
$('.skip').onclick = (e) => { e.preventDefault(); $('#main').focus(); };   // no #main in the address: a hash opens the walkthrough
const esc = (v) => String(v ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const usd = (v) => '$' + (+v).toLocaleString('en-US', { minimumFractionDigits: v < 100 ? 2 : 0, maximumFractionDigits: v < 1 ? 4 : v < 100 ? 2 : 0 });
const num = (v) => (+v).toLocaleString('en-US');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

const KEY = 'lookagain.try.v1', SUP_KEY = 'lookagain.try.suppliers.v1';
const SUPPLIERS = [{ id: 'north', name: 'North Parts' }, { id: 'coast', name: 'Coastal Supply' }, { id: 'delta', name: 'Delta Components' }];
const supName = (id) => SUPPLIERS.find(s => s.id === id)?.name || id;
const BUILD_WEEK = 3;            // production starts in week 3: parts arriving later hold it up
const DIRECTOR_OVER = 100000;    // orders above this need a second signature
const STEP_MS = 140;             // time to send one order and hear back
const STAGES = [['parts', 'Parts'], ['offers', 'Offers'], ['approve', 'Approve'], ['order', 'Order'], ['deliver', 'Deliver']];

// ---------- saved state ----------
let S = load(KEY), SUP = load(SUP_KEY) || { received: {}, stock: {} };
function load(k) { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } }
function save() { localStorage.setItem(KEY, JSON.stringify(S)); localStorage.setItem(SUP_KEY, JSON.stringify(SUP)); }
function fresh() { return { stage: 'parts', units: 500, lines: [], log: [], signed: {}, crashes: 0, lookups: 0, asks: [], ask: null, week: 0, running: false }; }
function note(text, kind = '') { S.log.push({ text, kind }); if (S.log.length > 400) S.log.shift(); }
if (!S) S = fresh();

// ---------- the simulated suppliers ----------
// Every number comes from a seed made of the part number, so the same list always gets the same offers.
function seed(str) { let h = 2166136261; for (const c of str) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return () => { h = Math.imul(h ^ (h >>> 15), 2246822507); h = Math.imul(h ^ (h >>> 13), 3266489909); return ((h ^= h >>> 16) >>> 0) / 4294967296; }; }
function offersFor(line) {
  const r = seed(line.part), base = line.target || +(2 + r() * 120).toFixed(2), slow = r() < 0.025;
  return SUPPLIERS.map(s => {
    const price = +(base * (0.9 + r() * 0.24)).toFixed(base < 10 ? 4 : 2);
    const stock = Math.round(line.qty * (r() < 0.12 ? 0.3 + r() * 0.6 : 1.1 + r() * 2.5));
    const lead = slow ? 4 + Math.floor(r() * 2) : r() < 0.7 ? 0 : 1 + Math.floor(r() * 2);
    return { sup: s.id, price, stock, lead };
  });
}
// The plan for one line: the cheapest supplier that has it all in time, or a split between the two cheapest.
function plan(line) {
  const ok = line.offers.filter(o => o.lead <= BUILD_WEEK);
  const pool = (ok.length ? ok : line.offers).slice().sort((a, b) => a.price - b.price);
  const whole = pool.find(o => o.stock >= line.qty);
  if (whole) return [{ sup: whole.sup, qty: line.qty, price: whole.price, lead: whole.lead }];
  const out = []; let left = line.qty;
  for (const o of pool) { if (!left) break; const q = Math.min(left, o.stock); if (q) { out.push({ sup: o.sup, qty: q, price: o.price, lead: o.lead }); left -= q; } }
  if (left) out[0].qty += left, out[0].backorder = left;
  return out;
}
const stockNow = (line, sup) => SUP.stock[line.n + ':' + sup] ?? line.offers.find(o => o.sup === sup).stock;
// The supplier's side: it keeps every order it gets under the order's key, so it can be asked later.
const supplier = {
  receive(key, order) { SUP.received[key] = order; save(); },
  lookup(key) { return SUP.received[key] || null; },
};

// ---------- reading a parts list ----------
async function sampleList() {
  const b = await (await fetch('data/board__s0-look_again.json')).json();
  return b.lines.map(l => ({ part: l.mpn, name: l.name, per: l.qty / 500, target: l.approved_price }));
}
function parseList(text) {
  const rows = text.split(/\r?\n/).map(r => r.trim()).filter(Boolean).map(r => r.split(/\t|;|,(?=(?:[^"]*"[^"]*")*[^"]*$)/).map(c => c.trim().replace(/^"|"$/g, '')));
  const header = /^(qty|quantity|per|units)(?:[ _/].*)?$/i.test(rows[0]?.[2] || '');
  if (header) rows.shift();
  if (!rows.length) throw new Error('Enter at least one part number, name and quantity.');
  return rows.map((r, i) => {
    const per = Number(r[2]), target = Number(r[3] || 0);
    const row = i + (header ? 2 : 1);
    if (!r[0] || r.length > 4 || !Number.isFinite(per) || per <= 0 || per > 100000)
      throw new Error(`Row ${row}: check the part number and quantity (above 0, up to 100,000).`);
    if (!Number.isFinite(target) || target < 0)
      throw new Error(`Row ${row}: enter a non-negative target price or leave it blank.`);
    return { part: r[0], name: r[1] || r[0], per, target };
  });
}
function useList(list, units) {
  S = fresh(); SUP = { received: {}, stock: {} };
  S.units = units;
  S.lines = list.map((p, i) => ({ n: i + 1, part: p.part, name: p.name, per: p.per, qty: Math.ceil(p.per * units), target: p.target, offers: null, plan: null, orders: [], status: 'new' }));
  note(`Parts list: ${S.lines.length} lines for ${num(units)} units`);
  S.stage = 'offers'; save(); render(); readOffers();
}

// ---------- steps ----------
async function readOffers() {
  const g = gen, todo = S.lines.filter(l => !l.offers);
  for (let i = 0; i < todo.length; i++) {
    const l = todo[i]; l.offers = offersFor(l); l.plan = plan(l); l.status = 'offered';
    if (i % 6 === 5 || i === todo.length - 1) { save(); paintGrid(); side(); await sleep(40); if (g !== gen) return; }
  }
  note(`Read ${num(S.lines.length * SUPPLIERS.length)} offers from ${SUPPLIERS.length} suppliers`);
  save(); render();
}
const total = () => S.lines.reduce((a, l) => a + (l.plan || []).reduce((b, o) => b + o.qty * o.price, 0), 0);
const needDirector = () => total() > DIRECTOR_OVER;
function sign(who) {
  S.signed[who] = true; note(`${who === 'manager' ? 'Purchasing manager' : 'Operations director'} signed ${usd(total())}`, 'ok');
  if (S.signed.manager && (S.signed.director || !needDirector())) { S.stage = 'order'; S.running = true; note('Ordering started'); }
  save(); render(); if (S.stage === 'order') work();
}

// Ordering, line by line. Before each order: is it inside what was signed, and is the stock still there?
let working = false, plug = false, gen = 0;   // gen: bumped by Start over, so a loop from before stops
async function work() {
  if (working) return; working = true;
  const g = gen;
  try {
    for (const l of S.lines) {
      if (!S.running || S.ask) break;
      if (l.status === 'ordered') continue;
      // the stock moved since the offer: one question to the manager, the rest waits only for this line
      const short = l.plan.find(o => !o.done && !o.decided && stockNow(l, o.sup) < o.qty - (o.backorder || 0));
      if (short) { askStock(l, short); break; }
      for (const o of l.plan) {
        if (o.done) continue;
        const key = `L${l.n}-${l.plan.indexOf(o)}-${o.sup}`;   // one key per planned order, even two to one supplier
        o.key = key; l.status = 'sending'; note(`Line ${l.n}: order sent to ${supName(o.sup)}`); save(); paintGrid(); side();
        await sleep(STEP_MS / 2);
        if (g !== gen) return;
        const confirmed = l.n === priceLine() && !o.priceAnswered ? +(o.price * 1.08).toFixed(o.price < 10 ? 4 : 2) : o.price;
        supplier.receive(key, { line: l.n, sup: o.sup, qty: o.qty, price: confirmed });
        if (plug) return pullPlug(l);
        await sleep(STEP_MS / 2);
        if (g !== gen) return;
        if (confirmed > o.price) { askPrice(l, o, confirmed); return; }
        o.done = true; l.orders.push({ sup: o.sup, qty: o.qty, price: o.price, key });
      }
      l.status = 'ordered'; note(`Line ${l.n}: ${l.orders.map(o => `${num(o.qty)} from ${supName(o.sup)}`).join(' + ')}`, 'ok');
      save(); paintGrid(); side();
    }
    if (g === gen && S.lines.length && S.lines.every(l => l.status === 'ordered')) { S.running = false; S.stage = 'deliver'; S.week = 0; note('Every line ordered'); askLate(); save(); render(); }
  } finally { working = false; }
}
const priceLine = () => S.lines[Math.floor(S.lines.length * 0.3)]?.n;

// Pull the plug: the supplier already has this order, but the answer never reached us.
function pullPlug(l) {
  S.crashes++; S.plugged = true; S.crashLine = l.n; note(`Power cut while line ${l.n}'s order was out`, 'bad'); save();
  $('#off').hidden = false; setTimeout(() => location.reload(), 900);
}
// After a restart: the journal says which orders went out without an answer. Ask the supplier before sending again.
function recover() {
  const out = [], twice = [];
  if (!S.plugged) { S.crashes++; note('The page closed while it was ordering', 'bad'); }
  S.plugged = false;
  for (const l of S.lines) for (const o of l.plan || []) {
    if (o.key && !o.done) {
      const got = supplier.lookup(o.key);
      if (got) {
        twice.push({ line: l.n, usd: got.qty * got.price });   // a plain restart sends this one again
        if (got.price > o.price && !o.priceAnswered) { S.ask = { kind: 'price', line: l.n, sup: o.sup, approved: o.price, confirmed: got.price, qty: o.qty }; S.lookups++; out.push(`Line ${l.n}: asked ${supName(o.sup)}, it has the order at a higher price: one question, nothing sent again`); continue; }
        o.done = true; l.orders.push({ sup: o.sup, qty: o.qty, price: o.price, key: o.key }); S.lookups++;
        out.push(`Line ${l.n}: asked ${supName(o.sup)}, it has the order, nothing sent again`);
      } else { delete o.key; out.push(`Line ${l.n}: ${supName(o.sup)} never got it, sending it now`); }
    }
    if (l.status === 'sending') l.status = l.plan.every(o => o.done) ? 'ordered' : 'offered';
  }
  // the world kept moving while it was down: one supplier sold most of the stock of a line not yet ordered
  const next = S.lines.filter(l => l.status !== 'ordered').slice(10, 11)[0];   // a few lines on, so the way back stays readable
  if (next) { const o = next.plan[0]; SUP.stock[next.n + ':' + o.sup] = Math.floor(o.qty * 0.4); out.push(`While it was down, ${supName(o.sup)} sold most of line ${next.n}'s stock`); }
  out.push(`Both signatures kept: nobody signs again`);
  S.recovered = out; S.twin = twice; S.saved = (S.saved || 0) + twice.reduce((a, x) => a + x.usd, 0);
  out.forEach(t => note(t)); save();
}

// ---------- questions to the manager ----------
function askStock(l, o) {
  const have = stockNow(l, o.sup), rest = o.qty - have;
  const other = l.offers.filter(x => x.sup !== o.sup && stockNow(l, x.sup) >= rest).sort((a, b) => a.price - b.price)[0];
  S.ask = { kind: 'stock', line: l.n, sup: o.sup, have, rest, other: other && { sup: other.sup, price: other.price, lead: other.lead } };
  note(`Line ${l.n}: ${supName(o.sup)} now has only ${num(have)}: asking the manager`, 'warn'); save(); render();
}
function askPrice(l, o, confirmed) {
  S.ask = { kind: 'price', line: l.n, sup: o.sup, approved: o.price, confirmed, qty: o.qty };
  note(`Line ${l.n}: ${supName(o.sup)} confirmed ${usd(confirmed)}, signed for ${usd(o.price)}: asking the manager`, 'warn'); save(); render();
}
function askLate() {
  const late = S.lines.filter(l => !l.lateAnswered && l.orders.some(o => leadOf(l, o) > BUILD_WEEK));
  if (!late.length) return false;
  const l = late[0], o = l.orders.find(x => leadOf(l, x) > BUILD_WEEK);
  S.ask = { kind: 'late', line: l.n, sup: o.sup, lead: leadOf(l, o), fee: Math.round(o.qty * o.price * 0.06 + 150) };
  save(); return true;
}
const leadOf = (l, o) => l.plan.find(p => p.sup === o.sup)?.lead ?? 0;
function answer(choice) {
  const a = S.ask, l = S.lines.find(x => x.n === a.line);
  if (a.kind === 'stock') {
    const o = l.plan.find(p => p.sup === a.sup);
    if (choice === 'split' && a.other) {
      o.qty = a.have; o.decided = true;
      l.plan.push({ sup: a.other.sup, qty: a.rest, price: a.other.price, lead: a.other.lead, decided: true });
      note(`Manager: split line ${l.n}: ${num(a.have)} from ${supName(a.sup)}, ${num(a.rest)} from ${supName(a.other.sup)}`, 'ok');
    } else { o.decided = true; o.backorder = a.rest; o.lead = Math.max(o.lead, 2); SUP.stock[l.n + ':' + a.sup] = o.qty; note(`Manager: line ${l.n} waits for ${supName(a.sup)}'s backorder`, 'ok'); }
  }
  if (a.kind === 'price') {
    const o = l.plan.find(p => p.sup === a.sup);
    o.priceAnswered = true;
    if (choice === 'accept') o.price = a.confirmed;
    SUP.received[o.key].price = o.price;
    o.done = true; l.orders.push({ sup: o.sup, qty: o.qty, price: o.price, key: o.key });
    if (l.plan.every(p => p.done)) l.status = 'ordered';
    note(choice === 'accept' ? `Manager: pay ${usd(a.confirmed)} on line ${l.n}` : `Manager: ${supName(a.sup)} bills the signed ${usd(a.approved)} on line ${l.n}`, 'ok');
  }
  if (a.kind === 'late') {
    l.lateAnswered = choice;
    if (choice === 'rush') { l.plan.forEach(p => { p.lead = Math.min(p.lead, BUILD_WEEK - (p.backorder ? 2 : 0)); }); l.rushFee = a.fee; note(`Manager: rush line ${l.n} for ${usd(a.fee)}`, 'ok'); }
    else note(`Manager: line ${l.n} arrives week ${a.lead}, production waits`, 'ok');
  }
  S.asked = (S.asked || 0) + 1; S.ask = null; save(); render();
  if (S.stage === 'order') work();
  if (S.stage === 'deliver') askLate() && render();
}

// ---------- deliveries ----------
const arrives = (l) => Math.max(1, ...l.plan.map(p => (p.lead || 0) + (p.backorder ? 2 : 0)));
function nextWeek() {
  S.week++; const came = S.lines.filter(l => arrives(l) === S.week || (S.week === 1 && arrives(l) < 1));
  note(`Week ${S.week}: ${came.length} lines delivered`); save(); render();
}
const buildWeek = () => Math.max(BUILD_WEEK, ...S.lines.map(arrives));

// ---------- drawing ----------
function paintGrid() {
  const cls = (l) => S.ask && S.ask.line === l.n ? 'ask' : S.stage === 'deliver' ? (arrives(l) <= S.week ? 'in' : arrives(l) > BUILD_WEEK ? 'late' : 'ordered') : l.status;
  const at = document.activeElement?.closest?.('#grid .cell')?.dataset.n;   // redrawn after every order: the keyboard stays on its line
  $('#grid').innerHTML = S.lines.map(l => `<button class="cell ${cls(l)}${l.n === picked ? ' sel' : ''}" data-n="${l.n}" title="Line ${l.n}: ${esc(l.name)}" aria-label="Line ${l.n}: ${esc(l.name)}"></button>`).join('');
  if (at) $(`#grid .cell[data-n="${at}"]`)?.focus({ preventScroll: true });
  const L = S.stage === 'deliver' ? [['in', 'delivered'], ['ordered', 'on the way'], ['late', 'after week ' + BUILD_WEEK]] : S.stage === 'parts' ? [] :
    [['new', 'waiting'], ['offered', 'offers read'], ['sending', 'order out'], ['ordered', 'ordered'], ['ask', 'question']];
  $('#legend').innerHTML = L.map(([c, t]) => `<span><i class="cell ${c}"></i>${t}</span>`).join('');
}
function stages() {
  const at = STAGES.findIndex(([k]) => k === S.stage);
  $('#stages').innerHTML = STAGES.map(([, t], i) => `<li class="${i < at ? 'done' : i === at ? 'now' : ''}"${i === at ? ' aria-current="step"' : ''}>${t}</li>`).join('');
}
let actUsed = false, picked = 0;   // picked: the line whose offers are open
function side() {
  actUsed = false; sideInner();
  if (!actUsed) { $('#act').innerHTML = ''; $('#act').dataset.sig = ''; }
}
function sideInner() {
  const n = S.lines.length, ordered = S.lines.filter(l => l.status === 'ordered').length;
  const set = (status, cls, title, big) => { $('#status').textContent = status; $('#status').className = 'status ' + cls; $('#title').innerHTML = title; $('#big').innerHTML = big; };
  $('#card').innerHTML = '';
  if (S.stage === 'parts') return set('Parts', '', 'What do you need to build?', 'Set the units, then pick a parts list.');
  if (S.stage === 'offers') {
    const read = S.lines.filter(l => l.offers).length;
    set('Offers', '', read < n ? 'Reading supplier offers' : 'Best offer picked for every line', `<b>${read}</b> of ${n} lines · ${SUPPLIERS.length} suppliers`);
    if (read === n) {
      const splits = S.lines.filter(l => l.plan.length > 1).length;
      $('#big').innerHTML += `<br><b>${usd(total())}</b>${splits ? ` · ${splits} lines split between two suppliers` : ''}`;
      act([['Send for signatures', () => { S.stage = 'approve'; note('Sent for signatures'); save(); render(); }, 'primary']]);
    }
    return;
  }
  if (S.stage === 'approve') {
    set('Signatures', '', 'Sign the whole order', `<b>${n}</b> lines · <b>${usd(total())}</b>${needDirector() ? `<br>over ${usd(DIRECTOR_OVER)}: the director signs too` : ''}`);
    const btn = [];
    btn.push(S.signed.manager ? ['✓ Purchasing manager signed', null] : ['Sign as purchasing manager', () => sign('manager'), 'primary']);
    if (needDirector()) btn.push(S.signed.director ? ['✓ Director signed', null] : ['Sign as operations director', S.signed.manager ? () => sign('director') : null, S.signed.manager ? 'primary' : '']);
    return act(btn);
  }
  if (S.stage === 'order') {
    if (S.ask) set('Waiting for you', 'warn', 'One question', `Only line ${S.ask.line} waits. ${ordered} of ${n} lines ordered.`);
    else if (S.recovered && S.recoverShown) set('Back', 'done', 'Back where it stopped', `${ordered} of ${n} lines ordered · nothing ordered twice`);
    else set('Ordering', '', 'Ordering line by line', `<b>${ordered}</b> of ${n} lines ordered`);
    $('#big').innerHTML += `<span class="bar"><i style="width:${(100 * ordered / n).toFixed(1)}%"></i></span>`;
    if (S.recovered && S.recoverShown) $('#card').innerHTML = twin() + `<div class="back"><p>When it came back it read its journal:</p><ul>${S.recovered.map(t => `<li>${esc(t)}</li>`).join('')}</ul></div>`;
    if (S.ask) return askCard();
    act(plug ? [['Cutting the power at the next order…', null, 'plug']] : [[S.crashes ? 'Pull the plug again' : 'Pull the plug', () => { plug = true; side(); }, 'plug']]);
    if (!$('#act .hint')) $('#act').insertAdjacentHTML('beforeend', `<p class="hint">Cuts the power right after an order goes out, before its answer comes back. Closing the tab works too.</p>`);
    return;
  }
  if (S.stage === 'deliver') {
    const ready = S.lines.filter(l => arrives(l) <= S.week).length, bw = buildWeek(), done = S.week >= bw;
    if (S.ask) { set('Waiting for you', 'warn', 'A part will be late', `Production starts in week ${BUILD_WEEK}.`); return askCard(); }
    if (done) return finish();
    set('Deliveries', '', S.week ? `Week ${S.week}` : 'Every line ordered', `<b>${ready}</b> of ${n} lines delivered · production starts week <b>${bw}</b>`);
    return act([[S.week ? 'Next week' : 'Start the deliveries', nextWeek, 'primary']]);
  }
}
// The same restart without the journal: every order that was out when the power went is sent again.
function twin() {
  const t = S.twin || [], usdTwice = t.reduce((a, x) => a + x.usd, 0);
  if (!t.length) return '';
  const lines = t.map(x => x.line).join(', ');
  return `<div class="twin" aria-label="The same restart, two ways"><div class="ghost"><em>A plain restart</em><b>${usd(usdTwice)}</b><small>line ${lines} sent again, paid twice</small></div>
    <div class="ours"><em>Look Again</em><b>$0</b><small>asked the supplier first</small></div></div>`;
}
function finish() {
  const asked = S.asked || 0;
  const twice = Object.keys(SUP.received).length - S.lines.reduce((a, l) => a + l.orders.length, 0);
  const spent = S.lines.reduce((a, l) => a + l.orders.reduce((b, o) => b + o.qty * o.price, 0) + (l.rushFee || 0), 0);
  $('#status').textContent = 'Clear to build'; $('#status').className = 'status done';
  $('#title').innerHTML = `${num(S.units)} of ${num(S.units)} units can be built`;
  $('#big').innerHTML = `production starts in week <b>${buildWeek()}</b> · ${usd(spent)} spent`;
  $('#card').innerHTML = `<ul class="facts"><li><b class="zero">${Math.max(0, twice)}</b> orders sent twice</li>
    <li><b>${S.crashes}</b> power cut${S.crashes === 1 ? '' : 's'} · <b>${S.lookups}</b> order${S.lookups === 1 ? '' : 's'} looked up instead of sent again</li>
    <li><b>${asked}</b> question${asked === 1 ? '' : 's'} answered by the manager</li>
    ${S.saved ? `<li><b class="zero">${usd(S.saved)}</b> not paid twice: a plain restart would have sent ${S.lookups === 1 ? 'that order' : 'those orders'} again</li>` : ''}</ul>`;
  act([['Order another list', restart, 'primary']]);
}
function askCard() {
  const a = S.ask, l = S.lines.find(x => x.n === a.line);
  let body = '', btns = [];
  if (a.kind === 'stock') {
    body = `<b>Line ${a.line}, ${esc(l.name)}: ${supName(a.sup)} has only ${num(a.have)} left</b><small>${num(a.have + a.rest)} needed. The stock moved while it was down.</small>`;
    if (a.other) btns.push([`Split: ${num(a.rest)} from ${supName(a.other.sup)} at ${usd(a.other.price)}`, () => answer('split'), 'primary']);
    btns.push([`Wait for ${supName(a.sup)}'s backorder`, () => answer('wait')]);
  }
  if (a.kind === 'price') {
    body = `<b>Line ${a.line}, ${esc(l.name)}: ${supName(a.sup)} confirmed ${usd(a.confirmed)} a piece</b><small>Signed for ${usd(a.approved)}. Nothing above what was signed is paid without you.</small>`;
    btns = [[`Bill the signed ${usd(a.approved)}`, () => answer('hold'), 'primary'], [`Pay ${usd(a.confirmed)} (+${usd((a.confirmed - a.approved) * a.qty)})`, () => answer('accept')]];
  }
  if (a.kind === 'late') {
    body = `<b>Line ${a.line}, ${esc(l.name)} arrives in week ${a.lead}</b>`;
    btns = [[`Rush it for ${usd(a.fee)}`, () => answer('rush'), 'primary'], [`Start production in week ${a.lead}`, () => answer('wait')]];
  }
  $('#card').innerHTML = `<div class="phone">${body}<div class="btns"></div></div>`;
  btnsInto($('#card .btns'), btns);
}
// The side panel is redrawn after every order; keep the buttons in place unless they changed, so a click is never lost.
function act(list) {
  actUsed = true;
  const sig = list.map(([t, f, c]) => t + !!f + c).join('|'), el = $('#act');
  if (el.dataset.sig === sig && el.children.length) return;
  el.innerHTML = ''; el.dataset.sig = sig; btnsInto(el, list);
}
function btnsInto(el, list) {
  for (const [text, fn, cls] of list) { const b = document.createElement('button'); b.textContent = text; if (cls) b.className = cls; if (fn) b.onclick = fn; else b.disabled = true; el.appendChild(b); }
}
// One line's offers: beside the grid on a wide screen, right under it on a phone, where the side panel sits above.
function detail(n) {
  const l = S.lines.find(x => x.n === n); if (!l) return;
  const host = matchMedia('(max-width:900px)').matches ? $('#detailBelow') : $('#detail');
  $('#detail').innerHTML = $('#detailBelow').innerHTML = ''; picked = n;
  document.querySelectorAll('.cell.sel').forEach(c => c.classList.remove('sel'));
  $(`#grid .cell[data-n="${n}"]`)?.classList.add('sel');
  const rows = (l.offers || []).map(o => { const p = l.plan.find(x => x.sup === o.sup);
    return `<tr class="${p ? 'pick' : ''}"><td>${supName(o.sup)}</td><td>${usd(o.price)}</td><td>${num(stockNow(l, o.sup))}</td><td>${o.lead ? `${o.lead} wk` : 'now'}</td><td>${p ? num(p.qty) : ''}</td></tr>`; }).join('');
  host.innerHTML = `<div class="dt"><b>Line ${l.n} · ${esc(l.name)}</b><small>${esc(l.part)} · ${num(l.qty)} needed</small>
    ${rows ? `<table><tr><th>Supplier</th><th>Price</th><th>Stock</th><th>Lead</th><th>Buy</th></tr>${rows}</table>` : '<small>Offers not read yet.</small>'}</div>`;
  if (host.id === 'detailBelow') host.scrollIntoView({ block: 'nearest', behavior: matchMedia('(prefers-reduced-motion:reduce)').matches ? 'auto' : 'smooth' });
}
function stageBody() {
  if (S.stage !== 'parts') { $('#stageBody').innerHTML = ''; return; }
  $('#stageBody').innerHTML = `<div class="load">
    <label class="units">Units to build <input id="units" required type="number" inputmode="numeric" min="1" max="100000" value="${S.units}"></label>
    <button class="sample" id="sample"><svg viewBox="0 0 64 40" width="64" height="40" fill="none" stroke="currentColor" stroke-width="2.4"><circle cx="13" cy="27" r="10"/><circle cx="51" cy="27" r="10"/><path d="M13 27l10-16h18l10 16M23 11l9 16 9-16M30 7h7"/></svg><b>Use the sample</b><small>an e-bike, 161 parts</small></button>
    <div class="own"><label for="paste"><b>Or paste your own list</b></label><small>one part per line: part number, name, quantity per unit, target price (optional)</small>
      <textarea id="paste" rows="6" aria-describedby="listError" placeholder="EB1-FRM-001, Frame, 1, 95&#10;EB1-BLT-M5, Bolt M5x12, 24, 0.04"></textarea>
      <span class="row"><input type="file" aria-label="Upload a parts list" id="file" accept=".csv,.tsv,.txt"><button id="usePaste">Use this list</button></span><small id="listError" role="alert"></small></div>
  </div>`;
  const input = $('#units'), error = $('#listError'), paste = $('#paste'), upload = $('#file');
  const sample = $('#sample'), submit = $('#usePaste');
  function busy(value) { for (const el of [sample, submit, upload, input, paste]) el.disabled = value; }
  sample.onclick = async () => {
    if (!input.reportValidity()) return;
    busy(true);
    try {
      const list = await sampleList();
      if (sample.isConnected) useList(list, input.valueAsNumber);
    } catch { error.textContent = 'Could not load the sample. Retry or paste your list.'; }
    finally { busy(false); }
  };
  upload.onchange = async () => {
    const file = upload.files[0];
    if (!file) return;
    busy(true);
    try { paste.value = await file.text(); error.textContent = ''; }
    catch { error.textContent = 'Could not read the file. Paste the list instead.'; }
    finally { busy(false); upload.value = ''; }
  };
  submit.onclick = () => {
    if (!input.reportValidity()) return;
    let list;
    try { list = parseList(paste.value); }
    catch (e) { error.textContent = e.message; paste.focus(); return; }
    useList(list, input.valueAsNumber);
  };
}
function paintLog() { $('#log').innerHTML = S.log.slice().reverse().slice(0, 60).map(x => `<li class="${x.kind}">${esc(x.text)}</li>`).join(''); }
function render() {
  picked = 0; $('.trymain').dataset.stage = S.stage; $('#restart').hidden = S.stage === 'parts';
  stages(); stageBody(); paintGrid(); side(); paintLog(); $('#detail').innerHTML = $('#detailBelow').innerHTML = '';
}
function restart() { gen++; localStorage.removeItem(KEY); localStorage.removeItem(SUP_KEY); S = fresh(); SUP = { received: {}, stock: {} }; plug = false; render(); }

$('#restart').onclick = () => { if (S.stage !== 'order' || confirm('Start over? The order in progress is cleared.')) restart(); };
$('#grid').onclick = (e) => { const c = e.target.closest('.cell'); if (c) detail(+c.dataset.n); };

// ---------- start: carry on from wherever it was ----------
if (S.stage === 'order' && S.running && !S.ask) { recover(); S.recoverShown = true; save(); }
render();
if (S.stage === 'offers' && S.lines.some(l => !l.offers)) readOffers();
if (S.stage === 'order' && S.running && !S.ask) setTimeout(work, 2500);
if (S.stage === 'deliver' && !S.ask) askLate() && render();
