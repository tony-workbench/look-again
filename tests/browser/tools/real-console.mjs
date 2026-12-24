// The real console (python -m lookagain.web) on a free port, with its own temporary runs folder.
import { spawn } from 'node:child_process';
import { cpSync, existsSync, mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { WAIT } from './browser.mjs';
import { ROOT } from './server.mjs';

const VENV = path.join(ROOT, '.venv/bin/python');
const PYTHON = process.env.PYTHON || (existsSync(VENV) ? VENV : 'python3');
const RECORDED = ['scoreboard.json', 's0-scratch', 's0-plain', 's0-reapprove', 's0-look_again'];

const freePort = () =>
  new Promise((done) => {
    const probe = createServer().listen(0, '127.0.0.1', () => {
      const { port } = /** @type {import('node:net').AddressInfo} */ (probe.address());
      probe.close(() => done(port));
    });
  });

/** `recorded`: with copies of the committed runs; false: with an empty runs folder.
 * No other service is reachable, so what needs Relate or the supplier shows its offline state. */
export async function realConsole({ recorded = true } = {}) {
  const runs = mkdtempSync(path.join(tmpdir(), 'look-again-pages-'));
  if (recorded)
    for (const name of RECORDED) cpSync(path.join(ROOT, 'runs', name), path.join(runs, name), { recursive: true });
  const [port, nothing] = [await freePort(), await freePort()];
  const url = `http://127.0.0.1:${port}`;
  const child = spawn(PYTHON, ['-m', 'lookagain.web'], {
    cwd: ROOT,
    env: {
      PATH: process.env.PATH,
      HOME: runs,
      LA_RUNS_DIR: runs,
      LA_SECRETS_DIR: path.join(runs, 'secrets'),
      PYTHONPATH: path.join(ROOT, 'tests', 'no_network'),
      LA_ENV_FILE: path.join(runs, 'none.env'),
      LA_WEB_PORT: String(port),
      LA_WEB_HOST: '127.0.0.1',
      LA_DISTRIBUTOR_URL: `http://127.0.0.1:${nothing}`,
      NEO4J_URI: `bolt://127.0.0.1:${nothing}`,
      NEO4J_USERNAME: 'none',
      NEO4J_PASSWORD: 'none',
    },
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let said = '';
  child.stderr.on('data', (d) => {
    said += d;
  });
  const close = async () => {
    if (child.exitCode === null) {
      const gone = new Promise((done) => child.once('exit', done));
      child.kill();
      await gone;
    }
    rmSync(runs, { recursive: true, force: true });
  };
  for (const begun = Date.now(); Date.now() - begun < WAIT;) {
    if (child.exitCode !== null) break;
    if (
      await fetch(`${url}/`).then(
        (r) => r.ok,
        () => false,
      )
    )
      return { url, runs, close };
    await new Promise((done) => setTimeout(done, 100));
  }
  await close();
  throw new Error(`the console did not start: ${said.slice(-2000)}`);
}
