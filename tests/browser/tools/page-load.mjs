// How the two public pages load for a first visitor on a slow phone line: 4 Mbit/s, 150 ms, empty cache.
// Prints one line per page, writes every file's numbers to tests/browser/out/page-load.json and the short
// table to docs/screens.md.
//   npm run page-load                       # the files of this folder, from a local server
//   npm run page-load -- https://tony-workbench.github.io/look-again/
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { launch } from './browser.mjs';
import { commit } from './files.mjs';
import { measure } from './measure.mjs';
import { ROOT, publicSite } from './server.mjs';

const address = process.argv[2];
const site = address ? null : await publicSite();
const base = address || `${site.url}/`;
const browser = await launch('chromium');

const START = '<!-- npm run page-load writes from here -->';
const END = '<!-- up to here -->';
try {
  const pages = [];
  for (const name of ['demo/index.html', 'demo/live.html']) pages.push(await measure(browser, base, name));
  const from = address ? base : 'a local server, so without DNS, TLS or compression';
  const record = { at: new Date().toISOString(), from, line: '4 Mbit/s, 150 ms, empty cache', commit: commit(), pages };
  mkdirSync(`${ROOT}tests/browser/out`, { recursive: true });
  writeFileSync(`${ROOT}tests/browser/out/page-load.json`, JSON.stringify(record, null, 2));
  const table = [
    START,
    `Measured on ${record.at.slice(0, 10)} from ${from}: ${record.line}, commit \`${record.commit}\`.`,
    '',
    '| Page | First paint | Loaded | Requests | Sent |',
    '|---|--:|--:|--:|--:|',
    ...pages.map(
      (p) =>
        `| \`${p.page}\` | ${p.first_paint_ms} ms | ${p.load_ms} ms | ${p.requests} | ${Math.round(p.bytes / 1024)} KB |`,
    ),
    END,
  ].join('\n');
  console.log(table);
  const doc = `${ROOT}docs/screens.md`;
  const old = readFileSync(doc, 'utf8');
  if (!address) writeFileSync(doc, old.slice(0, old.indexOf(START)) + table + old.slice(old.indexOf(END) + END.length));
} finally {
  await browser.close();
  await site?.close();
}
