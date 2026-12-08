// Runs layout-check.js over mockup.html in headless Chromium and WebKit.
//
//   node layout-run.mjs [--engines chromium,webkit] [--widths 1440,390]
//                       [--themes dark,light] [--routes N] [--out results.json]
//                       [--html other-build.html]
//
// Needs Playwright (PLAYWRIGHT=/path/to/playwright, or a global install) and
// its browsers. WEBKIT_PATH or CHROMIUM_PATH point it at a browser binary
// when the installed revision is not the one Playwright expects. Each engine
// runs in its own throwaway context; nothing touches another browser.
import { createServer } from 'node:http';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = dirname(fileURLToPath(import.meta.url));
const arg = (name, dflt) => { const i = process.argv.indexOf('--' + name); return i > 0 ? process.argv[i + 1] : dflt; };
const engines = arg('engines', 'chromium,webkit').split(',');
const widths = arg('widths', '1920,1440,1280,1152,1024,960,768,390,361,320').split(',').map(Number);
const themes = arg('themes', 'dark,light').split(',');
const out = arg('out', null);
const limit = Number(arg('routes', 0)) || Infinity;

const require = createRequire(import.meta.url);
const pw = require(process.env.PLAYWRIGHT || '/opt/homebrew/lib/node_modules/playwright');
const html = readFileSync(arg('html', join(here, 'mockup.html')));
const check = readFileSync(join(here, 'layout-check.js'), 'utf8').replace(/^[\s\S]*?\n(async \(opts)/, '$1');
const server = createServer((_, res) => { res.writeHead(200, { 'content-type': 'text/html' }); res.end(html); });
await new Promise(r => server.listen(0, '127.0.0.1', r));
const url = `http://127.0.0.1:${server.address().port}/#/docs`;

const results = [];
for (const engine of engines) {
  const executablePath = process.env[engine.toUpperCase() + '_PATH'];
  const browser = await pw[engine].launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
  const page = await browser.newPage({ viewport: { width: widths[0], height: 900 } });
  page.on('pageerror', e => results.push({ engine, kind: 'pageerror', detail: String(e) }));
  await page.goto(url);
  await page.waitForFunction(() => window.DATA && document.querySelector('.site-header'));
  const routes = (await page.evaluate(`(${check})({ list: true })`)).slice(0, limit);
  const version = browser.version();
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 });
    for (const theme of themes) {
      let failures = [], checked = 0;
      for (let from = 0; from < routes.length; from += 300) {
        const r = await page.evaluate(`(${check})(${JSON.stringify({ themes: [theme], routes: routes.slice(from, from + 300) })})`);
        failures = failures.concat(from ? r.failures.filter(f => f.kind !== 'vw') : r.failures);
        checked += r.checked;
      }
      results.push({ engine, version, width, theme, checked, failures });
      console.log(`${engine} ${version} ${width} ${theme}: ${checked} routes, ${failures.length} failures${failures.length ? ' | ' + failures.slice(0, 3).map(f => `${f.route} ${f.kind}: ${f.detail}`).join(' | ') : ''}`);
    }
  }
  await browser.close();
}
server.close();
if (out) writeFileSync(out, JSON.stringify(results, null, 1));
process.exit(results.some(r => r.kind === 'pageerror' || (r.failures && r.failures.length)) ? 1 : 0);
