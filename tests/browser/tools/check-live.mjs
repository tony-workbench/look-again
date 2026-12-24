// Opens the published page and says whether it is the one in this folder and whether it works.
//   npm run check-live                      # the public address
//   npm run check-live -- http://localhost:8080/
import { launch, open } from './browser.mjs';
import { commit } from './files.mjs';
import { stamped } from './stamp.mjs';

const base = process.argv[2] || 'https://tony-workbench.github.io/look-again/';
const PAGES = ['demo/', 'demo/live.html', 'demo/watch.html', 'demo/walkthrough.html'];
const here = stamped().version;
const problems = [];
const browser = await launch('chromium');
try {
  const root = await open(browser);
  const first = await root.page.goto(base, { waitUntil: 'commit' });
  if (first?.status() !== 200) problems.push(`the root address: HTTP ${first?.status()}`);
  await root.page
    .waitForURL(new URL('demo/', base).href)
    .catch(() => problems.push('the root address does not lead to demo/'));
  console.log(`${first?.status()} the root address, which leads to ${root.page.url()}`);
  await root.context.close();
  for (const name of PAGES) {
    const { page, context, errors } = await open(browser);
    const answer = await page.goto(new URL(name, base).href, { waitUntil: 'load' });
    if (answer?.status() !== 200) problems.push(`${name}: HTTP ${answer?.status()}`);
    if (!(await page.title())) problems.push(`${name}: no title`);
    if (!(await page.locator('meta[name="description"]').count())) problems.push(`${name}: no description`);
    if (name === 'demo/') {
      const version = await page.evaluate(() =>
        document.querySelector('meta[name="page-version"]')?.getAttribute('content'),
      );
      if (version !== here)
        problems.push(`${name}: version ${version || 'none'} is published, ${here} is in this folder`);
      const drawn = page.getByRole('heading', { name: /The power went out/ }).waitFor();
      await drawn.catch(() => problems.push(`${name}: the first step was not drawn`));
    }
    problems.push(...errors.map((e) => `${name}: ${e}`));
    console.log(`${answer?.status()} ${name}`);
    await context.close();
  }
} finally {
  await browser.close();
}
console.log(`${new Date().toISOString()} ${base} against commit ${commit()}, page version ${here}`);
console.log(problems.length ? `FAIL\n${problems.join('\n')}` : 'PASS');
process.exit(problems.length ? 1 : 0);
