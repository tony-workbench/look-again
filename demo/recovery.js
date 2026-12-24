// The recorded run in ten pictures, one message each, moving, built from the recorded run's own data
// (demo/data, written by scripts/build_demo.py) and the bike's parts art (demo/img/parts).
import { piecesOf } from './shared/pieces.js';

const params = new URLSearchParams(location.search);
const oldScreen = /^#(?:story|workflow)(?:\/|$)/;
if (params.has('live') || oldScreen.test(location.hash)) {
  location.replace('live.html' + location.search + location.hash);
} else {
  start().catch(error => {
    document.querySelector('#scene-title').textContent = 'The recorded run did not load. Check the connection, then reload the page.';
    document.querySelector('.controls').hidden = true;
    console.error(error);
  });
}

async function read(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`Could not load ${path}: ${response.status}`);
  return response.json();
}

const number = value => Number(value).toLocaleString('en-US');
const usd = value => '$' + Number(value).toLocaleString('en-US', Number.isInteger(+value) ? {} : { minimumFractionDigits: 2, maximumFractionDigits: Math.abs(value) < 1 ? 4 : 2 });
const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
const svg = (d, cls = 'ic') => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${d}</svg>`;
const I = {
  power: '<path d="M12 3v9m-5.5-6.2a8 8 0 1 0 11 0"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7"/>',
  shield: '<path d="M12 3 4.5 6v6c0 4.5 3.2 7.6 7.5 9 4.3-1.4 7.5-4.5 7.5-9V6z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  send: '<path d="m3 11 18-7-7 17-3-7zm8 3 7-7"/>',
  box: '<path d="m3 7 9-4 9 4v10l-9 4-9-4zm0 0 9 4 9-4m-9 4v10"/>',
  worker: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8m-4-4v4"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.5 15.5 5 5"/>',
  truck: '<path d="M2 6h11v10H2zm11 4h4l3 3v3h-7zM6 19a2 2 0 1 0 0-.1M17 19a2 2 0 1 0 0-.1"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  history: '<path d="M4 11a8 8 0 1 1 2.3 5.7M4 5v6h6M12 8v4l3 2"/>',
};
// no photo shows the display, so it is drawn, as on the first screen
const SCREEN = '<svg class="screen" viewBox="0 0 48 36" aria-hidden="true"><rect x="2" y="2" width="44" height="32" rx="6" fill="#14171a"/><path d="M10 24a14 14 0 0 1 28 0" fill="none" stroke="#fff" stroke-width="4" stroke-linecap="round"/><path d="m24 24 7-8" stroke="#ffcc00" stroke-width="4" stroke-linecap="round"/></svg>';
// a number that counts up to its value when its scene starts
const count = (to, cls = '', from = 0) => `<b class="count ${cls}" data-from="${from}" data-to="${to}">${number(to)}</b>`;

function bike(P, cls = '', skip = []) {
  const order = P.order || P.pieces.map(p => p.id);
  const pieces = order.map(id => P.pieces.find(p => p.id === id)).filter(p => !skip.includes(p.id));
  return `<svg class="bike ${cls}" viewBox="-70 -110 1940 1200" role="img" aria-label="The EB-1 e-bike">
    <image href="img/parts/bike.webp" width="${P.w}" height="${P.h}" class="ghost"/>
    ${skip.map(id => `<image href="img/parts/piece-${id}.webp" width="${P.w}" height="${P.h}" class="missing"/>`).join('')}
    ${pieces.map((p, i) => `<g class="pc" style="--x:${p.off[0] * 2.4}px;--y:${p.off[1] * 2.4}px;--i:${i}"><image href="img/parts/piece-${p.id}.webp" width="${P.w}" height="${P.h}"/></g>`).join('')}
  </svg>`;
}
const phone = (who, body) => `<div class="phone"><div class="notch"></div><p class="who">${esc(who)}</p>${body}</div>`;

function visuals(d) {
  const { story, flow, approvals, why, board, apps, P } = d;
  const { proof } = flow;
  const { build, after, crash_line: line } = story;
  const sent = story.orders.find(order => order.line === line);
  const receipt = proof.receipt;
  if (!proof.ok || proof.instance !== story.instance || proof.records !== proof.nasiko_records ||
      !(proof.records > 0) || proof.sent_twice !== 0 || proof.not_covered !== 0 ||
      receipt?.line !== line || receipt.order_id !== sent?.order_id ||
      story.orders.filter(o => o.line === line).length !== 1 ||
      receipt.sent_by !== story.boots[0] || receipt.found_by !== story.boots[1] ||
      receipt.sent_by === receipt.found_by || proof.boots !== story.boots.length) {
    throw new Error('Receipt, trace and recorded run disagree');
  }
  const lineOf = n => board.lines.find(l => l.line === n);
  const pic = n => piecesOf(n, lineOf(n)?.kind)[0] || 'frame';
  const close = n => n === line ? SCREEN : `<img src="img/parts/close-${pic(n)}.webp" alt="">`;
  const display = lineOf(line), battery = lineOf(why.line);
  const split = story.results[why.line].orders;
  const pkg = approvals.package;
  const first = board.lines.slice(0, 14);
  const nodes = Object.fromEntries(flow.nodes.map(n => [n.id, n]));
  const { policy, price } = approvals;
  const accept = price.options.find(o => o.id === 'accept');
  const chosen = price.options.find(o => o.id === price.answer.option);

  return {
    bike: `<div class="assemble">${bike(P, 'build')}
      <div class="facts"><p class="tally">${count(board.lines.length)}<span>order lines</span></p><p class="tally">${count(build.bikes_buildable)}<span>bikes · week ${build.start_week_planned}</span></p></div></div>`,

    read: `<div class="hook">
      <div class="win ticker"><p class="bar"><i></i><i></i><i></i><span>Supplier offers</span></p>
        <div class="rows"><ol style="--rows:${first.length}">${first.map(l => `<li>${close(l.line)}<span><b>${esc(l.name)}</b><small>line ${l.line} · ×${number(l.qty)}</small></span>${svg(I.check, 'ic ok')}</li>`).join('')}</ol></div></div>
      <p class="tally">${count(nodes.read.n)}<span>lines read</span></p></div>`,

    approve: `<div class="phones">${[['Purchasing manager', 1], ['Operations director', 2]].map(([who, k]) =>
      phone(who, `<div class="card"><small>Purchase order EB-1</small><b>Approve the whole order?</b>
        <p class="chips"><span><em>${number(pkg.lines)}</em> lines</span><span><em>${usd(pkg.total_usd)}</em></span></p>
        <span class="btn t${k}"><span class="ask">Approve</span><span class="did">${svg(I.check)} Signed</span></span><i class="tap t${k}"></i></div>`)).join('')}
      <p class="sub">No answer? A reminder after ${policy.remind_h} h, a deputy after ${policy.deputy_h} h.</p></div>`,

    orders: `<div class="conveyor">
      <div class="lane">${[1, 2, 44, 60, 90, 100, 110, 118, 140, 150].concat([1, 2, 44, 60, 90]).map((n, i) => `<span class="part" style="--i:${i}">${close(n)}</span>`).join('')}</div>
      <div class="gate">${svg(I.shield, 'ic big')}<b>Rulegate</b><small>approved?</small></div>
      <div class="supplier">${svg(I.box, 'ic big')}<b>Supplier</b><p class="tally sm">${count(proof.orders)}<span>orders</span></p></div></div>`,

    price: `<div class="price">
      <div class="tag">${close(price.line)}<b>${esc(lineOf(price.line).name)}</b><small>line ${price.line} · ×${number(price.approved.qty)}</small>
        <p class="was"><span>approved</span><em>${usd(price.approved.unit_price)}</em></p>
        <p class="now"><span>supplier says</span><em>${usd(price.now.unit_price)}</em></p></div>
      ${phone('Purchasing manager', `<div class="card"><small>Line ${price.line} · price rose</small><b>Bill the approved ${usd(price.approved.unit_price)}?</b>
        <p class="opts"><span class="btn t1"><span class="ask">bill ${usd(price.approved.unit_price)}</span><span class="did">${svg(I.check)} billed</span></span><span class="opt">accept +${usd(accept.extra_usd)}</span></p><i class="tap t1"></i></div>`)}
      <p class="tally zero">${count(chosen.extra_usd)}<span>extra paid</span></p></div>`,

    crash: `<div class="crash">
      <div class="worker w1">${svg(I.worker, 'ic big')}<b>Computer</b><small class="alive">ordering</small><small class="dead">power cut</small></div>
      <div class="order">${close(line)}<b>${esc(display.name)} ×${number(sent.qty)}</b><small>line ${line}</small>${svg(I.send, 'ic plane')}</div>
      <div class="supplier">${svg(I.box, 'ic big')}<b>Supplier</b></div>
      <div class="reply">no reply ${svg(I.x, 'ic lost')}</div></div>`,

    lookup: `<div class="lookup">
      <div class="win list"><p class="bar"><i></i><i></i><i></i><span>Supplier · orders</span>${svg(I.search, 'ic lens')}</p>
        ${story.orders.slice().sort((a, b) => a.line - b.line).slice(0, 3).map(o => `<p class="row${o.line === line ? ' hit' : ''}">#${o.order_id}<span>line ${o.line} · ${esc(lineOf(o.line)?.name || '')} ×${number(o.qty)}</span></p>`).join('')}</div>
      <div class="verdict"><p class="pill ok">${svg(I.check)} order #${sent.order_id} is there</p><p class="pill no">Resend</p>
        <p class="nums"><b>${number(proof.sent_twice)}</b> sent again <b>${number(after.kept_steps)}</b> steps kept</p></div></div>`,

    battery: `<div class="battery">
      <div class="stock">${close(why.line)}<b>${esc(battery.name)}</b><div class="gauge"><i style="--to:${split[0].qty / why.qty}"></i></div>
        <p><em>${number(split[0].qty)}</em> in stock · ${number(why.qty)} needed</p></div>
      ${phone('Purchasing manager', `<div class="card"><small>Line ${why.line} changed</small><b>${number(split[0].qty)} in stock. Split it?</b>
        <p class="opts"><span class="btn t1"><span class="ask">split</span><span class="did">split</span></span><span class="opt">wait</span><span class="opt">skip</span></p><i class="tap t1"></i></div>`)}
      <div class="bars">${split.map((o, k) => `<p><span>${k ? 'second supplier' : 'first supplier'}</span><i style="--w:${o.qty / why.qty}"></i><b>${number(o.qty)}</b></p>`).join('')}</div></div>`,

    late: `<div class="weeks">
      <div class="cal">${[1, 2, 3, 4].map(w => `<div class="wk${w === build.start_week ? ' start' : ''}"><small>week ${w}</small>${w === build.start_week ? '<b>build</b>' : ''}</div>`).join('')}
        ${build.replans.map((r, k) => `<div class="late l${k}">${close(r.line)}<span>${esc(lineOf(r.line)?.name || 'line ' + r.line)}</span></div>`).join('')}</div>
      <div class="paid">${build.replans.map(r => `<p>${svg(I.truck)}<b>${usd(r.extra_usd)}</b><span>rush · paid ${r.paid === 1 ? 'once' : r.paid + ' times'}</span></p>`).join('')}</div></div>`,

    done: `<div class="assemble glow">${bike(P, 'built')}
      <div class="facts"><p class="tally">${count(build.bikes_buildable)}<span>bikes</span></p><p class="sub">week ${build.start_week}, as planned</p>
      <p class="tally sm">${count(proof.sent_twice)}<span>orders sent twice</span></p><p class="tally sm">${count(proof.not_covered)}<span>orders without approval</span></p></div></div>`,

  };
}

// numbers count from data-from to data-to over the first part of a scene
function runCounts(root, quick) {
  for (const el of root.querySelectorAll('.count')) {
    const from = +el.dataset.from, to = +el.dataset.to, ms = 1600, t0 = performance.now();
    if (quick || from === to) { el.textContent = number(to); continue; }
    const step = now => {
      const k = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - k, 3);
      el.textContent = number(Math.round(from + (to - from) * e));
      if (k < 1 && el.isConnected) requestAnimationFrame(step);
    };
    el.textContent = number(from);
    requestAnimationFrame(step);
  }
}

const SCENE_MS = 6500;
// Scenes that were joined with another one: their old addresses open that one.
const JOINED = { intro: 'bike', match: 'read', nobody: 'approve', brakes: 'orders', resume: 'lookup', acks: 'done', proof: 'done', end: 'done' };
async function start() {
  const [scenes, story, flow, approvals, why, board, apps, P] = await Promise.all([
    'data/recovery.json', 'data/story.json', 'data/flow.json', 'data/approvals.json', 'data/why__131.json',
    'data/board__s0-look_again.json', 'data/apps.json', 'img/parts/parts.json'].map(read));
  const panels = visuals({ story, flow, approvals, why, board, apps, P });
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const stage = document.querySelector('#stage');
  const scene = document.querySelector('#scene');
  const counter = document.querySelector('#counter');
  const phases = [...document.querySelectorAll('.phases li')];
  const [back, play, next] = ['back', 'play', 'next'].map(id => document.getElementById(id));
  document.body.classList.toggle('still', still);
  const dialog = document.querySelector('#receipt');
  const { receipt, nasiko_records } = flow.proof;
  const order = story.orders.find(o => o.line === receipt.line);
  const put = (id, value) => { document.getElementById(id).textContent = value; };
  put('receipt-title', `Order #${order.order_id}`);
  put('receipt-item', `Line ${order.line} · ${order.qty} displays · ${order.dist.toUpperCase()}`);
  put('sent-by', receipt.sent_by);
  put('found-by', receipt.found_by);
  put('receipt-outcome', `1 order · found ${receipt.lookup_delay} s after the crash`);
  put('receipt-proof', `${story.instance} · ${number(nasiko_records)} Nasiko records`);
  let index = 0;
  let playing = false;
  let timer;

  function pause() {
    clearTimeout(timer);
    playing = false;
    play.textContent = 'Play';
  }
  function tick() {
    clearTimeout(timer);
    if (!playing) return;
    timer = setTimeout(() => {
      if (index === scenes.length - 1) pause();
      else move(1);
    }, SCENE_MS);
  }
  function show() {
    const slide = scenes[index];
    stage.dataset.phase = slide.phase;
    stage.dataset.scene = slide.id;
    phases.forEach(phase => {
      if (phase.textContent === slide.phase) phase.setAttribute('aria-current', 'step');
      else phase.removeAttribute('aria-current');
    });
    const title = document.createElement('h1');
    title.id = 'scene-title';
    title.textContent = slide.title;
    const panel = document.createElement('div');
    panel.className = 'visual';
    panel.innerHTML = panels[slide.id];
    if (slide.id === 'lookup') {
      const button = document.createElement('button');
      button.className = 'inspect';
      button.textContent = 'View receipt ↗';
      button.onclick = () => { pause(); dialog.showModal(); };
      panel.append(button);
    }
    scene.replaceChildren(title, panel);
    // the scene's motion starts on the next frame, so it plays from its first state
    requestAnimationFrame(() => requestAnimationFrame(() => { scene.classList.add('go'); runCounts(panel, still); }));
    scene.classList.remove('go');
    counter.textContent = `${index + 1} / ${scenes.length}`;
    back.disabled = index === 0;
    next.disabled = index === scenes.length - 1;
    tick();
  }
  function move(direction) {
    index = Math.min(scenes.length - 1, Math.max(0, index + direction));
    history.replaceState(null, '', `#${scenes[index].id}`);
    show();
  }
  function fromHash() {
    if (dialog.open) dialog.close();
    const id = location.hash.slice(1);
    if (id === 'apps') return location.replace('live.html#workflow');
    index = Math.max(0, scenes.findIndex(slide => slide.id === (JOINED[id] || id)));
    show();
  }
  fromHash();
  addEventListener('hashchange', fromHash);
  addEventListener('keydown', event => {
    if (dialog.open || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      move(event.key === 'ArrowLeft' ? -1 : 1);
    }
  });
  back.onclick = () => move(-1);
  next.onclick = () => move(1);
  play.onclick = () => {
    if (playing) return pause();
    playing = true;
    play.textContent = 'Pause';
    if (index === scenes.length - 1) move(-index);
    else tick();
  };
}
document.querySelector('.skip').onclick = (e) => { e.preventDefault(); document.querySelector('#main').focus(); };   // the address keeps its step
