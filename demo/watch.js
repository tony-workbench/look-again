// The film page. The browser's own controls would lie over the captions, so the bar is under the picture. Without
// this script the browser's controls are there.
import { $, esc } from './shared/ui.js';

const film = /** @type {HTMLVideoElement} */ ($('#film'));
const loop = /** @type {HTMLVideoElement} */ ($('#loop'));
const seek = /** @type {HTMLInputElement} */ ($('#seek'));
/** @param {number} s */
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
/** What to press on the demo page to see the same. @type {Record<string, string>} */
const YOURSELF = {
  'The problem': 'The first screen plays it',
  'The plan': 'Press “Try it: cut the power yourself”',
  'Two signatures': 'Send it, then sign twice',
  'Line by line': 'Nothing to press: watch the bike',
  'The power cut': 'Press “Pull the plug”',
  'Questions for the manager': 'Answer the card',
  'Letters from suppliers': 'Read what became of each letter',
  'The deliveries': 'Press “Next week”',
  'Under the hood': 'Press “Look under the hood”',
  'Try it': 'Press “Order another list”',
};

film.controls = false;
$('#bar').hidden = false;
$('#start').hidden = false;
const play = () => {
  loop.pause();
  loop.hidden = true;
  $('#start').hidden = true;
  film.play().catch(() => {}); // the browser says in the picture why it cannot play
};
if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
  loop.onplaying = () => (loop.hidden = !film.paused || film.currentTime > 0);
  loop.preload = 'auto';
  loop.muted = true;
  loop.hidden = false; // a hidden video does not start in every browser
  loop.style.opacity = '0';
  loop.play().then(
    () => (loop.style.opacity = '1'),
    () => (loop.hidden = true),
  );
}
$('#start').onclick = play;
$('#toggle').onclick = () => (film.paused ? play() : film.pause());
film.onclick = () => (film.paused ? play() : film.pause());
film.onplay = film.onpause = () => ($('#toggle').textContent = film.paused ? 'Play' : 'Pause');
film.ontimeupdate = () => {
  seek.value = String(film.currentTime);
  seek.setAttribute('aria-valuetext', clock(film.currentTime));
  $('#time').textContent = clock(film.currentTime);
  for (const li of $('#chapters').children) {
    const { from, to } = /** @type {HTMLElement} */ (li).dataset;
    li.classList.toggle('now', film.currentTime > 0 && film.currentTime >= Number(from) && film.currentTime < Number(to));
  }
};
/** @param {number} t */
const goTo = (t) => {
  film.currentTime = t;
  play();
};
seek.oninput = () => (film.currentTime = Number(seek.value));
$('#sound').onclick = () => {
  film.muted = !film.muted;
  $('#sound').setAttribute('aria-pressed', String(film.muted));
};
$('#full').onclick = () => {
  const phone = /** @type {any} */ (film);
  if ($('#player').requestFullscreen) $('#player').requestFullscreen();
  else phone.webkitEnterFullscreen?.(); // an iPhone only opens the video itself
};

// on a phone the captions in the picture are too small to read, so the line is also below it
const track = film.textTracks[0];
track.mode = 'hidden';
track.oncuechange = () => ($('#line').textContent = /** @type {VTTCue} */ (track.activeCues[0])?.text || '');

/** @type {{ seconds: number, page_version: string, chapters: { title: string, at: number }[] }} */
const facts = await fetch('data/film.json').then((r) => r.json());
seek.max = String(facts.seconds);
const { chapters } = facts;
$('#chapters').innerHTML = chapters
  .map(
    ({ title, at }, i) =>
      `<li data-from="${at}" data-to="${chapters[i + 1]?.at ?? facts.seconds}"><button data-at="${at}"><time>${clock(at)}</time><b>${esc(title)}</b></button><span>${YOURSELF[title] || ''}</span></li>`,
  )
  .join('');
$('#chapters').onclick = (event) => {
  const at = /** @type {HTMLElement} */ (event.target).closest('button')?.dataset.at;
  if (at) goTo(Number(at));
};
$('#made').append(` Demo version ${facts.page_version}.`);
