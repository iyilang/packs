#!/usr/bin/env node
// Browser half of proof_docs_http.py. Uses a private headless Chrome and CDP.
import { spawn, spawnSync } from 'node:child_process';
import { access, readFile, readdir } from 'node:fs/promises';
import { constants } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

const [origin, canary, base, temp] = process.argv.slice(2);
if (!origin || !canary || !base || !temp || typeof WebSocket !== 'function') {
  throw new Error('usage: node proof_docs_browser.mjs DOCS_ORIGIN CANARY_ORIGIN PACKAGE_PATH TEMP_DIR; Node WebSocket is required');
}
const assert = (condition, message) => { if (!condition) throw new Error(message); };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function chromeExecutable() {
  if (process.env.CHROME_BIN) return process.env.CHROME_BIN;
  for (const name of ['google-chrome-stable', 'google-chrome', 'chromium', 'chromium-browser', 'chrome-headless-shell']) {
    const found = spawnSync('which', [name], { encoding: 'utf8' });
    if (found.status === 0) return found.stdout.trim();
  }
  const cache = path.join(os.homedir(), 'Library/Caches/ms-playwright');
  try {
    const dirs = (await readdir(cache)).filter(name => name.startsWith('chromium_headless_shell-')).sort().reverse();
    for (const dir of dirs) {
      const binary = path.join(cache, dir, 'chrome-headless-shell-mac-arm64', 'chrome-headless-shell');
      try { await access(binary, constants.X_OK); return binary; } catch { /* try next shell */ }
    }
  } catch { /* no Playwright cache */ }
  throw new Error('headless Chromium not found; set CHROME_BIN to its executable');
}

class CDP {
  constructor(socket) {
    this.socket = socket;
    this.next = 0;
    this.pending = new Map();
    this.listeners = new Map();
    socket.addEventListener('message', event => {
      const msg = JSON.parse(event.data);
      if (msg.id) {
        const pending = this.pending.get(msg.id);
        if (!pending) return;
        this.pending.delete(msg.id);
        if (msg.error) pending.reject(new Error(`${pending.method}: ${msg.error.message}`));
        else pending.resolve(msg.result);
      } else {
        for (const listener of this.listeners.get(msg.method) || []) listener(msg);
      }
    });
    socket.addEventListener('close', () => {
      for (const pending of this.pending.values()) pending.reject(new Error('Chrome DevTools connection closed'));
      this.pending.clear();
    });
  }
  send(method, params = {}, sessionId) {
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, method });
      this.socket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
    });
  }
  on(method, listener) {
    if (!this.listeners.has(method)) this.listeners.set(method, new Set());
    this.listeners.get(method).add(listener);
    return () => this.listeners.get(method).delete(listener);
  }
  event(method, sessionId) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { off(); reject(new Error(`timed out waiting for ${method}`)); }, 10000);
      const off = this.on(method, msg => {
        if (msg.sessionId !== sessionId) return;
        clearTimeout(timer);
        off();
        resolve(msg.params);
      });
    });
  }
}

let chrome;
let socket;
let chromeLog = '';
try {
  const executable = await chromeExecutable();
  const profile = path.join(temp, 'chrome-profile');
  const args = [
    '--headless=new', '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
    `--user-data-dir=${profile}`, '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--disable-component-update', '--disable-default-apps',
    '--disable-extensions', '--disable-sync', '--no-proxy-server',
    '--disable-features=OptimizationHints,MediaRouter,Translate,AutofillServerCommunication',
  ];
  if (process.platform === 'linux') args.push('--no-sandbox', '--disable-dev-shm-usage');
  args.push('about:blank');
  chrome = spawn(executable, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  chrome.stderr.on('data', chunk => { chromeLog = (chromeLog + chunk.toString()).slice(-8000); });
  let startupError;
  chrome.on('error', error => { startupError = error; });
  let port;
  for (let i = 0; i < 200; i++) {
    if (startupError) throw startupError;
    if (chrome.exitCode !== null) throw new Error(`headless Chrome exited ${chrome.exitCode}: ${chromeLog}`);
    try {
      port = Number((await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]);
      if (port) break;
    } catch { /* browser is starting */ }
    await sleep(50);
  }
  assert(port, `headless Chrome did not start: ${chromeLog}`);
  const versionResponse = await fetch(`http://127.0.0.1:${port}/json/version`);
  assert(versionResponse.ok, `DevTools version request failed: ${versionResponse.status}`);
  const version = await versionResponse.json();
  assert(version.Browser.startsWith('HeadlessChrome/'), `not an isolated headless browser: ${version.Browser}`);
  socket = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, { once: true });
    socket.addEventListener('error', reject, { once: true });
  });
  const cdp = new CDP(socket);
  const target = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId: target.targetId, flatten: true });
  const send = (method, params) => cdp.send(method, params, sessionId);
  const dialogs = [];
  const canaryAttempts = [];
  const unexpectedRequests = [];
  cdp.on('Page.javascriptDialogOpening', msg => {
    if (msg.sessionId !== sessionId) return;
    dialogs.push(msg.params.message);
    send('Page.handleJavaScriptDialog', { accept: false }).catch(() => {});
  });
  cdp.on('Network.requestWillBeSent', msg => {
    if (msg.sessionId === sessionId && msg.params.request.url.startsWith(`${canary}/canary`)) {
      canaryAttempts.push(msg.params.request.url);
    }
  });
  cdp.on('Fetch.requestPaused', msg => {
    if (msg.sessionId !== sessionId) return;
    const requestUrl = new URL(msg.params.request.url);
    const allowed = requestUrl.origin === origin || requestUrl.origin === canary;
    if (!allowed) unexpectedRequests.push(requestUrl.href);
    send(allowed ? 'Fetch.continueRequest' : 'Fetch.failRequest',
      allowed ? { requestId: msg.params.requestId } : { requestId: msg.params.requestId, errorReason: 'BlockedByClient' }
    ).catch(() => {});
  });
  await send('Page.enable');
  await send('Runtime.enable');
  await send('Network.enable');
  await send('Fetch.enable', { patterns: [{ urlPattern: '*' }] });

  async function evaluate(expression) {
    const result = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (result.exceptionDetails) throw new Error(`browser evaluation failed: ${result.exceptionDetails.text}`);
    return result.result.value;
  }
  async function navigate(url) {
    const loaded = cdp.event('Page.loadEventFired', sessionId);
    const result = await send('Page.navigate', { url });
    assert(!result.errorText, `navigation to ${url} failed: ${result.errorText}`);
    await loaded;
    await sleep(150);
  }
  async function noExecution(label) {
    const state = await evaluate(`({global: Object.hasOwn(window, '__docsAttack'),
      handlers: [...document.querySelectorAll('*')].flatMap(e => e.getAttributeNames().filter(n => /^on/i.test(n))),
      badLinks: [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).filter(h => /^\\s*(javascript|data|vbscript):/i.test(h))})`);
    assert(!state.global, `${label}: injected global was created`);
    assert(state.handlers.length === 0, `${label}: inline event handler was created: ${state.handlers}`);
    assert(state.badLinks.length === 0, `${label}: dangerous link was created: ${state.badLinks}`);
    assert(dialogs.length === 0, `${label}: unexpected dialog: ${dialogs}`);
    assert(canaryAttempts.length === 0, `${label}: attempted canary request: ${canaryAttempts}`);
    assert(unexpectedRequests.length === 0, `${label}: attempted external request: ${unexpectedRequests}`);
  }

  // The collector, JavaScript evaluator, global detector and dialog listener all
  // get a positive control on a separate loopback page, never on the docs page.
  await navigate(`${canary}/control`);
  assert(await evaluate('fetch("/control-script").then(r => r.ok)'), 'browser cannot reach canary control');
  assert(await evaluate('window.__docsAttack = true; Object.hasOwn(window, "__docsAttack")'), 'global detector control failed');
  await evaluate('alert("docs-proof-control"); true');
  assert(dialogs.length === 1 && dialogs[0] === 'docs-proof-control', 'dialog detector control failed');
  dialogs.length = 0;

  await navigate(`${origin}${base}`);
  await noExecution('package page');
  const readme = await evaluate(`(() => {
    const root = document.querySelector('.readme-content');
    const signature = document.querySelector('.docs-summary');
    return {heading: root?.querySelector('h2')?.textContent, strong: root?.querySelector('strong')?.textContent,
      safe: root?.querySelector('a[href="https://example.invalid/guide"]')?.textContent,
      danger: root?.querySelector('script,img,svg,[onerror],[onload]') !== null,
      escaped: signature?.textContent.includes('DESC </title><script>')};
  })()`);
  assert(readme.heading === 'Fixture Guide' && readme.strong === 'rendered bold' && readme.safe === 'safe guide',
    'ordinary README markdown did not render in the browser');
  assert(!readme.danger && readme.escaped, 'package markup became DOM instead of text');
  const toggle = await evaluate(`(() => {
    const button = document.querySelector('[data-nav-toggle]');
    if (!button) return null;
    const list = document.getElementById(button.getAttribute('aria-controls'));
    const before = [button.getAttribute('aria-expanded'), list?.hidden];
    button.click();
    const closed = [button.getAttribute('aria-expanded'), list?.hidden];
    button.click();
    return {before, closed, reopened: [button.getAttribute('aria-expanded'), list?.hidden]};
  })()`);
  assert(JSON.stringify(toggle) === JSON.stringify({before:['true',false], closed:['false',true], reopened:['true',false]}),
    `docs navigation toggle did not work: ${JSON.stringify(toggle)}`);
  await noExecution('package page after interaction');

  await navigate(`${origin}${base}/proof`);
  await noExecution('module page');
  const moduleContent = await evaluate(`({signature: [...document.querySelectorAll('.docs-member-signature')].some(e => e.textContent.includes('<svg onload=')),
    strong: [...document.querySelectorAll('.docs-member-doc strong')].some(e => e.textContent === 'symbol bold')})`);
  assert(moduleContent.signature && moduleContent.strong, 'compiler signature escaping or normal symbol markdown missing');

  await navigate(`${origin}${base}/proof/Widget`);
  await noExecution('type page');
  assert(await evaluate(`[...document.querySelectorAll('.docs-doc strong')].some(e => e.textContent === 'symbol bold')`),
    'ordinary type documentation markdown missing');

  for (const [suffix, marker] of [['/-/index.md', 'Fixture Guide'], ['/-/exports.json', 'github.com/example/proof']]) {
    await navigate(`${origin}${base}${suffix}`);
    await noExecution(suffix);
    assert(await evaluate(`document.body.textContent.includes(${JSON.stringify(marker)})`), `${suffix} did not render as text`);
  }
  console.log('docs browser proof: headless browser, collector and dialog controls, inert payloads, markdown and navigation passed');
} catch (error) {
  console.error(`docs browser proof: ${error?.stack || error}`);
  process.exitCode = 1;
} finally {
  if (socket) socket.close();
  if (chrome && chrome.exitCode === null) {
    chrome.kill('SIGTERM');
    await Promise.race([new Promise(resolve => chrome.once('exit', resolve)), sleep(3000)]);
    if (chrome.exitCode === null) chrome.kill('SIGKILL');
  }
}
