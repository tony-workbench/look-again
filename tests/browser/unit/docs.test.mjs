// The documents that list files: a new file has to be in the list, and a removed one out of it.
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { test } from 'node:test';
import { ROOT } from '../tools/server.mjs';

test('the Test report in docs/results.md names every pytest file once, and no other', () => {
  const report = readFileSync(`${ROOT}docs/results.md`, 'utf8').split('| Tests of |')[1].split('\n\n')[0];
  const files = readdirSync(`${ROOT}tests`).filter((f) => /^test_.*\.py$/.test(f));
  assert.ok(files.length);
  assert.deepEqual([...report.matchAll(/`(test_\w+\.py)`/g)].map((m) => m[1]).sort(), files.sort());
});
