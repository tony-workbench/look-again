// Serve demo/ before running this script. The committed ElevenLabs clips make the render offline.
// CHROME=/path/to/chrome node scripts/make_recovery_video.js http://127.0.0.1:8000/
const { chromium } = require('playwright-core');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const root = path.join(__dirname, '..');
const demo = path.join(root, 'demo');
const video = path.join(root, 'video');
const scenes = JSON.parse(fs.readFileSync(path.join(demo, 'data', 'recovery.json')));
const fps = 25;
const lead = 0.24;
const gap = 0.64;
const run = (cmd, args) => execFileSync(cmd, args, { encoding: 'utf8' });
const caption = spoken => spoken.replaceAll('Crew A I', 'CrewAI').replaceAll('Neo four J', 'Neo4j')
  .replaceAll('Rule gate', 'Rulegate');
const timestamp = seconds => {
  const ms = Math.round(seconds * 1000);
  return [Math.floor(ms / 3600000), Math.floor(ms / 60000) % 60, Math.floor(ms / 1000) % 60]
    .map(value => String(value).padStart(2, '0')).join(':') + '.' + String(ms % 1000).padStart(3, '0');
};

async function main() {
  const url = new URL(process.argv[2] || 'http://127.0.0.1:8000/');
  url.searchParams.set('capture', '');
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'look-again-recovery-'));
  let browser;
  try {
    browser = await chromium.launch({ executablePath: process.env.CHROME });
    const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, reducedMotion: 'reduce' });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const frames = [], audio = [], cues = [], chapterLines = [], delays = [];
    let clock = 0;
    await page.goto(url.toString());
    for (const { id, title, say } of scenes) {
      const img = path.join(tmp, `${id}.png`);
      const clip = path.join(video, 'recovery-voice', `${id}.mp3`);
      const text = fs.readFileSync(clip.replace(/\.mp3$/, '.txt'), 'utf8');
      if (text !== say) throw new Error(`Narration is out of sync for ${id}`);
      const length = Number(run('ffprobe', ['-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', clip]));
      if (!length) throw new Error(`No narration for ${id}`);
      await page.evaluate(scene => { location.hash = scene; }, id);
      await page.locator(`#stage[data-scene="${id}"]`).waitFor();
      await page.evaluate(async () => {
        await document.fonts.ready;
        await Promise.all([...document.images].map(image => image.decode()));
      });
      const box = await page.locator('#scene').boundingBox();
      if (box.y + box.height > 720 || errors.length) throw new Error(`Cannot capture ${id}: ${errors.join(', ') || 'scene overflows'}`);
      await page.screenshot({ path: img });
      const duration = Math.ceil((length + lead + gap) * fps) / fps;
      frames.push(`file '${img}'`, `duration ${duration}`);
      audio.push('-i', clip);
      delays.push(`[${delays.length + 1}:a]adelay=${Math.round((clock + lead) * 1000)}:all=1[a${delays.length}]`);
      // Captions stay optional in the player, so they never obscure the evidence.
      const sentences = say.match(/[^.!?]+[.!?]+(?:\s+|$)|[^.!?]+$/g) || [say];
      let cueStart = clock + lead;
      for (const sentence of sentences) {
        const cueEnd = cueStart + length * sentence.length / say.length;
        cues.push(`${timestamp(cueStart)} --> ${timestamp(cueEnd)}\n${caption(sentence.trim())}`);
        cueStart = cueEnd;
      }
      chapterLines.push(`${timestamp(clock)}  ${title}\n${caption(say)}`);
      clock += duration;
    }
    if (clock < 180 || clock > 300) throw new Error(`Video is ${clock}s. Expected 180–300s.`);
    frames.push(frames.at(-2));
    const list = path.join(tmp, 'frames.txt');
    fs.writeFileSync(list, frames.join('\n') + '\n');
    const output = path.join(video, 'look-again-recovery.mp4');
    const mix = delays.join(';') + ';' + delays.map((_, i) => `[a${i}]`).join('') +
      `amix=inputs=${delays.length}:normalize=0,apad[narration]`;
    run('ffmpeg', ['-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', list, ...audio,
      '-filter_complex', mix, '-map', '0:v', '-map', '[narration]', '-vf', `fps=${fps},format=yuv420p`,
      '-c:v', 'libx264', '-crf', '20', '-preset', 'fast', '-c:a', 'aac', '-b:a', '128k',
      '-t', clock.toFixed(2), '-movflags', '+faststart', output]);
    fs.writeFileSync(path.join(demo, 'recovery.vtt'), 'WEBVTT\n\n' + cues.join('\n\n') + '\n');
    fs.writeFileSync(path.join(video, 'look-again-recovery.narration.txt'), chapterLines.join('\n\n') + '\n');
    process.stdout.write(`${scenes.length} scenes, ${clock.toFixed(2)} seconds\n`);
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
