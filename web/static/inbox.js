// The manager's inbox on a phone: each open question as one card, one button per answer, and
// Stop at the top. The key in the page address (?k=...) goes with every request.
const K = new URLSearchParams(location.search).get('k') || '';
const H = { 'content-type': 'application/json', 'x-inbox-key': K };
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const usd = (v) => v == null ? '–' : 'USD ' + Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 });
let stopped = false, sending = false;

function draw(d) {
  stopped = !!d.stopped;
  $('#stop').textContent = stopped ? 'Resume' : 'Stop every order';
  $('#stop').classList.toggle('on', stopped);
  const head = stopped ? `<p class="stopped">Stopped: ${esc(d.stopped.reason)}. Every order waits.</p>` : '';
  if (!d.run) { $('#asks').innerHTML = head + '<p class="quiet">No run yet. Start one on the demo page.</p>'; return; }
  if (!d.asks.length) { $('#asks').innerHTML = head + '<p class="quiet">Nothing to answer. The run carries on by itself.</p>'; return; }
  $('#asks').innerHTML = head + d.asks.map(card).join('');
  document.querySelectorAll('.opt').forEach(b => b.onclick = () => answer(b.dataset.ask, b.dataset.opt, b));
  document.querySelectorAll('.sign').forEach(b => b.onclick = () => sign(b.dataset.ask, b.dataset.yes === '1', b));
}

const who = (a) => a.escalated ? `<p class="for">For you as ${esc(a.for)}: nobody answered in time</p>` : '';
const opts = (a) => a.options.map(o => `<button class="opt ${['skip', 'start_later'].includes(o.id) ? 'quietbtn' : ''}" data-ask="${esc(a.id)}" data-opt="${esc(o.id)}">${esc(o.text)}</button>`).join('');

function card(a) {
  if (a.kind === 'late') return `<section class="card">
    <p class="part">${esc(a.part)} <i>line ${a.line}</i></p>
    <h2>${esc(a.title)}</h2>
    <div class="was"><span>Arrives<b>week ${a.delivery?.eta_week ?? '–'}</b></span>
      <span>Build starts<b>week ${a.delivery?.start_week ?? '–'}</b></span></div>
    ${opts(a)}</section>`;
  if (a.kind === 'unknown') return `<section class="card">${who(a)}
    <p class="part">${esc(a.part)} <i>line ${a.line}</i></p>
    <h2>${esc(a.title)}</h2>
    ${a.order?.qty ? `<div class="was"><span>Sent<b>${a.order.qty} × ${usd(a.order.unit_price)}</b></span><span>Answer<b>none · not found</b></span></div>` : ''}
    <p class="rule">${esc(a.note || '')}</p>
    ${opts(a)}</section>`;
  if (a.kind === 'sign') {
    const p = a.package_summary;
    const what = a.event === 'director_line' ? `Line ${a.line}: ${esc(a.choice)}${a.extra_usd ? `, ${usd(a.extra_usd)} more` : ''}` : `The whole order, ${usd(a.total)}`;
    const pkg = p ? `<div class="pkg"><span><b>${p.lines}</b> lines</span><span><b>${p.compared_lines}</b> compared</span>
        <span><b>${p.sole_source_lines}</b> one supplier</span></div>
      <div class="rec">${Object.entries(p.suppliers || {}).map(([k, r]) => `<span>${esc(k)}<b>${r.on_time_pct ?? '–'}% on time</b>${r.deliveries} deliveries</span>`).join('')}</div>` : '';
    return `<section class="card">${who(a)}<p class="part">${a.event === 'director_line' ? 'Second signature' : 'Approve the order'}</p>
      <h2>${what}</h2>${pkg}
      <button class="sign" data-ask="${esc(a.id)}" data-yes="1">Sign</button>
      <button class="sign quietbtn" data-ask="${esc(a.id)}" data-yes="0">Do not sign</button></section>`;
  }
  return `<section class="card">${who(a)}
    <p class="part">${esc(a.part)} <i>line ${a.line}</i></p>
    <h2>${esc(a.title)}</h2>
    <div class="was"><span>Approved<b>${usd(a.approved?.unit_price)} × ${a.approved?.qty ?? '–'}</b></span>
      <span>Now<b>${usd(a.now?.unit_price)} · ${a.now?.stock ?? '–'} in stock</b></span></div>
    ${(a.rule || []).map(r => `<p class="rule">${esc(r)}</p>`).join('')}
    ${opts(a)}</section>`;
}

async function sign(ask, yes, b) {
  if (sending) return; sending = true; b.classList.add('sending');
  try {
    const r = await fetch(`/api/asks/${encodeURIComponent(ask)}/answer`, { method: 'POST', headers: H, body: JSON.stringify({ approve: yes }) });
    if (!r.ok) alert((await r.json()).detail || 'Not delivered; try again.');
  } finally { sending = false; poll(true); }
}

async function answer(ask, opt, b) {
  if (sending) return; sending = true; b.classList.add('sending');
  try {
    const r = await fetch(`/api/asks/${encodeURIComponent(ask)}/answer`, { method: 'POST', headers: H, body: JSON.stringify({ option: opt }) });
    if (!r.ok) alert((await r.json()).detail || 'Not delivered; try again.');
  } finally { sending = false; poll(true); }
}

$('#stop').onclick = async () => {
  await fetch(stopped ? '/api/resume' : '/api/stop', { method: 'POST', headers: H, body: JSON.stringify({ source: 'Stop button on the phone inbox' }) });
  poll(true);
};

async function poll(once) {
  try {
    const r = await fetch('/api/inbox', { headers: H });
    if (r.status === 403) { $('#asks').innerHTML = '<p class="quiet">Open the link shown on the demo page; it carries the inbox key.</p>'; return; }
    if (!sending) draw(await r.json());
  } catch (e) { $('#asks').innerHTML = `<p class="quiet">The console is not answering: ${esc(e.message)}</p>`; }
  if (!once) setTimeout(poll, 1000);
}
poll();
