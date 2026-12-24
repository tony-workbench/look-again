// The files of the web pages and one short hash over them: which version a picture or a measurement shows.
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync, readdirSync } from 'node:fs';
import { ROOT } from './server.mjs';

const inFolder = (folder) =>
  readdirSync(ROOT + folder)
    .filter((f) => /\.(html|css|js)$/.test(f))
    .map((f) => `${folder}/${f}`);
/** The public page, the console and the inbox; the recorded pages are not part of it. */
export const PAGE_FILES = [
  'demo/index.html',
  'demo/style.css',
  'demo/hero.css',
  'demo/try.css',
  'demo/try.js',
  ...inFolder('demo/shared'),
  ...inFolder('demo/try'),
  ...inFolder('web/static'),
].sort();
/** The mode every picture and film is taken in; the page tests cover reduced motion. */
export const MOTION = 'Pictures and film show normal motion, not reduced motion.';
export const sha256 = (file) =>
  createHash('sha256')
    .update(readFileSync(ROOT + file))
    .digest('hex');
export const pagesHash = () =>
  createHash('sha256')
    .update(PAGE_FILES.map((f) => `${f} ${sha256(f)}\n`).join(''))
    .digest('hex')
    .slice(0, 12);
/** The commit the files were taken on, and whether the pages had changes on top of it. */
export function commit() {
  const git = (...args) => execFileSync('git', args, { cwd: ROOT, encoding: 'utf8' }).trim();
  try {
    return `${git('rev-parse', '--short=12', 'HEAD')}${git('status', '--porcelain', '--', ...PAGE_FILES) ? ' plus changes' : ''}`;
  } catch {
    return 'no git here';
  }
}
