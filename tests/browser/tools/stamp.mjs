// Writes a short hash of each file into the links of demo/index.html, so a returning visitor never gets a
// new page with an old script. GitHub Pages cannot set cache headers, so the address changes instead.
//   npm run stamp              # after a change to demo/try.js, try/, shared/, style.css or try.css
//   npm run stamp -- --check   # changes nothing; fails when a hash is old
import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const DEMO = fileURLToPath(new URL('../../../demo/', import.meta.url));
const read = (name) => readFileSync(DEMO + name, 'utf8');
const short = (text) => createHash('sha256').update(text).digest('hex').slice(0, 8);
const list = (folder, end) =>
  readdirSync(DEMO + folder)
    .filter((f) => f.endsWith(end))
    .sort()
    .map((f) => `${folder}/${f}`);

/** What index.html and style.css should say, and the version of the whole page. */
export function stamped() {
  const tokens = `shared/tokens.css?v=${short(read('shared/tokens.css'))}`;
  const style = read('style.css').replace(/@import url\("[^"]+"\)/, `@import url("${tokens}")`);
  const versions = Object.fromEntries(
    [...list('shared', '.css'), 'try.css', 'hero.css', ...list('shared', '.js'), ...list('try', '.js'), 'try.js'].map(
      (f) => [f, short(read(f))],
    ),
  );
  versions['style.css'] = short(style);
  const modules = Object.keys(versions).filter((f) => f.endsWith('.js') && f !== 'try.js' && f !== 'try/early.js');
  const map = JSON.stringify({
    imports: Object.fromEntries(modules.map((f) => [`./${f}`, `./${f}?v=${versions[f]}`])),
  });
  const mapHash = createHash('sha256').update(map).digest('base64');
  let page = read('index.html')
    .replace(/((?:href|src)=")((?:shared\/|try)?[\w-]*\.(?:css|js))(?:\?v=\w+)?"/g, (all, start, file) =>
      versions[file] ? `${start}${file}?v=${versions[file]}"` : all,
    )
    .replace(/<script type="importmap">.*?<\/script>/, `<script type="importmap">${map}</script>`)
    .replace(/script-src 'self' 'sha256-[^']*'/, `script-src 'self' 'sha256-${mapHash}'`);
  const version = short(page.replace(/(name="page-version" content=")\w*/, '$1'));
  page = page.replace(/(name="page-version" content=")\w*/, `$1${version}`);
  return { page, style, version };
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const { page, style, version } = stamped();
  const old = page !== read('index.html') || style !== read('style.css');
  if (process.argv.includes('--check')) {
    console.log(old ? 'demo/index.html has old hashes: run npm run stamp' : `page version ${version}`);
    process.exit(old ? 1 : 0);
  }
  writeFileSync(`${DEMO}index.html`, page);
  writeFileSync(`${DEMO}style.css`, style);
  console.log(`page version ${version}`);
}
