// One page on a slow phone line: 4 Mbit/s, 150 ms, empty cache.
const LINE = { offline: false, latency: 150, downloadThroughput: 4e6 / 8, uploadThroughput: 4e6 / 8 };

/** What a first visitor's browser asks for and waits for on that line, up to 1.5 seconds after the load.
 * @param {import('playwright-core').Browser} browser @param {string} base @param {string} name */
export async function measure(browser, base, name) {
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', LINE);
  const cache = {};
  page.on('response', (r) => {
    cache[r.url()] = {
      status: r.status(),
      cache: r.headers()['cache-control'] || '',
      cdn: r.headers()['x-cache'] || '',
    };
  });
  await page.goto(new URL(name, base).href, { waitUntil: 'load' });
  await page.waitForTimeout(1500); // what the page's own script asks for after load
  const files = await page.evaluate(() => {
    const round = (n) => Math.round(n);
    const entries = /** @type {PerformanceResourceTiming[]} */ ([
      ...performance.getEntriesByType('navigation'),
      ...performance.getEntriesByType('resource'),
    ]);
    return entries.map((e) => ({
      url: e.name,
      dns_ms: round(e.domainLookupEnd - e.domainLookupStart),
      tls_ms: e.secureConnectionStart ? round(e.connectEnd - e.secureConnectionStart) : 0,
      first_byte_ms: round(e.responseStart - e.requestStart),
      download_ms: round(e.responseEnd - e.responseStart),
      bytes: e.transferSize,
    }));
  });
  const { load, paint } = await page.evaluate(() => {
    const nav = /** @type {PerformanceNavigationTiming} */ (performance.getEntriesByType('navigation')[0]);
    return {
      load: Math.round(nav.loadEventEnd),
      paint: performance.getEntriesByName('first-contentful-paint')[0]?.startTime,
    };
  });
  await context.close();
  return {
    page: name,
    first_paint_ms: Math.round(paint || 0),
    load_ms: load,
    requests: files.length,
    bytes: files.reduce((a, f) => a + f.bytes, 0),
    files: files.map((f) => ({ ...f, ...cache[f.url], url: f.url.replace(base, '') })),
  };
}
