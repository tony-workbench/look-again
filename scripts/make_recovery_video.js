// Serve demo/ before running this script. The committed ElevenLabs clips make the render offline.
// CHROME=/path/to/chrome node scripts/make_recovery_video.js http://127.0.0.1:8000/
// Each scene plays its own motion while its narration line is heard; Chrome's screencast records it.
const { chromium } = require('playwright-core');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.join(__dirname, '..');
const demo = path.join(root, 'demo');
const video = path.join(root, 'video');
const scenes = JSON.parse(fs.readFileSync(path.join(demo, 'data', 'recovery.json')));
const W = 1280, H = 720, BAND = 84, FPS = 30;
const lead = 0.5;   // the scene starts moving a moment before its line is heard
const gap = 0.9;    // and holds its last state a moment after
const run = (cmd, args) => execFileSync(cmd, args, { encoding: 'utf8' });
// the clips say some names as they sound; the captions spell them
const caption = spoken => spoken.replaceAll('Crew A I', 'CrewAI').replaceAll('Rule gate', 'Rulegate');
const timestamp = seconds => {
  const ms = Math.round(seconds * 1000);
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(value => String(value).padStart(2, '0')).join(':') + '.' + String(ms % 1000).padStart(3, '0');
};
const seconds = clip => Number(run('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', clip]));

async function main() {
  const url = new URL(process.argv[2] || 'http://127.0.0.1:8000/');
  url.searchParams.set('capture', '');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'look-again-recovery-'));
  let browser;
  try {
    const clips = scenes.map(({ id, say }) => {
      const clip = path.join(video, 'recovery-voice', `${id}.mp3`);
      const text = fs.readFileSync(clip.replace(/\.mp3$/, '.txt'), 'utf8');
      if (caption(text) !== say) throw new Error(`Narration is out of sync for ${id}: run python scripts/voice.py`);
      const length = seconds(clip);
      if (!length) throw new Error(`No narration for ${id}`);
      return { clip, length };
    });
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME });
    const page = await browser.newPage({ viewport: { width: W, height: H } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(url.toString());
    await page.locator('#stage[data-scene]').waitFor();
    await page.evaluate(async ({ band }) => {
      await document.fonts.ready;
      await Promise.all([...document.images].map(image => image.decode().catch(() => {})));
      const style = document.createElement('style');
      style.textContent = `body.capture .stage{height:calc(100vh - ${band}px);min-height:0}
        #v-cap{position:fixed;left:0;right:0;bottom:0;height:${band}px;display:flex;align-items:center;justify-content:center;padding:0 60px;
        text-align:center;background:#05090e;color:#f4f8fc;font:600 25px/1.25 ui-sans-serif,system-ui,sans-serif;z-index:9}`;
      document.head.append(style);
      const cap = document.createElement('div'); cap.id = 'v-cap'; document.body.append(cap);
      // a pixel that always changes, so the screencast sends frames even while a scene holds still
      const t = document.createElement('i'); t.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;z-index:10';
      document.body.append(t); const tick = n => { t.style.background = n % 2 ? '#0b121b01' : '#0b121b02'; requestAnimationFrame(() => tick(n + 1)); }; tick(0);
    }, { band: BAND });

    const cdp = await page.context().newCDPSession(page), frames = [];
    cdp.on('Page.screencastFrame', async f => {
      const file = path.join(tmp, `f${String(frames.length).padStart(5, '0')}.jpg`);
      fs.writeFileSync(file, Buffer.from(f.data, 'base64')); frames.push({ file, t: f.metadata.timestamp });
      await cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
    });
    await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 90, maxWidth: W, maxHeight: H, everyNthFrame: 1 });
    const starts = [];
    for (const [n, { id, say }] of scenes.entries()) {
      starts.push(Date.now() / 1000);
      await page.evaluate(({ id, say }) => { location.hash = id; document.getElementById('v-cap').textContent = say; }, { id, say });
      await page.locator(`#stage[data-scene="${id}"]`).waitFor();
      const over = await page.evaluate(() => {
        const v = document.querySelector('.visual').getBoundingClientRect(), cap = document.getElementById('v-cap').getBoundingClientRect();
        return v.bottom > cap.top + 1 || v.right > innerWidth + 1;
      });
      if (over || errors.length) throw new Error(`Cannot capture ${id}: ${errors.join(', ') || 'scene overflows'}`);
      await page.waitForTimeout((lead + clips[n].length + gap) * 1000);
    }
    const end = Date.now() / 1000;
    await cdp.send('Page.stopScreencast');

    // frames -> video: each frame shown until the next one; each line placed at its scene's start
    const t0 = starts[0], shown = [], list = [];
    for (const f of frames) if (f.t >= t0 - 0.05 && (!shown.length || f.t - shown.at(-1).t >= 1 / FPS)) shown.push(f);
    shown.forEach((f, i) => list.push(`file '${f.file}'`, `duration ${((shown[i + 1]?.t ?? end) - Math.max(f.t, t0)).toFixed(4)}`));
    list.push(`file '${shown.at(-1).file}'`);
    fs.writeFileSync(path.join(tmp, 'frames.txt'), list.join('\n'));
    const at = starts.map(s => s - t0 + lead);
    // the gain and the limiter bring the quiet clips to about -16 LUFS, peaks under -1 dBTP
    const mix = clips.map((_, i) => `[${i + 1}:a]adelay=${Math.round(at[i] * 1000)}:all=1[a${i}]`).join(';') + ';' +
      clips.map((_, i) => `[a${i}]`).join('') + `amix=inputs=${clips.length}:normalize=0,volume=14.5dB,alimiter=limit=0.76:attack=2:release=60:level=false[a]`;
    const output = path.join(video, 'look-again-recovery.mp4');
    run('ffmpeg', ['-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', path.join(tmp, 'frames.txt'), ...clips.flatMap(c => ['-i', c.clip]),
      '-filter_complex', mix + `;[0:v]fps=${FPS},scale=${W}:${H},format=yuv420p[v]`, '-map', '[v]', '-map', '[a]',
      '-c:v', 'libx264', '-crf', '20', '-preset', 'medium', '-c:a', 'aac', '-b:a', '128k', '-t', (end - t0).toFixed(2), '-movflags', '+faststart', output]);

    const cues = [], chapters = [];
    scenes.forEach(({ title, say }, i) => {
      const sentences = say.match(/[^.!?]+[.!?]+(?:\s+|$)|[^.!?]+$/g) || [say];
      let cueStart = at[i];
      for (const sentence of sentences) {
        const cueEnd = cueStart + clips[i].length * sentence.length / say.length;
        cues.push(`${timestamp(cueStart)} --> ${timestamp(cueEnd)}\n${sentence.trim()}`);
        cueStart = cueEnd;
      }
      chapters.push(`${(starts[i] - t0).toFixed(1)} s  ${title}\n${say}`);
    });
    fs.writeFileSync(path.join(demo, 'recovery.vtt'), 'WEBVTT\n\n' + cues.join('\n\n') + '\n');
    fs.writeFileSync(path.join(video, 'look-again-recovery.narration.txt'), chapters.join('\n\n') + '\n');
    process.stdout.write(`${scenes.length} scenes, ${(end - t0).toFixed(2)} seconds, ${shown.length} frames\n`);
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
