// The operator console: six tabs over the console's API, and one button that starts a live run.
import { ApiError, get, nextWait, post } from './api.js';
import { openQuestion, replyTo } from './questions.js';
import { read } from './shapes.js';
import * as view from './views.js';
import { cardHtml } from '/demo/shared/card.js';
import { $, errorText, newest, press } from '/demo/shared/ui.js';

/** @param {string} selector */
const select = (selector) => /** @type {HTMLSelectElement} */ ($(selector));
const el = {
  tabs: [.../** @type {NodeListOf<HTMLButtonElement>} */ (document.querySelectorAll('#tabs [role=tab]'))],
  panels: [.../** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll('[role=tabpanel]'))],
  notice: $('#notice'),
  cards: $('#cards'),
  story: $('#story'),
  scale: $('#scale'),
  liveGo: /** @type {HTMLButtonElement} */ ($('#liveGo')),
  liveMode: select('#liveMode'),
  liveState: $('#liveState'),
  strip: $('#strip'),
  openAsks: $('#openAsks'),
};
const state = {
  /** @type {{ run: string, mode: string }[]} */ runs: [], // the runs on the scoreboard; every picker lists them
  whyNone: '', // why that list is empty
  /** @type {Set<string>} */ opened: new Set(),
  live: { following: false, unchanged: 0, failures: 0, drawn: '' },
};
const FIRST_RUN = 'look_again'; // the way a picker starts on

addEventListener('unhandledrejection', (event) => {
  el.notice.textContent = errorText(event.reason);
});

// ---------- tabs ----------
let scoreboard = Promise.resolve(); // the runs come with it: a tab opened early waits for them
/** @param {HTMLButtonElement} tab */
function open(tab) {
  const name = tab.getAttribute('aria-controls');
  for (const t of el.tabs) {
    t.setAttribute('aria-selected', String(t === tab));
    t.tabIndex = t === tab ? 0 : -1;
  }
  for (const panel of el.panels) panel.hidden = panel.id !== name;
  el.notice.textContent = '';
  if (state.opened.has(name) && state.runs.length) return; // without runs, opening a tab reads them again
  state.opened.add(name);
  if (!state.runs.length) scoreboard = loadScore();
  if (name !== 'score') scoreboard.then(LOAD[name]);
}
for (const tab of el.tabs) tab.onclick = () => open(tab);
$('#tabs').onkeydown = (event) => {
  const at = el.tabs.indexOf(/** @type {HTMLButtonElement} */ (document.activeElement));
  const last = el.tabs.length - 1;
  const to = { ArrowRight: at === last ? 0 : at + 1, ArrowLeft: at ? at - 1 : last, Home: 0, End: last }[event.key];
  if (at < 0 || to === undefined) return;
  event.preventDefault();
  el.tabs[to].focus();
  open(el.tabs[to]);
};

// ---------- one run picked, one answer drawn ----------
/** @typedef {(answer: any) => any} Read gives an answer back when it has the fields the page reads, else throws */
/** Fills a place on the page from the API. A slower answer to an earlier pick is dropped.
 * @param {HTMLElement} out */
function place(out) {
  const asking = newest();
  return async (/** @type {string} */ path, /** @type {Read} */ check, /** @type {(answer: any) => string} */ draw) => {
    const isNewest = asking();
    out.innerHTML = view.loading('Loading…');
    try {
      const answer = check(await get(path));
      if (isNewest()) out.innerHTML = draw(answer);
    } catch (error) {
      if (isNewest()) out.innerHTML = view.failed(errorText(error));
    }
  };
}
/** @param {HTMLSelectElement} picker @param {string} [mode] */
function listRuns(picker, mode = FIRST_RUN) {
  picker.replaceChildren(...state.runs.map((r) => new Option(view.modeName(r.mode), r.run, false, r.mode === mode)));
  picker.disabled = !state.runs.length;
}
/** A picker of recorded runs and the place its pick is drawn in.
 * @param {HTMLSelectElement} picker @param {HTMLElement} out @param {string} path
 * @param {Read} check @param {(answer: any) => string} draw @param {string} [mode] */
function runPicker(picker, out, path, check, draw, mode) {
  listRuns(picker, mode);
  if (!state.runs.length) {
    out.innerHTML = view.empty(state.whyNone);
    return;
  }
  const fill = place(out);
  picker.onchange = () => fill(path + encodeURIComponent(picker.value), check, draw);
  fill(path + encodeURIComponent(picker.value), check, draw);
}

// ---------- scoreboard ----------
async function loadScore() {
  el.cards.innerHTML = view.loading('Loading the scoreboard…');
  $('#defs').innerHTML = view.definitions();
  try {
    const board = read.scoreboard(await get('/api/scoreboard'));
    state.runs = board.runs;
    const first = board.runs[0];
    if (first)
      el.scale.textContent = `Waits are ${first.time_scale} times shorter, people's waits ${first.human_scale} times.`;
    el.story.innerHTML = view.storyText(board.story);
    state.whyNone = board.runs.length ? '' : 'No runs on the scoreboard yet.';
    el.cards.innerHTML = board.runs.map(view.scoreCard).join('') || view.empty(state.whyNone);
  } catch (error) {
    const none = error instanceof ApiError && error.status === 404; // nothing has run yet: say what to do, not what failed
    state.whyNone = errorText(error);
    el.cards.innerHTML = none ? view.empty(state.whyNone) : view.failed(state.whyNone);
  }
}

// ---------- the live run ----------
const START = el.liveGo.textContent;
el.liveGo.onclick = async () => {
  const body = { mode: el.liveMode.value, break_at_123: true, operation_id: crypto.randomUUID() }; // one press, one run
  try {
    await press(el.liveGo, () => post('/api/live', body), { busy: 'Starting…', done: 'Running' });
    follow();
  } catch (error) {
    el.liveState.textContent = errorText(error);
  }
};
function follow() {
  if (state.live.following) return;
  state.live.following = true;
  readLive();
}
/** Reads the live run until it ends. A console that does not answer is asked again, less often each time. */
async function readLive() {
  const live = state.live;
  try {
    const run = read.live(await get('/api/live'));
    el.strip.textContent = view.stripText(run);
    const text = run.run ? view.liveText(run) : '';
    live.unchanged = text === live.drawn ? live.unchanged + 1 : 0;
    live.failures = 0;
    live.drawn = el.liveState.textContent = text;
    live.following = run.running;
  } catch (error) {
    live.failures += 1;
    el.liveState.textContent = `${live.drawn ? `${live.drawn} · ` : ''}${errorText(error)}`;
  }
  el.liveGo.disabled = live.following;
  if (live.following) {
    setTimeout(readLive, nextWait(live));
    return;
  }
  delete el.liveGo.dataset.state;
  el.liveGo.textContent = START;
}
/** A page opened while a run is going follows it too. */
async function joinLive() {
  const run = await get('/api/live')
    .then(read.live)
    .catch(() => null); // the scoreboard already says when nothing answers
  if (run) el.strip.textContent = view.stripText(run);
  if (run?.running) follow();
}

// ---------- approvals ----------
const readingAsks = newest();
async function loadAsks() {
  const isNewest = readingAsks();
  el.openAsks.innerHTML = view.loading('Reading the open questions…');
  try {
    /** @type {any[]} */
    const asks = read.asks(await get('/api/asks')); // they live in Relate
    if (!isNewest()) return;
    el.openAsks.innerHTML =
      asks.map((ask) => cardHtml(openQuestion(ask))).join('') ||
      view.empty('Nothing waiting. Questions appear here while a run waits on a person.');
    el.openAsks.onclick = (event) => {
      const button = /** @type {HTMLElement} */ (event.target).closest('button');
      const ask = asks.find((a) => a.id === button?.closest('section')?.dataset.ask);
      if (button && ask) reply(button, ask);
    };
  } catch (error) {
    if (isNewest()) el.openAsks.innerHTML = view.failed(errorText(error));
  }
}
/** @param {HTMLButtonElement} button @param {any} ask */
async function reply(button, ask) {
  for (const other of el.openAsks.querySelectorAll('button')) other.disabled = true; // one answer at a time
  el.notice.textContent = '';
  try {
    await press(button, () =>
      post(`/api/asks/${encodeURIComponent(ask.id)}/answer`, {
        ...replyTo(button.dataset.act),
        revision: ask.revision,
      }),
    );
  } catch (error) {
    el.notice.textContent = `Not sent. ${errorText(error)}`;
  }
  loadAsks();
}

/** What each tab reads when it opens; the scoreboard itself is read by open(). */
const LOAD = {
  trace() {
    runPicker(select('#trA'), $('#trPaneA'), '/api/trace/', read.trace, view.tracePane, 'plain');
    runPicker(select('#trB'), $('#trPaneB'), '/api/trace/', read.trace, view.tracePane);
  },
  inbox() {
    loadAsks();
    runPicker(select('#inRun'), $('#askHist'), '/api/asks/history/', read.history, view.askHistory);
  },
  repairs: () => runPicker(select('#repRun'), $('#repOut'), '/api/repairs/', read.repairs, view.repairsTable),
  brief: () => runPicker(select('#brRun'), $('#brOut'), '/api/brief/', read.brief, view.briefText),
  audit: () => runPicker(select('#auRun'), $('#auOut'), '/api/audit/', read.audit, view.auditQueries),
};
open(el.tabs[0]);
joinLive();
