// Record the demo video from the real demo page: the workflow map first, the eight steps of the run,
// then the apps screen (phone, Stop, one card per app) and the replay check. One narrated line a shot.
//   npm install --no-save playwright-core
//   python scripts/voice.py                                  # the narration clips (video/voice/)
//   CHROME=/path/to/chrome node scripts/make_video.js        # writes video/look-again-demo.mp4
// Headless Chromium records one panel above the captions at 1280 x 720. Each shot lasts as
// long as its narration plus a beat. Frames come from Chrome's screencast. Needs ffmpeg.
const { chromium } = require('playwright-core');
const fs = require('fs'), path = require('path'), http = require('http'), os = require('os');
const { execFileSync } = require('child_process');

const root = path.join(__dirname, '..'), demo = path.join(root, 'demo'), out = path.join(root, 'video', 'look-again-demo.mp4');
const story = JSON.parse(fs.readFileSync(path.join(root, 'video', 'story.json'))).scenes;
const BAND = 84, W = 1280, H = 720, BEAT = 0.9, FPS = 30, ZOOM = +(process.env.ZOOM || 0.8);
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.webp': 'image/webp', '.jpg': 'image/jpeg', '.png': 'image/png', '.svg': 'image/svg+xml' };
const seconds = (f) => +execFileSync('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', f]).toString();

const server = http.createServer((q, r) => {
  const f = path.join(demo, decodeURIComponent(q.url.split('?')[0].split('#')[0]).replace(/\/$/, '/index.html'));
  if (!f.startsWith(demo) || !fs.existsSync(f)) { r.writeHead(404); return r.end(); }
  r.writeHead(200, { 'content-type': TYPES[path.extname(f)] || 'application/octet-stream' }); fs.createReadStream(f).pipe(r);
});

(async () => {
  await new Promise(ok => server.listen(0, '127.0.0.1', ok));
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'la-video-'));
  const b = await chromium.launch({ headless: true, executablePath: process.env.CHROME });
  const page = await (await b.newContext({ viewport: { width: W, height: H }, colorScheme: 'light' })).newPage();
  await page.goto(`http://127.0.0.1:${server.address().port}/live.html`);
  await page.waitForSelector('#rpDots button[data-k]');
  await page.addStyleTag({ content: `html{zoom:${ZOOM}}body{padding-bottom:${BAND / ZOOM}px}
    #v-cap{position:fixed;left:0;right:0;bottom:0;height:${BAND / ZOOM}px;display:flex;align-items:center;justify-content:center;
    padding:0 ${40 / ZOOM}px;text-align:center;background:#0b1120;color:#fff;font:600 ${25 / ZOOM}px/1.25 system-ui,sans-serif;z-index:99}
    [data-vhide]{display:none!important} body{overflow:hidden}
    #rpDots,.rpctl{display:none!important} [data-vsolo]{box-sizing:border-box}
    #story .ops{grid-template-columns:minmax(0,1.35fr) minmax(0,1fr)} #story .opsside{gap:18px;padding:28px}
    #story #rpMsg{font-size:40px;line-height:1.12} #story .rpbig{font-size:24px} #story .status{font-size:15px}
    #rpFlow .lane[data-vsolo]{display:grid;grid-template-columns:minmax(0,1fr);gap:10px}
    #rpFlow .lane[data-vsolo] .lname{padding:0;font-size:15px}
    #rpFlow .lane .n{white-space:normal;overflow:visible}
    [data-vsolo]{margin-left:auto!important;margin-right:auto!important}` });
  await page.evaluate(() => { const c = document.createElement('div'); c.id = 'v-cap'; document.body.append(c);
    // A one-pixel dot that never stops changing, so the screencast sends a frame for every change,
    // also a switch of screen that needs no scroll.
    const t = document.createElement('i'); t.id = 'v-tick'; t.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;pointer-events:none;z-index:100';
    document.body.append(t); const tick = (n) => { t.style.background = n % 2 ? 'rgba(0,0,0,.004)' : 'rgba(0,0,0,.006)'; requestAnimationFrame(() => tick(n + 1)); }; tick(0); });

  // Chrome's screencast: each frame with the time it was drawn
  const cdp = await page.context().newCDPSession(page), frames = [];
  cdp.on('Page.screencastFrame', async (f) => {
    const file = path.join(tmp, `f${String(frames.length).padStart(5, '0')}.jpg`);
    fs.writeFileSync(file, Buffer.from(f.data, 'base64')); frames.push({ file, t: f.metadata.timestamp });
    await cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
  });
  const clips = story.map((s, n) => path.join(root, 'video', 'voice', `${n + 1}.mp3`));
  clips.forEach(c => { if (!fs.existsSync(c)) throw new Error(`no clip ${c}: run python scripts/voice.py`); });
  await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 88, maxWidth: W, maxHeight: H, everyNthFrame: 1 });
  const starts = [];
  for (const [n, s] of story.entries()) {
    starts.push(Date.now() / 1000);
    await page.evaluate(async ({ k, say, focus }) => {
      if (!document.querySelector('#rpDots button.on')?.matches(`[data-k="${k}"]`)) document.querySelector(`#rpDots button[data-k="${k}"]`).click();
      await new Promise(ok => setTimeout(ok, 60));   // let the step's hash change land before picking the screen
      document.querySelectorAll('[data-vhide]').forEach(e => e.removeAttribute('data-vhide'));
      document.querySelectorAll('[data-vsolo]').forEach(e => {
        e.removeAttribute('data-vsolo');
        for (const k of ['zoom', 'marginTop', 'width', 'gridColumn', 'justifySelf']) e.style[k] = '';
      });
      const solo = document.querySelector(focus || '#story .ops');
      if (!solo || !solo.textContent.trim()) throw new Error(`Missing video panel: ${focus || '#story .ops'}`);
      window.showViewFor(solo);
      for (let e = solo; e && e !== document.body; e = e.parentElement)
        for (const sib of e.parentElement.children) if (sib !== e && !sib.matches('header,#v-cap,#v-tick,script,style')) sib.setAttribute('data-vhide', '');
      solo.setAttribute('data-vsolo', ''); scrollTo(0, 0);
      const top = document.querySelector('header').getBoundingClientRect().bottom, cap = document.getElementById('v-cap').getBoundingClientRect();
      const width = solo.getBoundingClientRect().width, maxWidth = cap.width - 48;
      Object.assign(solo.style, { gridColumn: '1 / -1', justifySelf: 'center' });
      for (let pct = 220; pct >= 60; pct -= 5) {
        const zoom = pct / 100;
        solo.style.zoom = zoom;
        solo.style.width = Math.min(width, maxWidth / zoom) + 'px';
        solo.style.marginTop = '0';
        const panel = solo.getBoundingClientRect();
        const slack = cap.top - panel.bottom - 12;
        if (slack < 0 || panel.left < 0 || panel.right > cap.right) continue;
        solo.style.marginTop = slack / (2 * zoom * Number(getComputedStyle(document.documentElement).zoom)) + 'px';
        break;
      }
      const panel = solo.getBoundingClientRect();
      if (panel.top < top || panel.bottom > cap.top || panel.left < 0 || panel.right > cap.right)
        throw new Error(`Video panel does not fit: ${focus || '#story .ops'}`);
      document.getElementById('v-cap').textContent = say; }, { k: s.step, say: s.say, focus: s.focus || null });
    await page.waitForTimeout((seconds(clips[n]) + BEAT) * 1000);
  }
  const end = Date.now() / 1000;
  await cdp.send('Page.stopScreencast'); await b.close(); server.close();

  // frames -> video, each shown until the next; the narration placed at each step's start
  const t0 = starts[0], list = [];
  // keep at most one frame per 1/FPS, so each frame's duration is the real time until the next one
  const shown = [];
  for (const f of frames) if (f.t >= t0 - 0.05 && (!shown.length || f.t - shown[shown.length - 1].t >= 1 / FPS)) shown.push(f);
  shown.forEach((f, i) => list.push(`file '${f.file}'`, `duration ${((shown[i + 1]?.t ?? end) - Math.max(f.t, t0)).toFixed(4)}`));
  list.push(`file '${shown[shown.length - 1].file}'`);
  fs.writeFileSync(path.join(tmp, 'frames.txt'), list.join('\n'));
  const delays = starts.map(s => Math.round((s - t0) * 1000));
  const mix = clips.map((_, i) => `[${i + 1}:a]adelay=${delays[i]}|${delays[i]}[a${i}]`).join(';') + ';' + clips.map((_, i) => `[a${i}]`).join('') + `amix=inputs=${clips.length}:normalize=0[a]`;
  execFileSync('ffmpeg', ['-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', path.join(tmp, 'frames.txt'), ...clips.flatMap(c => ['-i', c]),
    '-filter_complex', mix + `;[0:v]fps=${FPS},scale=${W}:${H}:force_original_aspect_ratio=decrease,pad=${W}:${H}:(ow-iw)/2:(oh-ih)/2,format=yuv420p[v]`,
    '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-crf', '22', '-preset', 'medium', '-c:a', 'aac', '-b:a', '128k', '-t', (end - t0).toFixed(2), '-movflags', '+faststart', out]);
  fs.rmSync(tmp, { recursive: true, force: true });
  fs.writeFileSync(out.replace(/\.mp4$/, '.narration.txt'), story.map((s, i) => `${(delays[i] / 1000).toFixed(1)} s  ${s.say}`).join('\n') + '\n');
  console.log('wrote', path.relative(root, out), (end - t0).toFixed(1), 's,', shown.length, 'frames');
})();
