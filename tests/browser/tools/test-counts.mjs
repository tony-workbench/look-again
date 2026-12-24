// Writes how many tests each pytest file has into the table of docs/results.md. pytest only collects them; it runs none.
//   npm run test-counts
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { ROOT } from './server.mjs';

const venv = `${ROOT}.venv/bin/python`;
const python = process.env.PYTHON || (existsSync(venv) ? venv : 'python3');
const args = ['-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider', 'tests'];
const { status, stdout, stderr } = spawnSync(python, args, { cwd: ROOT, encoding: 'utf8', maxBuffer: 1 << 26 });
if (status !== 0) throw new Error(`pytest could not collect the tests: ${(stdout + stderr).slice(-2000)}`);
/** @type {Record<string, number>} */
const count = {};
for (const [, file] of stdout.matchAll(/^tests\/(test_\w+\.py)::/gm)) count[file] = (count[file] || 0) + 1;

const doc = `${ROOT}docs/results.md`;
const START = '| Tests of |';
const text = readFileSync(doc, 'utf8');
const from = text.indexOf(START);
const to = text.indexOf('\n\n', from);
const table = text.slice(from, to);
const listed = [...table.matchAll(/`(test_\w+\.py)`/g)].map((m) => m[1]);
const missing = Object.keys(count).filter((f) => !listed.includes(f));
if (from < 0 || missing.length) throw new Error(`not in the table of docs/results.md: ${missing.join(', ')}`);
const counted = table.replace(/`(test_\w+\.py)`(?: \d+)?/g, (_, file) => `\`${file}\` ${count[file] || 0}`);
writeFileSync(doc, text.slice(0, from) + counted + text.slice(to));
console.log(`${Object.values(count).reduce((a, n) => a + n, 0)} tests in ${listed.length} files`);
