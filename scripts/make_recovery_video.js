// Records the film: one visit to the public page, from the first screen to the last delivery, in one browser tab.
//   node scripts/make_recovery_video.js --try  # only goes through the steps, quickly; writes nothing
//   node scripts/make_recovery_video.js        # as long as the film, 2.5 minutes, and again for each take that fails; needs ffmpeg
// The page is the real one, served from this folder. The script only moves the mouse and presses what a visitor
// presses. Added to the picture: a drawn mouse pointer, because a headless browser has none, and the captions in a
// band under the page. The voice clips are kept in video/recovery-voice (scripts/voice.py), so nothing is paid here.
const { execFileSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const root = path.join(__dirname, '..');
const video = path.join(root, 'video');
const VIEW = { width: 1280, height: 640 }; // drawn at 3/2, so 1920 x 960 above a band of 120
const SCALE = 3 / 2;
const [W, H, BAND] = [1920, 960, 120];
const FPS = 30;
// Chrome's pictures use the whole range of brightness; players expect the narrower range of television.
const TV = 'out_range=tv:out_color_matrix=bt709,format=yuv420p';
const COLOURS = '-color_range tv -colorspace bt709 -color_primaries bt709 -color_trc bt709'.split(' ');
const GAP = 0.45; // the pause between two lines
const MOST_SILENCE = 3;
const GLIDE_MS = 550;
const TRY = process.argv.includes('--try');
const lines = JSON.parse(fs.readFileSync(path.join(video, 'narration.json'), 'utf8'));
const run = (cmd, args) => execFileSync(cmd, args, { encoding: 'utf8', maxBuffer: 1 << 26 });
const seconds = (file) =>
  Number(run('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', file]));
const stamp = (t) => new Date(Math.round(t * 1000)).toISOString().slice(11, 23);
const sleep = (s) => new Promise((done) => setTimeout(done, Math.max(0, s * 1000)));

class BadTake extends Error {} // the cut fell on another line than in the recorded run, or the computer was too slow

function readClips() {
  return lines.map(({ id, say }) => {
    const clip = path.join(video, 'recovery-voice', `${id}.mp3`);
    if (fs.readFileSync(clip.replace(/mp3$/, 'txt'), 'utf8') !== say)
      throw new Error(`The clip of ${id} says something else: run python scripts/voice.py`);
    return { clip, length: TRY ? 2 : seconds(clip) };
  });
}
/** Runs in the page before its own scripts: a pointer that follows the real mouse events, also after a reload. */
function drawPointer() {
  addEventListener('DOMContentLoaded', () => {
    const arrow = document.createElement('div');
    arrow.id = 'film-pointer';
    arrow.setAttribute('aria-hidden', 'true');
    arrow.innerHTML =
      '<svg width="44" height="44" viewBox="0 0 24 24"><path d="M4 2v17l4.6-4.2 2.9 6.6 2.9-1.3-2.9-6.4H18z" fill="#000" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    arrow.style.cssText = 'position:fixed;left:0;top:0;z-index:99;pointer-events:none';
    const [x, y] = JSON.parse(sessionStorage.getItem('film-pointer') || '[1180,640]');
    const put = (x, y) => (arrow.style.transform = `translate(${x - 7}px,${y - 4}px)`);
    put(x, y);
    document.documentElement.append(arrow);
    addEventListener('mousemove', (e) => {
      put(e.clientX, e.clientY);
      sessionStorage.setItem('film-pointer', JSON.stringify([e.clientX, e.clientY]));
    });
    addEventListener('mousedown', (e) => {
      const ring = document.createElement('i');
      ring.style.cssText = `position:fixed;left:${e.clientX - 26}px;top:${e.clientY - 26}px;width:52px;height:52px;border:5px solid #14171a;border-radius:50%;z-index:98;pointer-events:none;box-sizing:border-box;outline:3px solid #fff`;
      document.documentElement.append(ring);
      ring.animate([{ transform: 'scale(.3)' }, { transform: 'scale(1)', opacity: 0 }], 450).onfinish = () =>
        ring.remove();
    });
  });
}

/** Runs in the page before its own scripts: notes from when to when a new page was still waiting for its pictures. */
function noteWaiting() {
  const now = () => (performance.timeOrigin + performance.now()) / 1000;
  let since = 0;
  new MutationObserver(() => {
    const waiting = document.documentElement.classList.contains('waiting');
    if (waiting && !since) since = now();
    if (waiting || !since) return;
    const all = JSON.parse(sessionStorage.getItem('film-waiting') || '[]');
    sessionStorage.setItem('film-waiting', JSON.stringify([...all, [since, now()]]));
    since = 0;
  }).observe(document, { subtree: true, attributes: true, attributeFilter: ['class'] });
}

/** What the visitor's hand can do. @param {import('playwright-core').Page} page */
function hand(page) {
  let [x, y] = [1180, 640];
  const to = async (place, dx = 0.5, dy = 0.5) => {
    const box = await place.first().boundingBox();
    if (!box) throw new Error(`nothing to point at: ${place}`);
    const [fromX, fromY] = [x, y];
    [x, y] = [box.x + box.width * dx, box.y + box.height * dy];
    const began = Date.now();
    for (let share = 0; share < 1;) {
      share = Math.min(1, (Date.now() - began) / GLIDE_MS); // by the clock, so a busy computer does not slow the hand
      const eased = 1 - (1 - share) ** 3;
      await page.mouse.move(fromX + (x - fromX) * eased, fromY + (y - fromY) * eased);
      await sleep(0.015);
    }
  };
  const press = async (place, dx, dy) => {
    await to(place, dx, dy);
    await sleep(0.15);
    await page.mouse.down();
    await sleep(0.06);
    await page.mouse.up();
  };
  return { to, press };
}
/** What happens while each line is heard. `until(share)` waits for that part of the line.
 * @param {import('playwright-core').Page} page @param {string} base */
function story(page, base) {
  const { to, press } = hand(page);
  const $ = (css) => page.locator(css);
  const button = (name) => page.getByRole('button', { name });
  const ordered = (n) =>
    page.waitForFunction((n) => document.querySelectorAll('#grid .cell.ordered').length >= n, n, { polling: 10 });
  return {
    problem: async (until) => {
      await until(0.32);
      await to($('.hero .cut'), 0.75, 0.6);
      await until(0.52);
      await to($('.hero .say').first(), 0.8, 0.6); // the order that has left
      await until(0.8);
      await to($('.who.supplier .box'), 0.7, 0.75);
      await until(0.95);
    },
    idea: async (until) => {
      await until(0.02);
      await to($('.hero .say').first(), 0.8, 0.6);
      await until(0.3);
      await to($('.ghostbox'), 0.5, 0.75);
      await until(0.66);
      await to($('.hero .say.ask'), 0.8, 0.7);
      await until(0.92);
      await to($('#sample'), 0.7, 0.6);
    },
    list: async (until) => {
      await press($('#sample'), 0.7, 0.6);
      await button('Send for signatures').waitFor();
      await until(0.45);
      await to($('#big'), 0.3, 0.3);
      await until(0.72);
      await to($('.cell[data-n="66"]'));
    },
    offer: async (until) => {
      await until(0.12);
      await press($('.cell[data-n="131"]'));
      await until(0.65);
      await to($('tr.pick').first(), 0.6, 0.6);
    },
    sign: async (until) => {
      await until(0.05);
      await press(button('Send for signatures'));
      await until(0.52);
      await press(button('Sign as purchasing manager'));
      await until(0.88);
      await press(button('Sign as operations director'));
    },
    order: async (until) => {
      await until(0.3);
      await to($('.log summary'), 0.3, 0.6); // the record it writes before each order
      await until(0.65);
      await to($('#bike'), 0.55, 0.55);
    },
    plug: async () => {
      const plug = button('Pull the plug');
      if (!(await plug.isVisible())) throw new BadTake('ordering was past the line');
      await to(plug, 0.6, 0.6);
      await ordered(121); // line 122 is on its way: a press in a moment cuts the power at line 123
      await page.mouse.down();
      await sleep(0.05);
      await page.mouse.up();
      await $('#off').waitFor({ state: 'visible' });
      await page.getByText('Back where it stopped').waitFor();
    },
    ask: async (until) => {
      await until(0.08);
      await to($('.side .cut'), 0.8, 0.6);
      await until(0.4);
      await to($('.side .say.ask'), 0.8, 0.7);
      await until(0.78);
      await to($('.side .say.yes'), 0.3, 0.7);
    },
    twice: async (until) => {
      const said = await $('#card').innerText();
      if (!/500 × Display[\s\S]*\$9,000[\s\S]*line 123 /.test(said))
        throw new BadTake(`the cut fell on ${said.match(/line \d+/)?.[0]}`);
      await until(0.12);
      await to($('.twin .ghost'), 0.5, 0.45);
      await until(0.4);
      await to($('.twin .ghost small'), 0.8, 0.7);
      await until(0.66);
      await to($('.twin .ours'), 0.5, 0.45);
      await until(0.9);
      await press(button('Go on ordering'));
    },
    battery: async (until) => {
      await page.getByText('has only 120 left').waitFor();
      await until(0.12);
      await to($('.qtitle'), 0.7, 0.6);
      await until(0.72);
      await press($('.qbtn').first(), 0.6, 0.6);
    },
    price: async (until) => {
      await page.getByText('confirmed a higher price').waitFor();
      await until(0.04);
      await to($('.qtitle').first(), 0.6, 0.7);
      await until(0.5);
      await to(page.getByText('$0.18 × 1,000'), 0.6, 0.6);
      await until(0.8);
      await press($('.qbtn').first(), 0.6, 0.6);
      await $('.letters li').first().waitFor();
    },
    clear: async (until) => {
      await until(0.05);
      await to($('.letters mark').first(), 0.7, 0.8);
      await until(0.62);
      await to($('.letters .to').nth(0), 0.8, 0.6);
    },
    unclear: async (until) => {
      await until(0.2);
      await to($('.letters mark').nth(1), 0.6, 0.8);
      await until(0.4);
      await to($('.letters mark').nth(2), 0.5, 0.8);
      await until(0.65);
      await to($('.letters .to').nth(2), 0.8, 0.6);
      await until(0.95);
      await press(button('On to the deliveries'));
    },
    late: async (until) => {
      await until(0.1);
      await to($('.qtitle'), 0.5, 0.6);
      await until(0.72);
      await press($('.qbtn').first(), 0.6, 0.6);
    },
    done: async (until) => {
      await until(0.05);
      await press(button('Start the deliveries'));
      await until(0.25);
      await press(button('Next week'));
      await until(0.42);
      await press(button('Next week'));
      await page.getByText('can be built').waitFor();
      await until(0.8);
      await to($('.facts li').first(), 0.3, 0.6);
    },
    hood: async (until) => {
      await press(page.getByRole('link', { name: 'Look under the hood' }));
      await page.waitForURL(/live\.html#workflow/);
      await page.getByText('Look up line 123').first().waitFor();
      await until(0.5);
      await to(page.getByText('Manager approves').first());
      await until(0.8);
      await to(page.getByText('Look up line 123').first());
    },
    end: async () => {
      await press(page.getByRole('link', { name: 'Try it yourself' }));
      await page.waitForURL(`${base}/demo/**`);
      await press(button('Order another list'));
      await $('#sample').waitFor(); // the first screen plays again
      await sleep(6.2);
      await to($('#sample'), 0.7, 0.6);
      await sleep(1.2);
    },
  };
}
/** The part of the page a line is about, as words, to be found again in the film's frame. */
const shownWords = (page) =>
  page.evaluate(() =>
    ['h1', '.qtitle', '.twin b', '.letters .to b', '.ghostbox b']
      .flatMap((css) => [...document.querySelectorAll(css)])
      .filter((e) => e.checkVisibility({ opacityProperty: true }))
      .map((e) => /** @type {HTMLElement} */ (e).innerText.replace(/\s+/g, ' ').trim())
      .filter(Boolean),
  );

async function record(browser, site, clips, tmp) {
  const context = await browser.newContext({ viewport: VIEW, deviceScaleFactor: SCALE, colorScheme: 'light' });
  try {
    return await oneVisit(context, site, clips, tmp);
  } finally {
    await context.close(); // also after a bad take: its pictures must not end up among those of the next one
  }
}
async function oneVisit(context, site, clips, tmp) {
  await context.addInitScript(drawPointer);
  await context.addInitScript(noteWaiting);
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const cdp = await context.newCDPSession(page);
  const frames = [];
  cdp.on('Page.screencastFrame', (f) => {
    const file = path.join(tmp, `f${String(frames.length).padStart(5, '0')}.jpg`);
    fs.writeFileSync(file, Buffer.from(f.data, 'base64'));
    frames.push({ file, t: f.metadata.timestamp });
    cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
  });
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 93, maxWidth: W, maxHeight: H });
  await page.goto(`${site.url}/demo/`);
  await page.waitForFunction(() => document.fonts.status === 'loaded');
  const start = Date.now() / 1000;
  const now = () => Date.now() / 1000 - start;
  const scenes = [];
  const steps = story(page, site.url);
  await sleep(0.4);
  for (const [i, line] of lines.entries()) {
    const at = now();
    const length = clips[i].length;
    const shown = [];
    const look = async (when) => shown.push({ at: +when.toFixed(2), words: await shownWords(page) });
    // the words on the page once in the middle of the line and once near its end, between two actions
    const until = async (share) => {
      const wait = at + share * length - now();
      if (wait > 1) {
        await sleep(wait / 2);
        await look(now());
      }
      await sleep(at + share * length - now());
    };
    await steps[line.id](until);
    await until(1);
    await sleep(GAP);
    scenes.push({ ...line, at: +at.toFixed(2), voice: +length.toFixed(2), end: +now().toFixed(2), shown });
    if (errors.length) throw new Error(`${line.id}: ${errors.join(', ')}`);
    const quiet = now() - at - length;
    if (!TRY && line !== lines.at(-1) && quiet > MOST_SILENCE)
      throw new BadTake(`${quiet.toFixed(1)} s of silence after ${line.id}`);
    process.stdout.write(
      `${line.id} ${at.toFixed(1)} to ${now().toFixed(1)} s, ${await page.locator('#grid .cell.ordered').count()} lines ordered\n`,
    );
  }
  const end = now();
  await cdp.send('Page.stopScreencast');
  const version = await page.evaluate(() =>
    document.querySelector('meta[name="page-version"]').getAttribute('content'),
  );
  // Until a new page has something to show, a browser window keeps the page before it; the screencast sends an empty one.
  const waits = await page.evaluate(() => JSON.parse(sessionStorage.getItem('film-waiting') || '[]'));
  const drawn = frames.filter((f) => !waits.some(([from, to]) => f.t >= from && f.t < to));
  const leftOut = frames.length - drawn.length;
  process.stdout.write(`${waits.length} new pages, ${leftOut} empty pictures left out\n`);
  return { frames: drawn.map((f) => ({ ...f, t: f.t - start })), scenes, end, version, leftOut };
}
/** One picture of the band for each line, and an empty one. */
async function drawCaptions(browser, site, tmp) {
  const page = await browser.newPage({ viewport: { width: W, height: BAND } });
  await page.goto(`${site.url}/LICENSE`); // any page of the site, so the font file may be read
  await page.setContent(`<style>@font-face{font-family:F;src:url(${site.url}/demo/shared/fonts/Figtree-latin.woff2);font-weight:300 900}
    body{margin:0;height:${BAND}px;display:grid;place-items:center;background:#14171a;color:#fff;font:650 38px/1.22 F;text-align:center}
    p{margin:0;max-width:1700px;text-wrap:balance}</style><p></p>`);
  const files = {};
  for (const { id, say } of [{ id: '', say: '' }, ...lines]) {
    await page.locator('p').evaluate((p, say) => (p.textContent = say), say.replaceAll('-', '\u2060-\u2060'));
    await page.evaluate(() => document.fonts.load('650 38px F'));
    if ((await page.locator('p').boundingBox()).height > BAND - 8) throw new Error(`the caption of ${id} is too long`);
    files[id] = path.join(tmp, `cap-${id || 'none'}.png`);
    await page.screenshot({ path: files[id] });
  }
  await page.close();
  return files;
}
/** A list for ffmpeg's concat: each picture for as long as it is shown. */
function pictures(file, shown, end) {
  const rows = shown.flatMap(({ file, t }, i) => [
    `file '${file}'`,
    `duration ${Math.max(0.001, (shown[i + 1]?.t ?? end) - t).toFixed(4)}`,
  ]);
  fs.writeFileSync(file, [...rows, `file '${shown.at(-1).file}'`].join('\n'));
}
function encode({ frames, scenes, end, version }, clips, captions, tmp, about) {
  const before = frames.filter((f) => f.t <= 0).at(-1);
  const kept = [{ ...(before || frames[0]), t: 0 }];
  for (const f of frames) if (f.t > 0 && f.t - kept.at(-1).t >= 1 / FPS) kept.push(f);
  pictures(path.join(tmp, 'frames.txt'), kept, end);
  const band = scenes.map((s) => ({ file: captions[s.id], t: s.at }));
  pictures(path.join(tmp, 'captions.txt'), [{ file: captions[''], t: 0 }, ...band], end);
  const chapters = [];
  for (const s of scenes) if (chapters.at(-1)?.title !== s.chapter) chapters.push({ title: s.chapter, at: s.at });
  if (chapters[0]) chapters[0].at = 0;
  const meta = [';FFMETADATA1', 'title=Look Again', `comment=${about}`];
  chapters.forEach((c, i) =>
    meta.push(
      '[CHAPTER]',
      'TIMEBASE=1/1000',
      `START=${Math.round(c.at * 1000)}`,
      `END=${Math.round((chapters[i + 1]?.at ?? end) * 1000)}`,
      `title=${c.title}`,
    ),
  );
  fs.writeFileSync(path.join(tmp, 'meta.txt'), meta.join('\n') + '\n');
  const concat = (name) => ['-f', 'concat', '-safe', '0', '-i', path.join(tmp, name)];
  const size = run('ffprobe', [
    '-v',
    'error',
    '-show_entries',
    'stream=width,height',
    '-of',
    'csv=p=0',
    kept.at(-1).file,
  ]);
  const scale = size.trim() === `${W},${H}` ? '' : `${W}:${H}:`; // only when Chrome sent another size
  const n = clips.length;
  // the gain and the limiter bring the quiet clips to about -16 LUFS, peaks under -1 dBTP
  const filter =
    `[0:v]fps=${FPS},scale=${scale}${TV}[p];[1:v]fps=${FPS},scale=${TV}[c];[p][c]vstack[v];` +
    clips.map((_, i) => `[${i + 3}:a]adelay=${Math.round(scenes[i].at * 1000)}:all=1[a${i}];`).join('') +
    clips.map((_, i) => `[a${i}]`).join('') +
    `amix=inputs=${n}:normalize=0,volume=14.5dB,alimiter=limit=0.76:attack=2:release=60:level=false[a]`;
  const output = path.join(video, 'look-again-recovery.mp4');
  const preset = process.env.PRESET || 'veryfast';
  const began = Date.now();
  run('ffmpeg', [
    ...['-y', '-v', 'error', ...concat('frames.txt'), ...concat('captions.txt'), '-i', path.join(tmp, 'meta.txt')],
    ...clips.flatMap((c) => ['-i', c.clip]),
    ...['-filter_complex', filter, '-map', '[v]', '-map', '[a]', '-map_metadata', '2', '-map_chapters', '2'],
    ...COLOURS,
    ...['-c:v', 'libx264', '-crf', '20', '-preset', preset, '-c:a', 'aac', '-b:a', '128k'],
    ...['-t', end.toFixed(2), '-movflags', '+faststart', output],
  ]);
  process.stdout.write(
    `${preset}${scale && ', scaled'}: ${((Date.now() - began) / 1000).toFixed(1)} s, ${kept.length} frames, page ${version}\n`,
  );
  return chapters;
}
/** The short silent copies: the power cut and the answer, for the film page and the README. */
function shortCopies(scenes) {
  const film = path.join(video, 'look-again-recovery.mp4');
  const from = scenes.find((s) => s.id === 'plug').at + 1.5;
  const to = scenes.find((s) => s.id === 'twice').end;
  const cut = [
    '-y',
    '-v',
    'error',
    '-ss',
    from.toFixed(2),
    '-t',
    (to - from).toFixed(2),
    '-i',
    film,
    '-map_chapters',
    '-1',
  ];
  const small = path.join(video, 'power-cut.mp4');
  run('ffmpeg', [
    ...cut,
    '-an',
    ...COLOURS,
    '-vf',
    'scale=1280:-2',
    '-c:v',
    'libx264',
    '-crf',
    '26',
    '-preset',
    'slow',
    '-movflags',
    '+faststart',
    small,
  ]);
  // the poster: the moment after the cut
  const poster = path.join(root, 'demo', 'img', 'video-poster.jpg');
  run('ffmpeg', [
    '-y',
    '-v',
    'error',
    '-ss',
    (to - 3).toFixed(2),
    '-i',
    film,
    '-frames:v',
    '1',
    '-vf',
    'scale=1280:-2',
    '-q:v',
    '4',
    poster,
  ]);
  const gif = path.join(video, 'power-cut.gif');
  const colours =
    'fps=5,scale=800:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle';
  run('ffmpeg', [...cut, '-an', '-vf', colours, gif]);
  for (const [file, most] of Object.entries({ [small]: 2e6, [gif]: 1e6 }))
    if (fs.statSync(file).size > most) throw new Error(`${path.basename(file)} is larger than ${most / 1e6} MB`);
}
/** @template T @param {() => Promise<T>} session @returns {Promise<T>} */
async function tryAgain(session, left = 5) {
  try {
    return await session();
  } catch (error) {
    if (!(error instanceof BadTake) || left < 1) throw error;
    process.stdout.write(`${error.message}; a new session\n`);
    return tryAgain(session, left - 1);
  }
}
async function main() {
  const { launch } = await import('../tests/browser/tools/browser.mjs');
  const { publicSite } = await import('../tests/browser/tools/server.mjs');
  const { commit } = await import('../tests/browser/tools/files.mjs');
  const clips = readClips();
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'look-again-film-'));
  const browser = await launch('chromium', [`--force-device-scale-factor=${SCALE}`]);
  const site = await publicSite();
  try {
    const session = await tryAgain(() => record(browser, site, clips, tmp));
    if (TRY) return;
    const { scenes, end, version, leftOut } = session;
    const data = createHash('sha256');
    for (const f of ['demo/data/board__s0-look_again.json', 'demo/data/letters.json', 'demo/data/flow.json'])
      data.update(fs.readFileSync(path.join(root, f)));
    const about = { commit: commit(), page_version: version, data_sha256: data.digest('hex') };
    const captions = await drawCaptions(browser, site, tmp);
    const said = `page version ${version}, data ${about.data_sha256.slice(0, 12)}, commit ${about.commit}`;
    const chapters = encode(session, clips, captions, tmp, said);
    shortCopies(scenes);
    const vtt = scenes.map((s) => `${stamp(s.at)} --> ${stamp(s.at + s.voice)}\n${s.say}`);
    fs.writeFileSync(path.join(root, 'demo', 'recovery.vtt'), `WEBVTT\n\n${vtt.join('\n\n')}\n`);
    const film = createHash('sha256')
      .update(fs.readFileSync(path.join(video, 'look-again-recovery.mp4')))
      .digest('hex');
    const seconds = +end.toFixed(2);
    const facts = { ...about, film_sha256: film, seconds, blank_pictures_left_out: leftOut, chapters, scenes };
    const forPage = { seconds: facts.seconds, page_version: version, chapters };
    fs.writeFileSync(path.join(root, 'demo', 'data', 'film.json'), JSON.stringify(forPage) + '\n');
    fs.writeFileSync(path.join(video, 'film.json'), JSON.stringify(facts, null, 1) + '\n');
    process.stdout.write(`${end.toFixed(1)} s\n`);
  } finally {
    await browser.close();
    await site.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
