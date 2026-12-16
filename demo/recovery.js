// The demo: the whole purchasing run, one picture per scene, moving, built from the recorded run's own data
// (demo/data, written by scripts/build_demo.py) and the bike's parts art (demo/img/parts).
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
const LOGO = `<svg class="logo-eye" viewBox="0 0 28 28" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 14s4-7 11-7 11 7 11 7-4 7-11 7S3 14 3 14z"/><circle cx="14" cy="14" r="3.5" fill="currentColor" stroke="none"/></svg>`;
// a number that counts up to its value when its scene starts
const count = (to, cls = '', from = 0) => `<b class="count ${cls}" data-from="${from}" data-to="${to}">${number(to)}</b>`;

// Which bike part picture stands for an order line (as on the step-by-step page)
const LINE_PIECE = { 16: 'saddle', 17: 'saddle', 18: 'saddle', 122: 'cockpit', 123: 'cockpit', 124: 'cockpit', 127: 'light_f', 128: 'light_r' };
const KIND_PIECE = { frame: 'frame', cockpit: 'cockpit', brakes: 'brake_f', drivetrain: 'drive', accessories: 'rack', electrical: 'battery', wheels: 'wheel_r' };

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
  const pic = n => LINE_PIECE[n] || KIND_PIECE[lineOf(n)?.kind] || 'frame';
  const close = n => `<img src="img/parts/close-${pic(n)}.webp" alt="">`;
  const display = lineOf(line), battery = lineOf(why.line);
  const split = story.results[why.line].orders;
  const pkg = approvals.package;
  const hold = (app, label) => (apps.find(a => a.id === app)?.holds || []).find(([k]) => String(k).startsWith(label))?.[1];
  const crewTasks = (+hold('crewai', 'Line matcher: tasks') || 0) + (+hold('crewai', 'Card writer: tasks') || 0);
  const first = board.lines.slice(0, 14);
  const nodes = Object.fromEntries(flow.nodes.map(n => [n.id, n]));
  const { policy, price } = approvals;
  const nobody = approvals.nobody[0];
  const accept = price.options.find(o => o.id === 'accept');
  const chosen = price.options.find(o => o.id === price.answer.option);

  return {
    intro: `<div class="brandshot">${LOGO}<b>Look Again</b><span>buys every part for the build · once · only with approval</span></div>`,

    bike: `<div class="assemble">${bike(P, 'build')}
      <div class="facts"><p class="tally">${count(board.lines.length)}<span>order lines</span></p><p class="tally">${count(build.bikes_buildable)}<span>bikes · week ${build.start_week_planned}</span></p></div></div>`,

    read: `<div class="hook">
      <div class="win ticker"><p class="bar"><i></i><i></i><i></i><span>Supplier offers</span></p>
        <div class="rows"><ol style="--rows:${first.length}">${first.map(l => `<li>${close(l.line)}<span><b>${esc(l.name)}</b><small>line ${l.line} · ×${number(l.qty)}</small></span>${svg(I.check, 'ic ok')}</li>`).join('')}</ol></div></div>
      <p class="tally">${count(nodes.read.n)}<span>lines read</span></p></div>`,

    match: `<div class="match">
      <div class="batches">${Array.from({ length: nodes.match.n }, (_, i) => `<div class="bt" style="--i:${i}">${close(board.lines[i * 18].line)}<small>batch ${i + 1}</small></div>`).join('')}</div>
      <div class="facts"><p class="tally">${count(pkg.compared_lines)}<span>lines with suppliers to compare</span></p><p class="sub">${number(pkg.sole_source_lines)} lines have one supplier</p></div></div>`,

    approve: `<div class="phones">${[['Purchasing manager', 1], ['Operations director', 2]].map(([who, k]) =>
      phone(who, `<div class="card"><small>Purchase order EB-1</small><b>Approve the whole order?</b>
        <p class="chips"><span><em>${number(pkg.lines)}</em> lines</span><span><em>${usd(pkg.total_usd)}</em></span></p>
        <span class="btn t${k}"><span class="ask">Approve</span><span class="did">${svg(I.check)} Signed</span></span><i class="tap t${k}"></i></div>`)).join('')}</div>`,

    nobody: `<div class="nobody">
      ${phone('Purchasing manager', `<div class="note n0"><small>Purchase order EB-1</small><b>Approve the whole order?</b></div>
        <div class="note n1"><small>after ${policy.remind_h} h</small><b>Reminder</b></div>`)}
      <p class="hop">after ${policy.deputy_h} h ${svg('<path d="M4 12h15m-6-6 6 6-6 6"/>')}</p>
      ${phone(nobody.to.replace(/^./, c => c.toUpperCase()), `<div class="card"><small>Purchase order EB-1</small><b>Approve the whole order?</b>
        <span class="btn t2"><span class="ask">Approve</span><span class="did">${svg(I.check)} Signed</span></span><i class="tap t2"></i></div>`)}</div>`,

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

    brakes: `<div class="brakes">
      <ol class="limits">${approvals.brakes.list.map(b => `<li class="${b.id === approvals.brakes.tripped ? 'trip' : ''}">${esc(b.limit)}</li>`).join('')}</ol>
      <div class="stopper"><span class="stop">STOP</span><p class="wait">everything waits</p><span class="resume">${svg(I.check)} Resume · by a person</span></div></div>`,

    crash: `<div class="crash">
      <div class="worker w1">${svg(I.worker, 'ic big')}<b>Worker 1</b><small class="alive">ordering</small><small class="dead">killed</small></div>
      <div class="order">${close(line)}<b>${esc(display.name)} ×${number(sent.qty)}</b><small>line ${line}</small>${svg(I.send, 'ic plane')}</div>
      <div class="supplier">${svg(I.box, 'ic big')}<b>Supplier</b></div>
      <div class="reply">reply ${svg(I.x, 'ic lost')}</div></div>`,

    resume: `<div class="handover">
      <div class="worker w1 off">${svg(I.worker, 'ic big')}<b>Worker 1</b><small>killed</small></div>
      <div class="history"><p>${svg(I.history)} Diagrid Catalyst · same workflow</p><div class="ticks"><i></i></div>
        <p class="tally">${count(after.kept_steps)}<span>finished steps kept</span></p></div>
      <div class="worker w2">${svg(I.worker, 'ic big')}<b>Worker 2</b><small>at line ${line}</small></div></div>`,

    lookup: `<div class="lookup">
      <div class="win list"><p class="bar"><i></i><i></i><i></i><span>Supplier · orders</span></p>
        ${story.orders.slice().sort((a, b) => a.line - b.line).slice(0, 3).map(o => `<p class="row${o.line === line ? ' hit' : ''}">#${o.order_id}<span>line ${o.line} · ${esc(lineOf(o.line)?.name || '')} ×${number(o.qty)}</span></p>`).join('')}
        <span class="lens">${svg(I.search, 'ic big')}</span></div>
      <div class="verdict"><p class="pill ok">${svg(I.check)} order #${sent.order_id} is there</p><p class="pill no">Resend</p>
        <p class="nums"><b>${number(nodes.lookup.n)}</b> lookup <b>${number(proof.sent_twice)}</b> resends</p></div></div>`,

    battery: `<div class="battery">
      <div class="stock">${close(why.line)}<b>${esc(battery.name)}</b><div class="gauge"><i style="--to:${split[0].qty / why.qty}"></i></div>
        <p><em>${number(split[0].qty)}</em> in stock · ${number(why.qty)} needed</p></div>
      ${phone('Purchasing manager', `<div class="card"><small>Line ${why.line} changed</small><b>${number(split[0].qty)} in stock. Split it?</b>
        <p class="opts"><span class="btn t1"><span class="ask">split</span><span class="did">split</span></span><span class="opt">wait</span><span class="opt">skip</span></p><i class="tap t1"></i></div>`)}
      <div class="bars">${split.map((o, k) => `<p><span>${k ? 'second supplier' : 'first supplier'}</span><i style="--w:${o.qty / why.qty}"></i><b>${number(o.qty)}</b></p>`).join('')}</div></div>`,

    acks: `<div class="acks">
      <div class="dots">${board.lines.map((l, i) => `<i style="--i:${i}"></i>`).join('')}</div>
      <div class="facts"><p class="tally">${count(nodes.done.n)}<span>of ${number(board.lines.length)} lines bought</span></p><p class="sub">${number(nodes.acks.n)} supplier confirmations</p></div></div>`,

    late: `<div class="weeks">
      <div class="cal">${[1, 2, 3, 4].map(w => `<div class="wk${w === build.start_week ? ' start' : ''}"><small>week ${w}</small>${w === build.start_week ? '<b>build</b>' : ''}</div>`).join('')}
        ${build.replans.map((r, k) => `<div class="late l${k}">${close(r.line)}<span>${esc(lineOf(r.line)?.name || 'line ' + r.line)}</span></div>`).join('')}</div>
      <div class="paid">${build.replans.map(r => `<p>${svg(I.truck)}<b>${usd(r.extra_usd)}</b><span>rush · paid ${r.paid === 1 ? 'once' : r.paid + ' times'}</span></p>`).join('')}</div></div>`,

    done: `<div class="assemble glow">${bike(P, 'built')}
      <div class="facts"><p class="tally">${count(build.bikes_buildable)}<span>bikes clear to build</span></p><p class="sub">week ${build.start_week}, as planned</p></div></div>`,

    proof: `<div class="proof">
      <p class="tally">${count(proof.boots)}<span>workers</span></p><p class="tally"><b>1</b><span>workflow</span></p>
      <p class="tally zero">${count(proof.sent_twice)}<span>duplicate orders</span></p>
      <p class="tally zero">${count(proof.not_covered)}<span>orders without approval</span></p>
      <p class="foot">${number(proof.decisions)} decisions replayed from ${number(proof.records)} trace records · ${number(proof.decisions_wrong)} differ</p></div>`,

    apps: `<div class="apps"><div class="wire"><i></i></div>${[
      ['diagrid', 'Diagrid Catalyst', count(after.kept_steps), 'steps kept'],
      ['relate', 'Relate', count(proof.orders), 'orders remembered'],
      ['rulegate', 'Rulegate', count(proof.checks), 'checks'],
      ['crewai', 'CrewAI', count(crewTasks), 'agent tasks'],
      ['nasiko', 'Nasiko', count(proof.nasiko_records), 'trace records'],
    ].map(([id, name, n, what], i) => `<div class="app a-${id}" style="--i:${i}"><span class="dot"></span><b>${name}</b><p class="tally sm">${n}<span>${what}</span></p></div>`).join('')}</div>`,

    end: `<div class="brandshot">${LOGO}<b>Look Again</b><span>every part · bought once · only with approval</span><a href="https://github.com/tony-workbench/look-again">github.com/tony-workbench/look-again</a></div>`,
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

async function start() {
  const [allScenes, story, flow, approvals, why, board, apps, P] = await Promise.all([
    'data/recovery.json', 'data/story.json', 'data/flow.json', 'data/approvals.json', 'data/why__131.json',
    'data/board__s0-look_again.json', 'data/apps.json', 'img/parts/parts.json'].map(read));
  const capture = params.has('capture');
  const scenes = allScenes;
  const panels = visuals({ story, flow, approvals, why, board, apps, P });
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches && !capture;
  const stage = document.querySelector('#stage');
  const scene = document.querySelector('#scene');
  const counter = document.querySelector('#counter');
  const phases = [...document.querySelectorAll('.phases li')];
  const [back, play, next] = ['back', 'play', 'next'].map(id => document.getElementById(id));
  document.body.classList.toggle('capture', capture);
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
    }, Math.max(6500, scenes[index].say.split(/\s+/).length * 420));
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
    if (!capture && ['lookup', 'proof'].includes(slide.id)) {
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
    index = Math.max(0, scenes.findIndex(slide => `#${slide.id}` === location.hash));
    show();
  }
  window.showScene = id => { location.hash = id; };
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
