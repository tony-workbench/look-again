// A reporter for node's test runner: writes what each page test gave in each browser to docs/screens.md.
//   npm run report
import { readFileSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import { launch } from './browser.mjs';
import { commit, pagesHash } from './files.mjs';
import { ROOT } from './server.mjs';

const START = '<!-- npm run report writes from here -->';
const END = '<!-- the report ends here -->';
const NAMES = { chromium: 'Chromium', webkit: 'WebKit', firefox: 'Firefox' };

export default async function* report(events) {
  const waiting = {}; // file: the tests whose suite has not ended yet
  const rows = new Map(); // "page|test": {engine: result}
  let failed = 0;
  let passed = 0;
  for await (const { type, data } of events) {
    if (type !== 'test:pass' && type !== 'test:fail') continue;
    if (data.nesting === 1) {
      const result = data.skip !== undefined ? 'not run' : type === 'test:pass' ? 'pass' : 'FAIL';
      (waiting[data.file] ||= []).push({ name: data.name, result });
      if (result === 'pass') passed += 1;
      if (result === 'FAIL') yield `FAIL ${data.name}\n${data.details.error?.cause?.message || ''}\n`;
    }
    if (type === 'test:fail') failed += 1;
    if (data.nesting === 0 && waiting[data.file]) {
      const [page, engine] = data.name.split(' in ');
      for (const { name, result } of waiting[data.file]) {
        const key = `${page}|${name}`;
        rows.set(key, { ...rows.get(key), [engine]: result });
      }
      delete waiting[data.file];
    }
  }
  const engines = Object.keys(NAMES).filter((e) => [...rows.values()].some((r) => r[e]));
  const versions = [];
  for (const engine of engines) {
    const browser = await launch(engine);
    versions.push(`${NAMES[engine]} ${browser.version()}`);
    await browser.close();
  }
  const system = `${os.type()} ${os.release()} (${os.arch()}), node ${process.versions.node}`;
  const table = [
    START,
    `**${failed ? 'FAIL' : 'PASS'}**: ${passed} passed, ${failed} failed, on ${new Date().toISOString().slice(0, 10)}.`,
    `Page files \`${pagesHash()}\`, commit \`${commit()}\`, ${versions.join(', ')}, headless, ${system}.`,
    '',
    `| Page | What was tried | ${engines.map((e) => NAMES[e]).join(' | ')} |`,
    `|---|---|${engines.map(() => '---|').join('')}`,
    ...[...rows]
      .sort(([a], [b]) => (a.split('|')[0] < b.split('|')[0] ? -1 : a.split('|')[0] > b.split('|')[0] ? 1 : 0))
      .map(([key, r]) => {
        const [page, name] = key.split('|');
        return `| ${page[0].toUpperCase()}${page.slice(1)} | ${name[0].toUpperCase()}${name.slice(1)} | ${engines.map((e) => r[e] || 'not run').join(' | ')} |`;
      }),
    END,
  ].join('\n');
  const doc = `${ROOT}docs/screens.md`;
  const old = readFileSync(doc, 'utf8');
  writeFileSync(doc, old.slice(0, old.indexOf(START)) + table + old.slice(old.indexOf(END) + END.length));
  yield `${passed} passed, ${failed} failed; written to docs/screens.md\n`;
}
