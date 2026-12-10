// The presentation uses the same recorded evidence as the full demo.
const params = new URLSearchParams(location.search);
const oldScreen = /^#(?:story|workflow|approvals|apps)(?:\/|$)/;
if (params.has('live') || oldScreen.test(location.hash)) {
  location.replace('live.html' + location.search + location.hash);
} else {
  start().catch(error => {
    document.querySelector('#scene-title').textContent = 'The recorded run could not load';
    console.error(error);
  });
}

async function read(name) {
  const response = await fetch(`data/${name}.json`);
  if (!response.ok) throw new Error(`Could not load ${name}: ${response.status}`);
  return response.json();
}

const arrow = '<span class="arrow" aria-hidden="true">→</span>';
const chain = (...nodes) => `<div class="chain">${nodes.join(arrow)}</div>`;
const number = value => Number(value).toLocaleString('en-US');
const icons = {
  compare: '<path d="M3 18V9h4v9m3 0V5h4v13m3 0V2h4v16M2 21h20"/>',
  power: '<path d="M12 2v10m-5-7a8 8 0 1 0 10 0"/>',
  trace: '<path d="m5 6 3 3 5-5M11 11h8M5 14l3 3 5-5m-2 7h8"/>',
  box: '<path d="m3 7 9-4 9 4v11l-9 3-9-3zm0 0 9 4 9-4m-9 4v10M7 5l9 4"/>',
  check: '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  send: '<path d="m3 11 18-7-7 17-3-7-8-3zm8 3 6-6"/>',
  receipt: '<path d="M5 3h14v18l-3-2-4 2-4-2-3 2zm4 5h6m-6 4h6"/>',
  worker: '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M12 16v4m-4 0h8m-9-9 2-2-2-2m5 5h4"/>',
  replay: '<path d="M4 10a8 8 0 1 1 1 7m-2-12v6h6m3-4v5l3 2"/>',
  memory: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  search: '<circle cx="10" cy="10" r="6"/><path d="m15 15 6 6"/>',
  skip: '<path d="m4 6 10 6-10 6zm13 0v12m4-15L3 21"/>',
  next: '<path d="M4 12h16m-6-6 6 6-6 6"/>',
  battery: '<rect x="3" y="7" width="17" height="10" rx="2"/><path d="M22 10v4m-15-4v4"/>',
  phone: '<rect x="6" y="2" width="12" height="20" rx="2"/><path d="m9 11 2 2 4-4m-4 6h2"/>',
};
const icon = name => name ? `<svg class="node-icon" viewBox="0 0 24 24" aria-hidden="true">${icons[name]}</svg>` : '';
const node = (label, detail = '', tag = '', tone = '', pictogram = '') => `<div class="node ${tone}">
  ${icon(pictogram)}
  ${tag ? `<mark>${tag}</mark>` : ''}<strong>${label}</strong>${detail ? `<small>${detail}</small>` : ''}
</div>`;

function visuals(story, flow, score, why) {
  const { proof } = flow;
  const { build, before, after, crash_line: line } = story;
  const part = story.orders.find(order => order.line === line);
  const batteries = story.results[why.line].orders;
  const reads = flow.nodes.find(step => step.id === 'read').n;
  const strategies = score.runs.filter(run => run.crash).length;
  const scratch = score.runs.find(run => run.crash && run.mode === 'scratch');
  const focus = `<p class="route"><b>Line ${number(line)}</b> · E-bike display</p>`;
  return {
    brief: `<div class="split"><p class="metric"><b>${number(reads)}</b><span>purchase lines</span></p>
      <img class="hero-image" src="img/recovery-workshop.webp" alt="Illustration of an e-bike assembly shop"></div>`,
    durability: chain(
      node(`${number(strategies)} strategies`, 'Same crash', 'Compare', '', 'compare'),
      node('Chaos tests', 'Crashes · late approvals', 'Interrupt', '', 'power'),
      node('Trace replay', 'Audit the outcome', 'Verify', 'active', 'trace')
    ),
    compare: `<p class="route">Same crash · duplicate orders</p><div class="choice comparison">
      ${node(number(scratch.red.duplicate_orders), 'Restart from scratch', '', 'stop')}
      ${node(number(proof.sent_twice), 'Look Again', '', 'active')}
    </div>`,
    ordering: chain(
      node('Match offers', '', 'CrewAI', '', 'search'),
      node('Approve', 'Manager + director', '', '', 'check'),
      node(`${number(before.orders_recorded)} lines saved`, 'Orders are underway', 'Diagrid Catalyst', 'active', 'box')
    ),
    break: focus + chain(
      node('Request sent', `${number(part.qty)} displays`, 'Order', '', 'send'),
      node('Worker killed', 'Immediately after send', 'Break', 'stop', 'power'),
      node('Reply not saved', 'Supplier status unknown', 'Receipt', 'wait', 'receipt')
    ),
    unknown: focus + `<div class="choice">
      ${node('Supplier has it', 'Resending risks a duplicate', '', 'wait', 'receipt')}
      ${node('Supplier never got it', 'Skipping leaves a shortage', '', 'wait', 'box')}
    </div>`,
    resume: chain(
      node('Worker 1', 'Interrupted', '', 'stop', 'worker'),
      node('Same workflow', `${number(after.kept_steps)} finished steps kept`, 'Diagrid Catalyst', 'active', 'replay'),
      node('Worker 2', `Resumes at line ${number(line)}`, '', '', 'worker')
    ),
    memory: focus + chain(
      node('Order begun', 'No confirmation saved', 'Relate', 'active', 'memory'),
      node('Approval + budget', 'Read from the graph', 'Relate', '', 'receipt')
    ),
    lookup: focus + chain(
      node('Look up first', 'Before a resend', 'Rulegate', '', 'search'),
      node(`Order #${part.order_id}`, 'Supplier has it', 'Supplier lookup', 'active', 'check')
    ),
    skip: focus + chain(
      node(`Order #${part.order_id}`, 'Save the original order', 'Relate', 'active', 'memory'),
      node('Resend', 'Skipped', '', 'closed', 'skip'),
      node('Next line', 'Continue the workflow', '', '', 'next')
    ),
    approval: `<p class="route"><b>Line ${number(why.line)}</b> · Battery pack</p>` + chain(
      node(`${number(batteries[0].qty)} in stock`, `${number(why.qty)} needed`, 'Stock changed', 'warn', 'battery'),
      node('Manager approves', 'Split this line only', 'Approval card', '', 'phone'),
      `<div class="branch">
        ${node(`${number(batteries[0].qty)} packs`, 'Original supplier', '', 'active')}
        ${node(`${number(batteries[1].qty)} packs`, 'Second supplier', '', 'active')}
      </div>`
    ),
    isolate: `<div class="choice">
      ${node(`Line ${number(why.line)} waits`, 'Manager approval', 'Child workflow', 'warn', 'phone')}
      ${node('Other lines continue', 'Existing approvals still apply', 'Main workflow', 'active', 'next')}
    </div>`,
    track: chain(
      node('Weekly check', 'Simulated delivery week', 'Diagrid Catalyst', '', 'replay'),
      node(`${number(build.replans.length)} parts running late`, 'Production at risk', '', 'warn', 'box'),
      node('Approve expedite', 'Manager reviews the cost', '', 'active', 'phone')
    ),
    delivery: `<div class="split prod"><p class="metric"><b>${number(build.bikes_buildable)}</b><span>bikes cleared to build · week ${number(build.start_week)}</span></p>
      <img class="hero-image" src="img/parts/bike.webp" alt="Complete e-bike"></div>
      <p class="route">${number(build.replans.length)} late parts expedited · each paid once</p>`,
    audit: chain(
      node(`${number(proof.records)} trace records`, 'Across both workers', 'Nasiko', '', 'trace'),
      node(`${number(proof.decisions)} decisions replayed`, '', 'Rulegate', '', 'replay'),
      node(`${number(proof.decisions_wrong)} differences`, 'All decisions matched', '', 'active', 'check')
    ),
    proof: `<div class="chain proof">
      ${node(number(proof.boots), 'workers')}
      ${node(proof.instance === story.instance ? '1' : '—', 'workflow')}
      ${node(number(proof.sent_twice), 'duplicate orders', '', 'active')}
      ${node(number(proof.not_covered), 'unapproved orders', '', 'active')}
    </div><p class="route"><b>Nasiko trace</b> · ${number(proof.records)} records across the crash</p>`,
  };
}

async function start() {
  const [allScenes, story, flow, score, why] = await Promise.all(
    ['recovery', 'story', 'flow', 'scoreboard', 'why__131'].map(read)
  );
  const capture = params.has('capture');
  const scenes = capture ? allScenes : allScenes.filter(scene => !scene.videoOnly);
  const panels = visuals(story, flow, score, why);
  const stage = document.querySelector('#stage');
  const scene = document.querySelector('#scene');
  const counter = document.querySelector('#counter');
  const phases = [...document.querySelectorAll('.phases li')];
  const [back, play, next] = ['back', 'play', 'next'].map(id => document.getElementById(id));
  document.body.classList.toggle('capture', capture);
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
    }, Math.max(6000, scenes[index].say.split(/\s+/).length * 440));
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
    panel.innerHTML = `<div>${panels[slide.id]}</div>`;
    scene.replaceChildren(title, panel);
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
    index = Math.max(0, scenes.findIndex(slide => `#${slide.id}` === location.hash));
    show();
  }
  fromHash();
  addEventListener('hashchange', fromHash);
  addEventListener('keydown', event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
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
