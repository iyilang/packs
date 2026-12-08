// packs.iyi.dev and docs.iyi.dev, one hash-routed mock.
// Every number, name, date, signature and build reason comes from DATA
// (data/catalog.json and data/exports/*.json, built by build.py). Nothing
// here invents content; where the data has no answer the page says so.
'use strict';

const D = window.DATA;
const MODS = D.catalog.modules;
const EXPORTS = D.exports;
const STD = D.catalog.std;
const SNAPSHOT = D.catalog.snapshot;
const PER_PAGE = 10;

// ---------------------------------------------------------------- helpers
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtDate = iso => { if (!iso) return ''; const d = new Date(iso); return d.toLocaleDateString('en-US', {month:'short', day:'numeric', year:'numeric', timeZone:'UTC'}); };
const daysSince = iso => Math.floor((Date.parse(SNAPSHOT + 'T00:00:00Z') - Date.parse(iso)) / 86400000);
const plural = (n, w) => n === 1 ? `1 ${w}` : `${n} ${w}s`;
// packs' own `ago` (src/modules.iyi), measured from the catalog snapshot date.
const ago = iso => { if (!iso) return ''; const d = daysSince(iso); if (d < 1) return 'today'; if (d < 60) return plural(d, 'day') + ' ago'; if (d < 730) return plural(Math.floor(d / 30), 'month') + ' ago'; return plural(Math.floor(d / 365), 'year') + ' ago'; };
const num = n => Number(n || 0).toLocaleString('en-US');
const ICON = {
  star: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.2l2.1 4.3 4.7.7-3.4 3.3.8 4.7L8 12l-4.2 2.2.8-4.7L1.2 6.2l4.7-.7z"/></svg>',
  graph: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 2a2 2 0 110 4 2 2 0 010-4zm10 0a2 2 0 110 4 2 2 0 010-4zM8 10a2 2 0 110 4 2 2 0 010-4zM4 5.6l3.4 4.6-.8.6L3.2 6.2zm8 0l.8.6-3.4 4.6-.8-.6z"/></svg>',
  scale: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M7.3 1h1.4v2.1l4.6 1 .4 1.4-1.9 4.6h.1a2.2 2.2 0 01-4.3 0L9.5 5.4 8.7 5.2V13h3v1.5H4.3V13h3V5.2l-.8.2 1.9 4.7a2.2 2.2 0 01-4.3 0L2.2 5.5l.4-1.4 4.7-1zM4 6.6l-1.3 3.2h2.6zm8 0l-1.3 3.2h2.6z"/></svg>',
  file: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 1h6.5L13 4.5V15H3zm1.5 1.5v11h7V5.3H8.8V2.5zM6 8h4v1.3H6zm0 2.6h4v1.3H6z"/></svg>',
  tag: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M1 1h6.4L15 8.6 8.6 15 1 7.4zm3.2 2a1.2 1.2 0 100 2.4 1.2 1.2 0 000-2.4z"/></svg>',
  warn: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1l7 13H1zm-.7 4.5v4.2h1.4V5.5zm0 5.5v1.4h1.4V11z"/></svg>',
  search: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M6.8 1.5a5.3 5.3 0 014.2 8.5l3.7 3.7-1 1-3.7-3.7A5.3 5.3 0 116.8 1.5zm0 1.4a3.9 3.9 0 100 7.8 3.9 3.9 0 000-7.8z"/></svg>',
  caret: '<svg class="icon version-picker-caret" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 6l4.5 4.5L12.5 6z"/></svg>',
  clock: '<svg class="icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1a7 7 0 110 14A7 7 0 018 1zm0 1.4a5.6 5.6 0 100 11.2A5.6 5.6 0 008 2.4zM7.3 4h1.4v3.7l2.6 1.6-.7 1.2-3.3-2z"/></svg>',
};

// Code blocks: comments, the leading command word and strings, nothing more.
function highlight(src, lang) {
  return src.split('\n').map(line => {
    if (/^\s*#/.test(line)) return `<span class="c">${esc(line)}</span>`;
    const m = lang === 'shell' ? line.match(/^(\s*)(\S+)(.*)$/) : line.match(/^(\s*)(require|module|replace|import)(\b.*)$/);
    return m ? `${esc(m[1])}<span class="k">${esc(m[2])}</span>${esc(m[3])}` : esc(line);
  }).join('\n');
}
const codeBlock = (src, lang) => `<div class="code-block"><pre><code class="language-${lang}">${highlight(src, lang)}</code></pre></div>`;

// A small Markdown renderer for doc comments: fences, indented code, lists,
// paragraphs, `code`, *emphasis*, **strong**, [links](url). Escapes first.
function inlineMd(s) {
  const codes = [];
  s = s.replace(/`([^`]+)`/g, (_, c) => { codes.push(`<code>${esc(c)}</code>`); return `\u0000${codes.length - 1}\u0000`; });
  s = esc(s)
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" rel="nofollow ugc noopener" target="_blank">$1</a>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[\s(])\*([^*\s][^*]*?)\*(?=[\s).,;:]|$)/g, '$1<em>$2</em>');
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => codes[+i]);
}
function md(text, level = 3) {
  if (!text) return '';
  const lines = text.split('\n'); const out = []; let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) { const buf = []; i++; while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]); i++; out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`); continue; }
    if (/^( {4}|\t)/.test(l)) { const buf = []; while (i < lines.length && (/^( {4}|\t)/.test(lines[i]) || (lines[i].trim() === '' && /^( {4}|\t)/.test(lines[i + 1] || '')))) buf.push(lines[i++].replace(/^( {4}|\t)/, '')); out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`); continue; }
    if (/^\s*([*-]|\d+\.)\s+/.test(l)) { const ordered = /^\s*\d+\./.test(l); const items = []; while (i < lines.length && /^\s*([*-]|\d+\.)\s+/.test(lines[i])) { let item = lines[i++].replace(/^\s*([*-]|\d+\.)\s+/, ''); while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !/^\s*([*-]|\d+\.)\s+/.test(lines[i])) item += ' ' + lines[i++].trim(); items.push(`<li>${inlineMd(item)}</li>`); } out.push(ordered ? `<ol>${items.join('')}</ol>` : `<ul>${items.join('')}</ul>`); continue; }
    const hm = l.match(/^(#{1,6})\s+(.*)$/);
    if (hm) { out.push(`<h${level} class="doc-heading">${inlineMd(hm[2])}</h${level}>`); i++; continue; }
    if (l.trim() === '') { i++; continue; }
    const buf = []; while (i < lines.length && lines[i].trim() !== '' && !/^```/.test(lines[i]) && !/^( {4}|\t)/.test(lines[i]) && !/^\s*([*-]|\d+\.)\s+/.test(lines[i])) buf.push(lines[i++]);
    out.push(`<p>${inlineMd(buf.join(' '))}</p>`);
  }
  return out.join('');
}
const firstSentence = text => { if (!text) return ''; const p = text.split(/\n\s*\n/)[0].replace(/\s+/g, ' '); const m = p.match(/^(.+?[.!?])(\s|$)/); return m ? m[1] : p; };

// ------------------------------------------------------------- data access
const bySlug = Object.fromEntries(MODS.map(m => [m.slug, m]));
const byPath = Object.fromEntries(MODS.map(m => [m.module.toLowerCase(), m]));
const latest = m => m.versions[0] || null; // newest first, as build.py sorts
const findVersion = (m, tag) => m.versions.find(v => v.tag === tag) || null;
const docsOf = v => v && v.docs && v.docs.status === 'built' ? EXPORTS[v.docs.exports] : null;
const builtVersions = m => m.versions.filter(v => v.docs.status === 'built');
const licenseOf = m => m.license || '';
const mainBuilt = m => { const v = latest(m); return !!(v && v.docs.status === 'built'); };
const topicCounts = () => { const c = {}; for (const m of MODS) for (const t of m.topics) c[t] = (c[t] || 0) + 1; return Object.entries(c).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])); };
const uncategorized = () => MODS.filter(m => !m.topics.length);
const totalVersions = () => MODS.reduce((n, m) => n + m.versions.length, 0);
const totalBuilt = () => MODS.reduce((n, m) => n + builtVersions(m).length, 0);

// ---------------------------------------------------------------- routing
const route = { site: 'packs', path: '/', query: new URLSearchParams() };
function parseHash() {
  const raw = decodeURIComponent(location.hash.slice(1) || '/');
  const [path, q = ''] = raw.split('?');
  route.path = path || '/';
  route.query = new URLSearchParams(q);
  route.site = route.path === '/docs' || route.path.startsWith('/docs/') ? 'docs' : 'packs';
}
const href = (path, params) => { const q = params ? new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null && v !== false)).toString() : ''; return '#' + path + (q ? '?' + q : ''); };
const modHref = (m, tag) => href('/' + m.module + (tag && latest(m) && tag !== latest(m).tag ? '@' + tag : ''));
const docsHref = (m, tag) => href('/docs/' + m.module + (tag ? '@' + tag : ''));
const realUrl = () => route.site === 'docs' ? 'https://docs.iyi.dev' + (route.path.slice(5) || '/') : 'https://packs.iyi.dev' + route.path;

let page = { title: '', twins: null, md: null, json: null };

function render() {
  parseHash();
  page = { title: '', md: null, json: null };
  let html;
  try { html = route.site === 'docs' ? renderDocs() : renderPacks(); }
  catch (e) { console.error(e); html = notFound(String(e.message || e)); }
  if (html === null) return; // redirected
  // Each site is drawn with its own chrome and its own stylesheet, the live
  // one: packs' public/style.css, or iyi.dev's Page.css. Only the active
  // site's sheet applies, so neither borrows the other's rules.
  document.getElementById('css-packs').media = route.site === 'packs' ? 'all' : 'not all';
  document.getElementById('css-docs').media = route.site === 'docs' ? 'all' : 'not all';
  document.documentElement.dataset.site = route.site;
  const site = document.getElementById('site');
  // crystaldocs MainLayout: header, then main.container. Every page is clamped
  // to the reading width except a docs shell, which runs edge to edge with its
  // rail at the viewport's left (crystaldocs main.container:has(.docs-shell)).
  const shell = route.site === 'docs' && html.startsWith('<div class="docs-shell"');
  site.innerHTML = route.site === 'docs'
    ? `<a class="skip" href="#main" data-astro-cid-ybatimd6 data-skip>Skip to content</a>${docsHeader(shell)}<main id="main" tabindex="-1" class="docs-container${shell ? ' has-shell' : ''}" data-astro-cid-ybatimd6>${shell ? html : `<div class="wrap">${html}</div>`}</main>${docsFooter()}`
    : `<a class="skip-link" href="#main" data-skip>Skip to content</a><div class="shell"><header>${packsHeader()}</header><main id="main" tabindex="-1">${html}</main>${packsFooter()}</div>`;
  document.title = (page.title ? page.title + ' · ' : '') + (route.site === 'docs' ? 'iyi docs' : 'iyipacks');
  mockbar();
  wire();
  markScrollables();
  const anchor = route.query.get('anchor');
  // Both sites set scroll-behavior:smooth on html; a new page starts at its
  // top at once, not after an animation from wherever the last one was.
  if (anchor) { const el = document.getElementById(anchor); if (el) { el.scrollIntoView({behavior: 'instant'}); el.setAttribute('tabindex', '-1'); el.focus({preventScroll: true}); } }
  else window.scrollTo({top: 0, left: 0, behavior: 'instant'});
}

function mockbar() {
  const bar = document.getElementById('mockbar');
  const theme = document.documentElement.dataset.theme || 'auto';
  const twins = [];
  if (page.md) twins.push(`<a href="${page.md}">Markdown twin</a>`);
  if (page.json) twins.push(`<a href="${page.json}">JSON</a>`);
  bar.innerHTML = `<b>MOCK</b>
    <span class="seg" role="group" aria-label="Site (mock only)"><a href="#/" aria-current="${route.site === 'packs'}">packs.iyi.dev</a><a href="#/docs" aria-current="${route.site === 'docs'}">docs.iyi.dev</a></span>
    <span class="url">would be <span>${esc(realUrl())}</span></span>
    ${twins.length ? `<span class="twins">${twins.join(' · ')}</span>` : ''}
    <span class="seg" role="group" aria-label="Theme (mock only)">${['auto', 'light', 'dark'].map(t => `<button type="button" data-theme-set="${t}" aria-pressed="${theme === t}">${t}</button>`).join('')}</span>`;
}

// ------------------------------------------------------------- packs chrome
const LOGO = window.LOGO_SVG;
function searchForm({ id, action, placeholder, noun, value = '' }) {
  return `<form class="search-form" role="search" data-action="${action}" data-suggest="${noun}">
    <label class="visually-hidden" for="${id}">${noun === 'docs' ? 'Search documentation' : 'Search modules'}</label>
    <input class="search-input" type="search" id="${id}" name="q" value="${esc(value)}" placeholder="${esc(placeholder)}" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${id}-suggestions">
    <button class="search-button" type="submit">${ICON.search}<span class="visually-hidden">Search</span></button>
    <ul class="search-suggestions" id="${id}-suggestions" role="listbox" aria-label="Suggestions" hidden></ul>
    <p class="visually-hidden" role="status" data-suggest-status></p>
  </form>`;
}
// packs src/views/layout.eiy at f4ebe39, as served by packs.iyi.dev.
function packsHeader() {
  return `<a class="logo" href="#/" aria-label="iyipacks home"><span class="logo-mark">${LOGO}</span><span class="logo-name"><b>iyi</b>packs<span class="accent">.</span></span></a>
<nav aria-label="Main navigation">
<a href="#/?anchor=catalog" data-jump="catalog">Packages</a>
<a href="#/?anchor=categories" data-jump="categories">Categories</a>
<a href="#/about">About</a>
</nav>
<a class="header-link" href="https://iyi.dev/" target="_blank" rel="noopener noreferrer">iyi language ↗</a>`;
}
function packsFooter() {
  return `<section class="closing" aria-label="Build something iyi">
<div class="eyebrow">THE FIRST PACKAGES. YOURS COULD BE NEXT.</div>
<h2>Build something <em>iyi.</em></h2>
<a class="text-link" href="https://github.com/iyilang/iyi" target="_blank" rel="noopener noreferrer">Meet the language ↗</a>
</section>
<footer>
<a class="footer-logo" href="#/">iyi<span class="accent">packs.</span></a>
<span>A community-minded directory. Built with iyi.</span>
<a href="#/docs/std">Standard library reference ↗</a>
<a href="https://github.com/iyilang/packs" target="_blank" rel="noopener noreferrer">About the catalog ↗</a>
</footer>`;
}

// --------------------------------------------------------------- packs routes
function renderPacks() {
  const p = route.path;
  if (p === '/' || p === '') return packsHome();
  if (p === '/search') return searchPage();
  if (p === '/about') { page.title = 'About'; return `<section class="detail"><h1>About</h1><p class="lead">The about page is unchanged from packs today and is not part of this mock.</p></section>`; }
  const old = p.match(/^\/packages\/([^/]+)$/);
  if (old) { const m = bySlug[old[1]]; if (m) { location.replace(href('/' + m.module)); return null; } }
  return modulePage(p.slice(1));
}

// The current packs home (src/views/listing.eiy at f4ebe39), with the
// standard library taken out and categories replaced by GitHub topics.
function packsHome() {
  page.title = 'The iyi package directory';
  const q = (route.query.get('q') || '').trim().toLowerCase();
  const topic = route.query.get('topic') || '';
  const sort = route.query.get('sort') || 'updated';
  let list = MODS.filter(m => !q || [m.name, m.module, m.description, m.topics.join(' ')].join(' ').toLowerCase().includes(q));
  if (topic === '_none') list = list.filter(m => !m.topics.length); else if (topic) list = list.filter(m => m.topics.includes(topic));
  const sorts = { updated: (a, b) => (b.pushed || '').localeCompare(a.pushed || ''), name: (a, b) => a.name.localeCompare(b.name), reverse: (a, b) => b.name.localeCompare(a.name), stars: (a, b) => b.stars - a.stars || a.name.localeCompare(b.name), used: (a, b) => b.dependents - a.dependents || a.name.localeCompare(b.name) };
  list.sort(sorts[sort] || sorts.updated);
  const topics = topicCounts();
  const label = topic === '_none' ? 'Uncategorized' : topic || 'Discover packages';
  const card = m => packCard(m, 3);
  return `<section class="hero"><div><div class="eyebrow"><span class="dot"></span>THE IYI PACKAGE DIRECTORY</div>
    <h1>Find an iyi package.<br>Or write <em>the next one.</em></h1>
    <p>Every iyi module on GitHub, in one place.<br class="desktop">Crystal shards are supported too, with iyi build --crystal.</p>
    <div class="hero-links"><a class="text-link" href="#/?anchor=catalog" data-jump="catalog">Explore the collection<span>↓</span></a></div></div>
    <div class="hero-art"><div class="art-label">EXAMPLE: HOW TO START USING A PACKAGE.</div>
    <div class="art-term"><div class="art-line"><span class="art-prompt">&gt;</span> iyi get github.com/sdogruyol/iyi-web --as web</div><div class="art-line art-out"><span class="art-ok">added</span> github.com/sdogruyol/iyi-web v0.6.0</div></div>
    <div class="art-file"><div class="art-name">your_app.iyi</div><div class="art-line art-add">import web/iyi_web/dsl::*</div><div class="art-line art-add">get "/" do |env|</div><div class="art-line art-add">&nbsp;&nbsp;"It works!"</div><div class="art-line art-add">end</div><div class="art-line art-add">run</div></div>
    <div class="art-term"><div class="art-line"><span class="art-prompt">&gt;</span> iyi run your_app.iyi</div><div class="art-line art-out">iyi-web is ready to lead at http://localhost:3000</div><div class="art-line"><span class="art-prompt">&gt;</span> curl localhost:3000</div><div class="art-line art-out">It works!</div></div></div></section>
  <div class="stats"><span><b>${MODS.length}</b> packages</span><span><b>${topics.length}</b> categories</span><span><span class="dot"></span> Served by iyi</span><span class="stats-note">A small ecosystem. A good beginning.</span></div>
  <section id="catalog" class="catalog"><aside id="categories"><div class="eyebrow">BROWSE BY CATEGORY</div>
    <a class="category-link${!topic ? ' active' : ''}" href="${href('/', { q: route.query.get('q'), sort: route.query.get('sort') })}"><span>⊞ &nbsp; All packages</span><span>${MODS.length}</span></a>
    ${topics.map(([t, n]) => `<a class="category-link${topic === t ? ' active' : ''}" href="${href('/', { topic: t, q: route.query.get('q'), sort: route.query.get('sort') })}"><span>${esc(t)}</span><span>${n}</span></a>`).join('')}
    <a class="category-link${topic === '_none' ? ' active' : ''}" href="${href('/', { topic: '_none', q: route.query.get('q'), sort: route.query.get('sort') })}"><span>Uncategorized</span><span>${uncategorized().length}</span></a>
    <div class="aside-note"><span aria-hidden="true">↗</span><h3>Made for builders.</h3><p>The iyi modules on GitHub, with their numbers.</p><a href="#/about">About this directory →</a></div></aside>
  <div class="results"><div class="section-title"><h2 id="results-title">${esc(label)}</h2><span id="results-count">${list.length} packages</span></div>
    <form class="filters" id="filters" data-action="/" data-search-action="/search">
      <label class="search"><span aria-hidden="true">⌕</span><input id="search" name="q" value="${esc(route.query.get('q') || '')}" placeholder="Search packages…" aria-label="Search packages"><kbd>/</kbd></label>
      <select name="topic" aria-label="Category"><option value="">All categories</option>${topics.map(([t]) => `<option value="${esc(t)}"${topic === t ? ' selected' : ''}>${esc(t)}</option>`).join('')}<option value="_none"${topic === '_none' ? ' selected' : ''}>Uncategorized</option></select>
      <select name="sort" aria-label="Sort order">${[['updated', 'Recently updated'], ['name', 'Name A–Z'], ['reverse', 'Name Z–A'], ['stars', 'Most stars'], ['used', 'Most used']].map(([v, l]) => `<option value="${v}"${sort === v ? ' selected' : ''}>${l}</option>`).join('')}</select>
      <button type="submit">Search →</button></form>
    <div class="catalog-note"><span class="dot"></span>Numbers from GitHub, as imported. No invented popularity scores.</div>
    <div class="package-grid" id="package-grid">${list.map(card).join('')}</div>
    ${list.length ? '' : `<div class="empty" id="empty"><h3>No packages found.</h3><p>Try another search or clear your filters.</p><a class="button" href="#/">Clear filters ↗</a></div>`}
  </div></section>`;
}

// crystalshards Shards::IndexPage: masthead search lands here.
function searchPage() {
  const qRaw = (route.query.get('q') || '').trim(); const q = qRaw.toLowerCase();
  const sort = route.query.get('sort') || 'dependents';
  const license = route.query.get('license') || '';
  const minStars = route.query.get('min_stars') || '';
  const hasDocs = route.query.get('has_docs') === 'true';
  const topic = route.query.get('topic') || '';
  const pg = Math.max(1, parseInt(route.query.get('page') || '1', 10));
  page.title = qRaw ? `Search: ${qRaw}` : 'Browse modules';
  let list = MODS.filter(m => !q || [m.name, m.module, m.description, m.repo.split('/')[0], m.topics.join(' ')].join(' ').toLowerCase().includes(q));
  if (license === '_none') list = list.filter(m => !m.license); else if (license) list = list.filter(m => m.license === license);
  if (minStars) list = list.filter(m => m.stars >= +minStars);
  if (hasDocs) list = list.filter(mainBuilt);
  if (topic === '_none') list = list.filter(m => !m.topics.length); else if (topic) list = list.filter(m => m.topics.includes(topic));
  const sorts = { dependents: (a, b) => b.dependents - a.dependents || b.stars - a.stars || a.name.localeCompare(b.name), stars: (a, b) => b.stars - a.stars || a.name.localeCompare(b.name), updated: (a, b) => (b.pushed || '').localeCompare(a.pushed || ''), name: (a, b) => a.name.localeCompare(b.name) };
  list.sort(sorts[sort] || sorts.dependents);
  const total = list.length; const pages = Math.max(1, Math.ceil(total / PER_PAGE));
  const shown = list.slice((pg - 1) * PER_PAGE, pg * PER_PAGE);
  const licenses = [...new Set(MODS.map(m => m.license).filter(Boolean))].sort();
  const state = { q: qRaw, sort: sort === 'dependents' ? '' : sort, license, min_stars: minStars, has_docs: hasDocs ? 'true' : '', topic };
  const active = license || minStars || hasDocs || topic || sort !== 'dependents';
  const sel = (name, label, opts, cur) => `<select name="${name}" aria-label="${label}">${opts.map(([v, l]) => `<option value="${esc(v)}"${cur === v ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  return `<section class="detail search-page"><nav class="breadcrumbs" aria-label="Breadcrumb"><a class="text-link" href="#/?anchor=catalog">Packages</a> / <span aria-current="page">Search</span></nav>
    <h1>${qRaw ? `Search: ${esc(qRaw)}` : 'Browse modules'}</h1>
    ${qRaw ? `<p class="lead search-results-count">Found ${total} module${total === 1 ? '' : 's'} matching <strong>${esc(qRaw)}</strong></p>` : `<p class="lead search-results-count">${total} module${total === 1 ? '' : 's'}</p>`}
    <form class="filters search-filters" data-action="/search">
      <label class="search"><span aria-hidden="true">⌕</span><input id="search" name="q" value="${esc(qRaw)}" placeholder="Search packages…" aria-label="Search packages"><kbd>/</kbd></label>
      ${sel('sort', 'Sort by', [['dependents', 'Most depended on'], ['stars', 'Most stars'], ['updated', 'Recently updated'], ['name', 'Name A–Z']], sort)}
      ${sel('license', 'License', [['', 'All licenses'], ...licenses.map(l => [l, l]), ['_none', 'License not declared']], license)}
      ${sel('min_stars', 'Minimum stars', [['', 'Any stars'], ['1', '1+ stars'], ['3', '3+ stars'], ['5', '5+ stars']], minStars)}
      ${sel('topic', 'Category', [['', 'All categories'], ...topicCounts().map(([t]) => [t, t]), ['_none', 'Uncategorized']], topic)}
      <label class="check"><input type="checkbox" name="has_docs" value="true"${hasDocs ? ' checked' : ''}> Has documentation</label>
      <button type="submit">Apply filters →</button>
    </form>
    <div class="catalog-note"><span class="dot"></span>${active ? `Filtered. <a class="text-link clear-filters" href="${href('/search', { q: qRaw })}">Clear filters</a>` : 'Sorted by how many indexed modules require each one, then stars.'}</div>
    ${shown.length ? `<h2 class="visually-hidden">Results</h2><div class="package-grid" id="package-grid">${shown.map(m => packCard(m, 3)).join('')}</div>
      ${pages > 1 ? `<nav class="pagination" aria-label="Pages">${pg > 1 ? `<a class="text-link pagination-link" href="${href('/search', { ...state, page: pg - 1 })}">← Previous</a>` : ''}<span class="pagination-info">Page ${pg} of ${pages}</span>${pg < pages ? `<a class="text-link pagination-link" href="${href('/search', { ...state, page: pg + 1 })}">Next →</a>` : ''}</nav>` : ''}`
      : `<div class="empty"><h3>${qRaw ? 'No modules found matching your search.' : 'No modules available yet.'}</h3><p>Try another search or clear your filters.</p>${qRaw || active ? `<a class="button" href="#/search">View all modules ↗</a>` : ''}</div>`}
  </section>`;
}

// A packs card (src/views/listing.eiy), carrying what a crystalshards
// ShardCard adds: the docs link and the license.
function packCard(m, level) {
  const v = latest(m);
  const cat = m.topics.length ? `<a href="${href('/', { topic: m.topics[0] })}#catalog">${esc(m.topics[0])}</a>` : `<a href="${href('/', { topic: '_none' })}">Uncategorized</a>`;
  return `<article class="package"><div class="package-top"><span class="package-icon" aria-hidden="true">${esc(m.slug[0])}</span><span class="badge module">${esc(v ? v.tag : 'No release')}</span></div>
    <h${level}><a href="${modHref(m)}">${esc(m.name)}<span aria-hidden="true">↗</span></a></h${level}><p>${esc(m.description)}</p>
    <p class="package-stats">${esc(['★ ' + m.stars, m.dependents ? 'used by ' + m.dependents : '', m.pushed ? 'updated ' + ago(m.pushed) : ''].filter(Boolean).join(' · '))}</p>
    <div class="package-bottom">${cat}<span class="package-links"><a href="${docsHref(m)}">Docs<span class="visually-hidden"> for ${esc(m.name)}</span></a>${m.license ? ` · ${esc(m.license)}` : ''}</span></div></article>`;
}

// crystalshards Shards::ShowPage, section for section, in order.
function modulePage(pathRaw) {
  let path = pathRaw, twin = '';
  const t = path.match(/^(.*)\/-\/(index\.md|module\.json)$/); if (t) { path = t[1]; twin = t[2]; }
  const at = path.match(/^(.+?)@(v[^/]+)$/);
  const m = byPath[(at ? at[1] : path).toLowerCase()];
  if (!m) return notFound(`No module at ${path}.`);
  const versions = m.versions;
  const sel = at ? findVersion(m, at[2]) : latest(m);
  if (at && !sel) return notFound(`${m.module} has no version ${at[2]}.`);
  page.title = m.name + (at ? ' ' + sel.tag : '');
  const base = '/' + m.module + (at ? '@' + sel.tag : '');
  page.md = href(base + '/-/index.md'); page.json = href(base + '/-/module.json');
  if (twin === 'index.md') return twinView('Markdown twin', moduleMarkdown(m, sel), 'text/markdown', href(base));
  if (twin === 'module.json') return twinView('Module data', JSON.stringify(moduleJson(m, sel), null, 2), 'application/json', href(base));

  const older = sel && versions[0] && sel.tag !== versions[0].tag;
  const deps = sel && sel.mod ? sel.mod.require : [];
  const dependents = m.dependent_list.map(s => bySlug[s]);

  const picker = !versions.length ? `<span class="version-pill version-pill-empty">No tagged releases</span>` : `<details class="version-picker"><summary class="version-picker-summary"><span class="visually-hidden">Version, currently </span><span class="version-picker-current">${esc(sel.tag)}</span><span class="version-picker-count">${plural(versions.length, 'version')}</span>${ICON.caret}</summary>
    <ul class="version-picker-list">${versions.map((v, i) => { const cur = v.tag === sel.tag; const body = `<span class="version-picker-label">${esc(v.tag)}</span>${i === 0 ? '<span class="badge badge-latest">latest</span>' : ''}${v.mod ? '' : '<span class="badge badge-warn">no iyi.mod</span>'}<span class="version-date">${fmtDate(v.date)}</span>`; return `<li class="version-picker-item"${cur ? ' aria-current="true"' : ''}>${cur ? `<span class="version-picker-option version-picker-option-static">${body}</span>` : `<a class="version-picker-option" href="${modHref(m, v.tag)}">${body}</a>`}</li>`; }).join('')}</ul></details>`;

  const notices = [];
  const notice = (level, icon, text) => `<div class="module-notice module-notice-${level}">${ICON[icon]}<p>${text}</p></div>`;
  if (!versions.length) notices.push(notice('info', 'tag', `No tagged releases. <code>iyi get</code> resolves a version from a git tag, and this repository has none, so it takes the default branch (<code>${esc(m.default_branch)}</code>) as the latest and records a pseudo-version for the commit.`));
  else if (sel && !sel.mod) notices.push(notice('warn', 'warn', `There is no iyi.mod at ${esc(sel.tag)}, so the requirements below are unknown for this tag rather than absent.`));

  // crystalshards "Installation": the get, the iyi.mod line it writes, and
  // the import, each with Copy (getStep and rootStep, shared with the docs).
  const install = `<h2>Installation</h2><div class="use">${getStep(m, sel)}${!versions.length ? `<p class="use-note">No release to pin to, so this tracks the default branch and will change under you.</p>` : ''}${rootStep(m, sel)}</div>`;
  let manifest;
  if (!sel) manifest = `<p class="text-muted">No iyi.mod has been indexed for this repository: there is no tag to read it from. You can read it on the <a href="${esc(m.source)}" target="_blank" rel="noopener">repository</a>.</p>`;
  else if (!sel.mod) manifest = `<p class="text-muted">No iyi.mod at ${esc(sel.tag)}. You can read the tree on the <a href="${esc(m.source)}/tree/${esc(sel.tag)}" target="_blank" rel="noopener">repository</a>.</p>`;
  else if (!sel.mod.require.length && !sel.mod.replace.length) manifest = `<dl class="manifest-facts"><dt>Module</dt><dd><code>${esc(sel.mod.module)}</code></dd></dl><p class="text-muted">This iyi.mod declares only its module path: no requirements and no replacements.</p>`;
  else manifest = `<dl class="manifest-facts"><dt>Module</dt><dd><code>${esc(sel.mod.module)}</code></dd><dt>Requires</dt><dd>${plural(sel.mod.require.length, 'module')}</dd>${sel.mod.replace.length ? `<dt>Replace</dt><dd><ul class="manifest-list">${sel.mod.replace.map(r => `<li><code>${esc(r)}</code></li>`).join('')}</ul></dd>` : ''}</dl>`;

  const depItem = d => { const target = byPath[d.path.toLowerCase()]; return `<li>${target ? `<a href="${modHref(target)}"><code>${esc(d.path)}</code></a>` : `<code>${esc(d.path)}</code>`} <span class="dep-version">${esc(d.version)}</span>${d.alias ? ` <span class="dep-note">as ${esc(d.alias)}</span>` : ''}${target ? '' : ' <span class="dep-note">not in the registry</span>'}</li>`; };
  const depSection = !versions.length ? '' : `<h2>Dependencies</h2>${deps.length ? `<h3 class="module-subhead">Requires</h3><ul>${deps.map(depItem).join('')}</ul>` : `<p>${sel.mod ? 'This version declares no dependencies.' : 'Unknown: there is no iyi.mod at this tag.'}</p>`}`;

  const readme = `<h2>README</h2>${m.readme ? `${older ? '<p>This README is the one indexed from the repository at its latest ref, not from the tag for this version.</p>' : ''}<div class="readme">${m.readme}</div>` : `<p>No README has been indexed for this module yet. You can read it on the <a href="${esc(m.source)}" target="_blank" rel="noopener">repository</a>.</p>`}`;

  const lv = latest(m);
  const builtOlder = builtVersions(m).filter(v => !lv || v.tag !== lv.tag);
  let docNote;
  if (!lv) docNote = 'No release to build docs from yet. Docs are built per tagged release.';
  else if (lv.docs.status === 'built') docNote = `Built from the current release, ${esc(lv.tag)}, by <code>iyi doc --json</code>.`;
  else docNote = `The current release, ${esc(lv.tag)}, did not build: ${esc(shortReason(lv.docs.reason))}${builtOlder.length ? ` Docs exist for ${builtOlder.map(v => `<a href="${docsHref(m, v.tag)}">${esc(v.tag)}</a>`).join(', ')}.` : ''}`;
  // crystalshards' sidebar sections, in its order, each in a packs
  // `.metadata` box (src/views/detail.eiy).
  const box = (title, body, extra = '') => `<div class="metadata${extra}"><h3>${esc(title)}</h3>${body}</div>`;
  const sidebar = [
    box('Documentation', `<a class="button" href="${docsHref(m)}">Read the API docs ↗</a><p class="care">${docNote}</p>`, ' metadata-lead'),
    box('Links', `<ul class="link-list"><li><a href="${esc(m.source)}" target="_blank" rel="noopener">Repository ↗</a></li>${m.homepage ? `<li><a href="${esc(m.homepage)}" target="_blank" rel="noopener">Homepage ↗</a></li>` : ''}<li><a href="${page.md}">This page as Markdown</a></li><li><a href="${page.json}">Module data (JSON)</a></li></ul>`),
    sel ? box('This release', `<dl><dt>Version</dt><dd>${esc(sel.tag)}</dd><dt>Tagged</dt><dd>${fmtDate(sel.date)}, ${ago(sel.date)}</dd><dt>Commit</dt><dd><code>${esc(sel.sha.slice(0, 12))}</code></dd><dt>iyi.mod</dt><dd>${sel.mod ? 'indexed' : 'none at this tag'}</dd><dt>API docs</dt><dd><a href="${docsHref(m, sel.tag)}">${sel.docs.status === 'built' ? 'built' : 'build failed'}</a></dd></dl>`) : '',
    box('Dependents', dependents.length ? `<ul class="link-list">${dependents.map(d => `<li><a href="${modHref(d)}">${esc(d.name)}</a></li>`).join('')}</ul>` : '<p>No indexed module depends on this one yet.</p>'),
    box('Repository', `<p>${esc(m.module.replace(/\/v\d+$/, ''))}</p><a class="button" href="${esc(m.source)}" target="_blank" rel="noopener noreferrer">View source ↗</a><p class="care">Published by its author, not reviewed by iyipacks. Check the source before you use it. <a href="https://github.com/iyilang/packs/issues" target="_blank" rel="noopener noreferrer">Report a problem ↗</a></p>`),
    box('Metadata', `<dl><dt>Created</dt><dd>${fmtDate(m.created)}</dd><dt>Activity</dt><dd>last push ${ago(m.pushed)}</dd><dt>Versions</dt><dd>${versions.length}</dd><dt>Stars</dt><dd>${m.stars}</dd><dt>Contributors</dt><dd>${m.contributors}</dd><dt>Forks</dt><dd>${m.forks}</dd><dt>Open issues and PRs</dt><dd>${m.issues}</dd><dt>Topics</dt><dd>${m.topics.length ? m.topics.map(t => `<a href="${href('/search', { topic: t })}">${esc(t)}</a>`).join(', ') : 'none on GitHub'}</dd></dl>`),
  ].join('');

  return `<section class="detail module-page"><nav class="breadcrumbs" aria-label="Breadcrumb"><a class="text-link" href="#/?anchor=catalog">Packages</a> / ${m.topics.length ? `<a class="text-link" href="${href('/', { topic: m.topics[0] })}">${esc(m.topics[0])}</a> / ` : ''}<span aria-current="page">${esc(m.name)}</span></nav>
    <div class="module-title"><h1>${esc(m.name)}</h1>${picker}</div>
    <p class="module-path">${esc(m.module)}</p>
    <p class="lead">${m.description ? esc(m.description) : 'No description on the GitHub repository.'}</p>
    <div class="stats module-stats"><span><b>${m.stars}</b> stars</span><span><b>${m.dependents}</b> ${m.dependents === 1 ? 'dependent' : 'dependents'}</span><span>License <b>${m.license ? esc(m.license) : 'not declared'}</b></span></div>
    <div class="detail-grid"><div class="module-main">${notices.join('')}${install}<h2>iyi.mod</h2>${manifest}${depSection}${readme}</div><div class="module-side">${sidebar}</div></div></section>`;
}
const shortReason = r => { if (!r) return 'the compiler gave no reason.'; const s = r.replace(/^\S+@v\S+ does not compile: ?/, ''); if (!s) return 'the compiler gave no reason.'; const m = s.match(/^(.+?[.!?])(\s|$)/); return (m ? m[1] : s).replace(/\s*\(SPEC[^)]*\)\.?$/, '.'); };

function moduleJson(m, v) {
  const { readme, ...rest } = m;
  const inst = installOf(m, v), row = checkRow(m, v), ex = importsOf(v && v.docs.exports);
  const imp = ex ? (ex.root || ex.example) && ex.modules[ex.root || ex.example].shown : row && row.rootFile ? inst.root : null;
  return { ...rest, selected_version: v ? v.tag : null, install: { get: inst.get, refused: row && row.get && !row.get.ok ? row.get.out : null, require: row && row.require && row.require[0] || inst.require, alias: inst.alias, import: imp || null, import_checked: imp && row && row.lines[imp] ? { compiler: CHECKED, ...row.lines[imp] } : null }, readme: m.readme ? '(rendered HTML, omitted from this view)' : null };
}
function moduleMarkdown(m, v) {
  const L = [`# ${m.name}`, '', `\`${m.module}\``, '', m.description || '(no description)', '', `- Stars: ${m.stars}`, `- Dependents: ${m.dependents}${m.dependent_list.length ? ' (' + m.dependent_list.map(s => bySlug[s].module).join(', ') + ')' : ''}`, `- License: ${m.license || 'not declared'}`, `- Topics: ${m.topics.join(', ') || 'none'}`, `- Repository: ${m.source}`, `- Docs: https://docs.iyi.dev/${m.module}`, '', '## Installation', '', ...useMarkdown(m, v, null, v && v.docs.exports)];
  if (v) { L.push(`## ${v.tag}`, '', `- Tagged: ${v.date.slice(0, 10)}`, `- Commit: ${v.sha}`, `- API docs: ${v.docs.status === 'built' ? 'built' : 'build failed: ' + (v.docs.reason || 'no reason given')}`, ''); L.push('## Requires', ''); if (v.mod && v.mod.require.length) v.mod.require.forEach(d => L.push(`- ${d.path} ${d.version}`)); else L.push(v.mod ? 'None.' : 'Unknown: no iyi.mod at this tag.'); L.push(''); }
  L.push('## Versions', ''); m.versions.forEach(x => L.push(`- ${x.tag} (${x.date.slice(0, 10)})`)); if (!m.versions.length) L.push('No tagged releases.');
  return L.join('\n');
}

function twinView(title, text, type, back) {
  page.title = title;
  return `<section class="twin"><p><a class="text-link" href="${back}">← Back to the page</a></p><h1 style="font-weight:500;letter-spacing:-1px">${esc(title)}</h1>
    <p class="mock-note">Served as <code>${esc(type)}</code> at the URL in the bar above. ${type === 'application/json' && /exports/.test(title) ? 'Mock note: private and protected entries and instance-variable fields were removed from this copy to keep the file small; the real endpoint serves the compiler\'s JSON unchanged.' : ''}</p>
    <p><button type="button" class="button" data-copy>Copy</button></p><pre id="twin-text">${esc(text)}</pre></section>`;
}
function notFound(msg) { page.title = 'Not found'; return `<section class="detail"><h1>Not found</h1><p class="lead">${esc(msg)}</p><a class="button" href="${route.site === 'docs' ? '#/docs' : '#/'}">Home</a></section>`; }

// ---------------------------------------------------------------- docs site
// crystaldocs Components::Header in iyi.dev's colours and faces: one bar, a
// three-track grid of brand, search and menu, with search on the bar's centre
// line rather than on a bar of its own. The wordmark and scheme switch keep
// iyi.dev's scoped attribute so its Page.css draws them; the iyi.dev section
// links (Why iyi, Learn, Reference …) are in the colophon, as they always were;
// the menu has crystaldocs' three: the docs index, the library, the registry.
const CID = 'data-astro-cid-ybatimd6';
const IYI = 'https://iyi.dev';
function docsHeader(shell) {
  const B = window.BRAND;
  const browsing = route.path === '/docs/browse' || (route.path.startsWith('/docs/') && !route.path.startsWith('/docs/std') && route.path !== '/docs/search');
  const cur = on => on ? ' aria-current="page"' : '';
  return `<header class="site-header"><nav class="navbar${shell ? ' navbar-shell' : ''}" aria-label="Primary">
<div class="navbar-brand"><a class="wordmark" href="#/docs" aria-label="iyi docs, home" ${CID}><img src="${B.mascot28}" srcset="${B.mascot28} 1x, ${B.mascot28x2} 2x" alt="" width="28" height="26" ${CID}="true"><span ${CID}>iyi</span><span class="wordmark-site">docs</span></a></div>
${searchForm({ id: 'docs-search', action: '/docs/search', placeholder: 'Search documentation…', noun: 'docs', value: route.path === '/docs/search' ? route.query.get('q') || '' : '' }).replace('class="search-form"', 'class="search-form search-form-compact"')}
<div class="navbar-menu"><a class="nav-link" href="#/docs/browse"${cur(browsing)}>Browse docs</a><a class="nav-link" href="#/docs/std"${cur(route.path.startsWith('/docs/std'))}>Standard library</a><a class="nav-link" href="#/">Packages</a><button type="button" class="icon-button scheme-toggle" ${CID}><svg class="to-dark" viewBox="0 0 16 16" aria-hidden="true" focusable="false" ${CID}><path d="M14 8.53A6 6 0 1 1 7.47 2a4.67 4.67 0 0 0 6.53 6.53z" ${CID}></path></svg><svg class="to-light" viewBox="0 0 16 16" aria-hidden="true" focusable="false" ${CID}><circle cx="8" cy="8" r="3" ${CID}></circle><path d="M8 1.1V3.4M8 12.6V14.9M1.1 8H3.4M12.6 8H14.9M3.12 3.12l1.63 1.63M11.25 11.25l1.63 1.63M3.12 12.88l1.63-1.63M11.25 4.75l1.63-1.63" ${CID}></path></svg><span class="visually-hidden" ${CID}>Switch the color scheme</span></button></div>
</nav></header>`;
}
function docsFooter() {
  const B = window.BRAND;
  const a = (h, l) => `<li ${CID}><a href="${h}" ${CID}>${l}</a></li>`;
  return `<footer class="colophon" ${CID}><div class="colophon-inner" ${CID}><div class="colophon-top" ${CID}><div class="colophon-brand" ${CID}><a class="wordmark wordmark--large" href="#/docs" ${CID}><img src="${B.mascot40}" srcset="${B.mascot40} 1x, ${B.mascot40x2} 2x" alt="The iyi mascot, a waving heart" width="40" height="37" ${CID}="true"><span ${CID}>iyi</span></a><p ${CID}><strong ${CID}>iyi is Turkish for good.</strong> docs.iyi.dev is the API reference for the iyi standard library and for every module on packs.iyi.dev, built by <code>iyi doc --json</code> from the source at each tag.</p><a class="button button--ink" href="${IYI}/install/" ${CID}>Install iyi →</a></div>
<nav class="colophon-links" aria-label="Footer" ${CID}><ul ${CID}>${a(IYI + '/why/', 'Why iyi')}${a(IYI + '/learn/', 'Learn')}${a(IYI + '/reference/', 'Reference')}${a('#/docs', 'Docs')}${a(IYI + '/agents/', 'Agents')}${a(IYI + '/playground/', 'Playground')}${a(IYI + '/blog/', 'Blog')}${a(IYI + '/install/', 'Install')}</ul><ul ${CID}>${a('#/', 'Packages')}${a('https://github.com/iyilang/iyi', 'Source on GitHub')}${a('https://www.reddit.com/r/iyilang/', 'Reddit')}${a('https://discord.gg/hKYtbSNTx2', 'Discord')}${a('https://forum.iyi.dev/', 'Forum')}${a('https://x.com/iyi_lang', 'X')}${a(IYI + '/project/notice/', 'License and notices')}</ul></nav></div>
<p class="colophon-bottom" ${CID}><span ${CID}>docs built with iyi <a href="https://github.com/iyilang/iyi/releases/tag/v0.22.0" ${CID}>0.22.0</a> · ${esc(SNAPSHOT)}</span><span ${CID}>${totalBuilt()} of ${totalVersions()} tagged versions built</span></p></div></footer>`;
}

function renderDocs() {
  const p = route.path.replace(/^\/docs\/?/, '');
  if (p === '') return docsHome();
  if (p === 'search') return docsSearch();
  if (p === 'browse') return docsBrowse();
  if (p === 'std') return stdIndex();
  if (p.startsWith('std/')) return stdPage(p);
  // A module path, then @version, then an in-package module and type.
  const lower = p.toLowerCase();
  const m = MODS.slice().sort((a, b) => b.module.length - a.module.length).find(x => lower === x.module.toLowerCase() || lower.startsWith(x.module.toLowerCase() + '@') || lower.startsWith(x.module.toLowerCase() + '/'));
  if (!m) return notFound(`No module at ${p}.`);
  let rest = p.slice(m.module.length); let tag = null;
  const vm = rest.match(/^@(v[^/]+)(.*)$/); if (vm) { tag = vm[1]; rest = vm[2]; }
  rest = rest.replace(/^\//, '');
  if (rest === 'versions') return docsVersions(m);
  const v = tag ? findVersion(m, tag) : latest(m);
  if (tag && !v) return docsVersionNotFound(m, tag);
  if (!v) return docsNoReleases(m);
  const exp = docsOf(v);
  if (rest === '-/exports.json') { page.title = 'exports.json'; return exp ? twinView(`${m.module}@${v.tag} exports.json`, JSON.stringify(exp, null, 1), 'application/json', docsHref(m, tag)) : docsNotBuilt(m, v, !!tag); }
  const isMd = rest.endsWith('/-/index.md') || rest === '-/index.md';
  const inner = rest.replace(/\/?-\/index\.md$/, '');
  if (!exp) return docsNotBuilt(m, v, !!tag);
  const ctx = { pkg: m, v, exp, key: v.docs.exports, base: '/docs/' + m.module + (tag ? '@' + v.tag : ''), label: m.module, older: v.tag !== latest(m).tag, repo: m.source };
  if (isMd) return twinView('Markdown twin', docsMarkdown(ctx, inner), 'text/markdown', href(ctx.base + (inner ? '/' + inner : '')));
  return docsInner(ctx, inner);
}

// Resolves "db/core/Database" against the exports: the longest module path
// first, then a type path inside it.
function resolveInner(exp, inner) {
  if (!inner) return {};
  const segs = inner.split('/');
  for (let i = segs.length; i > 0; i--) {
    const modName = segs.slice(0, i).join('/');
    const mod = exp.modules.find(x => x.module === modName);
    if (!mod) continue;
    let types = mod.types, type = null;
    for (const s of segs.slice(i)) { type = (types || []).find(t => t.name === s); if (!type) return { mod, missing: s }; types = Array.isArray(type.types) ? type.types : []; }
    return { mod, type, typePath: segs.slice(i) };
  }
  return { missing: inner };
}

function docsInner(ctx, inner) {
  const r = resolveInner(ctx.exp, inner);
  if (r.missing) return notFound(`${ctx.label} ${ctx.v ? ctx.v.tag + ' ' : ''}has no export ${r.missing}.`);
  page.md = href(ctx.base + (inner ? '/' + inner : '') + '/-/index.md');
  if (ctx.pkg) page.json = href(ctx.base + '/-/exports.json');
  const main = r.type ? typeMain(ctx, r.mod, r.type, r.typePath) : r.mod ? moduleMain(ctx, r.mod) : packageMain(ctx);
  return `<div class="docs-shell">${docsSidebar(ctx, r)}<div class="docs-main">${main}</div></div>`;
}

function crumbs(items) { return `<nav aria-label="Breadcrumb"><ol class="breadcrumb-list">${items.map((it, i) => `<li class="breadcrumb-item">${i ? '<span class="breadcrumb-separator" aria-hidden="true">/</span>' : ''}${i === items.length - 1 ? `<span class="breadcrumb-current" aria-current="page">${esc(it[0])}</span>` : `<a href="${it[1]}">${esc(it[0])}</a>`}</li>`).join('')}</ol></nav>`; }
const baseCrumbs = ctx => ctx.pkg ? [['Home', '#/docs'], ['Documentation', '#/docs/browse'], [ctx.pkg.module, docsHref(ctx.pkg)], [ctx.v.tag, href(ctx.base)]] : [['Home', '#/docs'], ['Standard library', '#/docs/std']];

function docsSidebar(ctx, r) {
  const cur = r.mod ? r.mod.module + (r.typePath && r.typePath.length ? '/' + r.typePath.join('/') : '') : '';
  // A row is a toggle button and a link side by side, never a link inside a
  // summary: a focusable element inside another fails WCAG 4.1.2.
  let seq = 0;
  const branch = (name, link, open, kids, dataName) => { const id = `nav-${seq++}`; return `<li class="docs-nav-item" data-name="${esc(dataName)}"><div class="docs-nav-row">${kids ? `<button type="button" class="docs-nav-toggle" aria-expanded="${open}" aria-controls="${id}"><span class="visually-hidden">Contents of ${esc(name)}</span></button>` : '<span class="docs-nav-spacer"></span>'}${link}</div>${kids ? `<ul class="docs-nav-list docs-nav-sublist" id="${id}"${open ? '' : ' hidden'}>${kids}</ul>` : ''}</li>`; };
  const node = (mod, t, path) => { const kids = Array.isArray(t.types) ? t.types : []; const p = path + '/' + t.name; const link = `<a class="docs-nav-link${p === cur ? ' is-current' : ''}" href="${href(ctx.base + '/' + p)}" title="${esc(t.kind)} ${esc(p.split('/').slice(mod.module.split('/').length).join('::'))}"${p === cur ? ' aria-current="page"' : ''}><span class="docs-nav-name">${esc(t.name)}</span></a>`;
    return branch(t.name, link, cur === p || cur.startsWith(p + '/'), kids.length ? kids.map(k => node(mod, k, p)).join('') : '', (mod.module + ' ' + p.replace(/\//g, '::')).toLowerCase()); };
  const tree = ctx.exp.modules.map(mod => { const open = cur === mod.module || cur.startsWith(mod.module + '/'); const ml = `<a class="docs-nav-link${cur === mod.module ? ' is-current' : ''}" href="${href(ctx.base + '/' + mod.module)}"${cur === mod.module ? ' aria-current="page"' : ''}><span class="docs-nav-name">${esc(mod.module)}</span></a>`;
    return branch(mod.module, ml, open, mod.types.map(t => node(mod, t, mod.module)).join(''), mod.module.toLowerCase()); }).join('');
  let switcher = '';
  if (ctx.pkg) { const built = builtVersions(ctx.pkg), unbuilt = ctx.pkg.versions.filter(v => v.docs.status !== 'built'); const opt = v => `<option value="${docsHref(ctx.pkg, v.tag)}"${v.tag === ctx.v.tag ? ' selected' : ''}>${esc(v.tag)}</option>`;
    switcher = `<div class="docs-nav-version docs-version-switcher"><label class="docs-nav-version-label" for="version-select">Version:</label><select id="version-select" class="docs-nav-version-select" data-nav-select>${built.length ? `<optgroup label="Documented">${built.map(opt).join('')}</optgroup>` : ''}${unbuilt.length ? `<optgroup label="Did not build">${unbuilt.map(opt).join('')}</optgroup>` : ''}</select></div>`; }
  else switcher = `<p class="docs-nav-version-label">Compiler: iyi ${esc(STD.compiler)}</p>`;
  return `<aside class="docs-sidebar"><div class="docs-sidebar-inner"><nav class="docs-nav" aria-label="Package contents">
    <div class="docs-nav-group"><h2 class="docs-nav-heading"><a href="${href(ctx.base)}">${esc(ctx.label)}</a></h2>${switcher}</div>
    <div class="docs-nav-group"><label class="visually-hidden" for="docs-type-filter">Filter modules and types</label><input type="search" id="docs-type-filter" class="docs-nav-filter" placeholder="Filter modules and types" autocomplete="off" data-docs-filter></div>
    <div class="docs-nav-group"><h3 class="docs-nav-heading">Modules and types</h3><p class="docs-nav-status" role="status" data-docs-filter-status></p><ul class="docs-nav-list docs-nav-tree" data-docs-nav-tree>${tree}</ul></div>
  </nav></div></aside>`;
}

function olderNotice(ctx) { return ctx.older ? `<p class="docs-notice">You are reading ${esc(ctx.v.tag)}. The current release is <a href="${docsHref(ctx.pkg)}">${esc(latest(ctx.pkg).tag)}</a>. This page is served with <code>noindex, follow</code> and its canonical URL is its own.</p>` : ''; }

function packageMain(ctx) {
  const { pkg: m, v, exp } = ctx;
  page.title = `${m.module} ${v.tag}`;
  return `${crumbs(baseCrumbs(ctx))}${olderNotice(ctx)}<header class="docs-type-header"><span class="docs-kind">package</span><h1 class="docs-type-name">${esc(m.module)}</h1>
    <p class="docs-ancestry">${esc(v.tag)} / published ${fmtDate(v.date)} / <a class="docs-external" href="${esc(m.source)}/tree/${esc(v.tag)}" target="_blank" rel="noopener">repository</a> / <a href="${href(ctx.base + '/-/exports.json')}">exports.json</a> / built with iyi ${esc(exp.compiler)}</p>
    ${m.description ? `<p class="docs-summary">${esc(m.description)}</p>` : ''}</header>
    ${useSection(ctx)}
    ${m.readme ? `<section class="docs-section"><div class="docs-readme readme-content">${ctx.older ? '<p class="text-muted">This README is the one indexed from the repository at its latest ref, not from the tag for this version.</p>' : ''}${m.readme}</div></section>` : ''}
    <section class="docs-section"><h2 class="docs-section-heading">API</h2><ul class="docs-toc">${exp.modules.map(mod => `<li><a class="docs-toc-link" href="${href(ctx.base + '/' + mod.module)}">${esc(mod.module)}</a><span class="docs-toc-meta">${[mod.types.length ? plural(mod.types.length, 'type') : '', mod.functions.length ? plural(mod.functions.length, 'function') : '', mod.macros.length ? plural(mod.macros.length, 'macro') : ''].filter(Boolean).join(', ') || 'no public exports'}</span></li>`).join('')}</ul></section>`;
}

function sig(ctx, rendered, name, mod) {
  // "def name(args) : Ret" with the name marked and resolvable type names linked.
  let s = esc(rendered);
  s = s.replace(/^((?:pub\s+)?(?:def|macro)\s+(?:self\.)?)/, '<span class="kw">$1</span>');
  const nameEsc = esc(name);
  const at = s.indexOf(nameEsc, s.indexOf('</span>') >= 0 ? s.indexOf('</span>') : 0);
  if (at >= 0) s = s.slice(0, at) + `<span class="docs-member-name">${nameEsc}</span>` + s.slice(at + nameEsc.length);
  const index = typeIndex(ctx);
  return s.replace(/(<[^>]+>)|\b([A-Z][A-Za-z0-9_]*(?:::[A-Z][A-Za-z0-9_]*)*)/g, (all, tagm, word) => { if (tagm) return tagm; const hit = index[word] || index[word.split('::').pop()]; return hit && hit.length === 1 ? `<a href="${href(ctx.base + '/' + hit[0])}">${word}</a>` : word; });
}
function typeIndex(ctx) {
  if (ctx._index) return ctx._index;
  const idx = {};
  const walk = (mod, t, path) => { const p = path + '/' + t.name; (idx[t.name] = idx[t.name] || []).push(p); (Array.isArray(t.types) ? t.types : []).forEach(k => walk(mod, k, p)); };
  ctx.exp.modules.forEach(mod => mod.types.forEach(t => walk(mod, t, mod.module)));
  return (ctx._index = idx);
}
const anchorOf = (f, i) => `${f.receiver === 'self' ? 'self-' : ''}${f.name.replace(/[^A-Za-z0-9_?!]/g, c => '-' + c.charCodeAt(0))}-${i}`;
function member(ctx, f, i, modName, file) {
  const id = anchorOf(f, i);
  return `<div class="docs-member" id="${esc(id)}"><p class="docs-member-signature">${sig(ctx, f.rendered, f.name, modName)}</p>
    ${f.doc ? `<div class="docs-member-doc">${md(f.doc)}</div>` : ''}
    <div class="docs-member-actions"><a href="${href(route.path, { anchor: id })}">Link</a>${file ? `<a class="docs-member-source" href="${esc(file)}" target="_blank" rel="noopener">Source file</a>` : ''}</div></div>`;
}
const sourceFile = (ctx, modName) => ctx.pkg ? `${ctx.pkg.source}/blob/${ctx.v.tag}/${modName}.iyi` : `https://github.com/iyilang/iyi/blob/v${STD.compiler}/src/${modName}.iyi`;

// ---------------------------------------------------------------- get and import
// Every `iyi get`, `require` and `import` line below comes from D.imports,
// which imports.py derive() computes from the module path and the exports.
// D.imports.check is imports.py's run of each line through `iyi check`.
const IMP = D.imports;
const CHECKED = IMP.check.compiler;
const installOf = (m, v) => v ? IMP.modules[m.slug].versions[v.tag] : IMP.modules[m.slug].head;
const checkRow = (m, v) => IMP.check.results[m ? `${m.slug}@${v ? v.tag : 'head'}` : 'std'] || null;
const importsOf = key => key ? IMP.exports[key] : null;
const cmd = text => `<div class="cmd"><code>${text.split(/(\s+)/).map(t => /^--?[a-z]/.test(t) ? `<span class="cmd-flag">${esc(t)}</span>` : esc(t)).join('')}</code><button type="button" class="cmd-copy" data-copy-text="${esc(text)}" aria-label="Copy: ${esc(text)}">Copy</button></div>`;
function checkNote(row, line) {
  const r = row && row.lines && row.lines[line];
  if (!r) return '';
  return r.ok ? `<p class="use-check">Checked: compiles under iyi ${esc(CHECKED)}.</p>` : `<p class="use-check use-check-bad">Does not compile under iyi ${esc(CHECKED)}: <code>${esc(r.error.replace(/^Error: /, ''))}</code></p>`;
}
function starNote(d) { return d.names.length > IMP.shownNames ? `<p class="use-note"><code>::*</code> brings all ${d.names.length} exported names; <code>::{…}</code> selects only the ones you use.</p>` : ''; }
function everyLine(row, d) { return d.names.length > IMP.shownNames ? `<details class="use-more"><summary>Every export by name</summary>${cmd(d.every)}${checkNote(row, d.every)}</details>` : ''; }
// Step 1, `iyi get`, and what it writes into iyi.mod, or why it refuses.
function getStep(m, v) {
  const inst = installOf(m, v), row = checkRow(m, v);
  const refused = row && row.get && !row.get.ok;
  const wrote = row && row.require && row.require[0] || inst.require;
  return `<p class="use-label">Add it to iyi.mod</p>${cmd(inst.get)}${refused ? `<p class="use-check use-check-bad">iyi ${esc(CHECKED)} refuses this: <code>${esc(row.get.out.replace(/^Error: (get: )?/, ''))}</code></p>` : `<p class="use-note">It writes <code>${esc(wrote)}</code>, and <code>${esc(inst.alias)}</code> stands for <code>${esc(inst.path)}</code> in this project's imports.</p>`}`;
}
// Step 2 for a whole version: the root module's line, or, when the package
// has no root file, one of its modules and why there is no bare import.
function rootStep(m, v) {
  const inst = installOf(m, v), row = checkRow(m, v);
  if (row && row.get && !row.get.ok) return '';
  const ex = importsOf(v && v.docs.exports);
  if (ex) {
    const name = ex.root || ex.example; if (!name) return '';
    const d = ex.modules[name];
    const lead = ex.root ? `<p class="use-label">Import it</p>` : `<p class="use-label">Import a module</p><p class="use-note">There is no <code>${esc(inst.rootFile)}</code> at the root, so there is no bare <code>import ${esc(inst.alias)}</code>: each module is imported by its path. For example, ${esc(name)}:</p>`;
    return `${lead}${cmd(d.shown)}${checkNote(row, d.shown)}${starNote(d)}`;
  }
  if (row && row.rootFile) {
    const r = row.lines[inst.root];
    return `<p class="use-label">Import it</p>${cmd(inst.root)}${checkNote(row, inst.root)}${r && r.ok && v ? '<p class="use-note">The import compiles; only the documentation build refused this version.</p>' : ''}`;
  }
  if (row && row.files) return `<p class="use-label">Import a module</p><p class="use-note">There is no <code>${esc(inst.rootFile)}</code> at the root, so there is no bare <code>import ${esc(inst.alias)}</code>. Each file is a module imported by its path; without a doc build, which of them export anything is unknown.</p><details class="use-more"><summary>${plural(row.files.length, 'file')} at this ${v ? 'tag' : 'commit'}</summary><ul class="use-files">${row.files.map(f => `<li><code>import ${esc(inst.alias)}/${esc(f)}</code></li>`).join('')}</ul></details>`;
  return '';
}
// The block on docs pages: the whole version, one module, or std.
function useSection(ctx, modName) {
  const head = h => `<section class="docs-section use" aria-labelledby="use-h"><h2 class="docs-section-heading" id="use-h">${h}</h2>`;
  if (!ctx.pkg) { const d = importsOf(ctx.key).modules[modName]; const row = checkRow(null); return `${head('Import')}<p class="use-note">Part of the standard library: nothing to get.</p>${cmd(d.shown)}${checkNote(row, d.shown)}${starNote(d)}${everyLine(row, d)}</section>`; }
  const row = checkRow(ctx.pkg, ctx.v);
  if (!modName) return `${head('Get and import')}${getStep(ctx.pkg, ctx.v)}${rootStep(ctx.pkg, ctx.v)}</section>`;
  const d = importsOf(ctx.key).modules[modName];
  return `${head('Get and import')}${getStep(ctx.pkg, ctx.v)}<p class="use-label">Import ${esc(modName)}</p>${cmd(d.shown)}${checkNote(row, d.shown)}${starNote(d)}${everyLine(row, d)}</section>`;
}
// A type page: the line that brings the type in, compact. A nested type comes
// in with its outermost type; a namespace (a `module` or `lib` the exports
// list without visibility) cannot be selected by name.
function typeLine(ctx, mod, typePath) {
  const d = importsOf(ctx.key).modules[mod.module];
  const named = d.names.includes(typePath[0]);
  return { d, named, line: named ? `import ${d.path}::{${typePath[0]}}` : `import ${d.path}` };
}
function typeImport(ctx, mod, typePath) {
  const { d, named, line } = typeLine(ctx, mod, typePath);
  const row = checkRow(ctx.pkg, ctx.v);
  const every = row && row.lines && row.lines[d.every];
  const notes = [];
  if (ctx.pkg) notes.push(`After <code>${esc(installOf(ctx.pkg, ctx.v).get)}</code>.`);
  if (typePath.length > 1) notes.push(`Then write <code>${esc(typePath.join('::'))}</code>.`);
  else if (!named) notes.push(`<code>${esc(typePath[0])}</code> is a namespace, not a name <code>::{…}</code> can select.`);
  if (every) notes.push(every.ok ? `Checked: compiles under iyi ${esc(CHECKED)}.` : `<span class="use-inline-bad">Does not compile under iyi ${esc(CHECKED)}</span>: the module page has the error.`);
  return `<div class="use-inline">${cmd(line)}<p class="use-note">${notes.join(' ')}</p></div>`;
}
// The same lines as Markdown, for the twins.
function useMarkdown(m, v, modName, key, typeImportLine) {
  const L = [];
  if (m) {
    const inst = installOf(m, v), row = checkRow(m, v);
    L.push('```sh', inst.get, '```', '', row && row.get && !row.get.ok ? `iyi ${CHECKED} refuses it: ${row.get.out.replace(/^Error: (get: )?/, '')}` : `It writes \`${row && row.require && row.require[0] || inst.require}\`.`, '');
  }
  const ex = importsOf(key);
  const name = modName || (ex && (ex.root || ex.example));
  if (typeImportLine) L.push('```iyi', typeImportLine, '```', '');
  else if (ex && name) L.push('```iyi', ex.modules[name].shown, '```', '');
  else if (m) { const row = checkRow(m, v); if (row && row.rootFile) L.push('```iyi', installOf(m, v).root, '```', ''); }
  return L;
}

function moduleMain(ctx, mod) {
  page.title = `${mod.module} · ${ctx.label}${ctx.v ? ' ' + ctx.v.tag : ''}`;
  const file = sourceFile(ctx, mod.module);
  const impls = mod.impls || [];
  return `${crumbs([...baseCrumbs(ctx), [mod.module, '']])}${ctx.pkg ? olderNotice(ctx) : ''}<header class="docs-type-header"><span class="docs-kind">module</span><h1 class="docs-type-name">${esc(mod.module)}</h1>
    <p class="docs-ancestry">${ctx.pkg ? `in ${esc(ctx.pkg.module)} ${esc(ctx.v.tag)} / ` : ''}<a class="docs-external" href="${esc(file)}" target="_blank" rel="noopener">source file</a> / interface ${esc((mod.interface_hash || '').slice(0, 12))}</p>
    ${ctx.summary ? `<p class="docs-summary">${esc(ctx.summary)}</p>` : ''}</header>
    ${useSection(ctx, mod.module)}
    ${mod.types.length ? `<section class="docs-section"><h2 class="docs-section-heading">Types</h2><ul class="docs-toc">${mod.types.map(t => `<li><a class="docs-toc-link" href="${href(ctx.base + '/' + mod.module + '/' + t.name)}">${esc(t.name)}${t.type_parameters ? '(' + esc(t.type_parameters.join(', ')) + ')' : ''}</a><span class="docs-toc-meta">${esc(t.kind)}</span>${t.doc ? `<div class="docs-member-doc">${md(firstSentence(t.doc))}</div>` : ''}</li>`).join('')}</ul></section>` : ''}
    ${mod.functions.length ? `<section class="docs-section"><h2 class="docs-section-heading">Functions</h2>${mod.functions.map((f, i) => member(ctx, f, i, mod.module, file)).join('')}</section>` : ''}
    ${mod.macros.length ? `<section class="docs-section"><h2 class="docs-section-heading">Macros</h2>${mod.macros.map((f, i) => member(ctx, f, 'm' + i, mod.module, file)).join('')}</section>` : ''}
    ${impls.length ? `<section class="docs-section"><h2 class="docs-section-heading">Implementations</h2><ul class="docs-toc">${impls.map(x => `<li><span class="docs-toc-link" style="text-decoration:none">impl ${esc(x.trait)} for ${esc(x.type)}</span></li>`).join('')}</ul></section>` : ''}
    ${!mod.types.length && !mod.functions.length && !mod.macros.length ? '<p class="text-muted">This module exports nothing public.</p>' : ''}`;
}

function typeMain(ctx, mod, t, typePath) {
  const full = t.name + (t.type_parameters ? '(' + t.type_parameters.join(', ') + ')' : '');
  page.title = `${typePath.join('::')} · ${mod.module}`;
  const file = sourceFile(ctx, mod.module);
  const ms = t.methods || [];
  const ctor = ms.filter(f => f.name === 'initialize' || (f.receiver === 'self' && f.name === 'new'));
  const cls = ms.filter(f => f.receiver === 'self' && f.name !== 'new');
  const inst = ms.filter(f => f.receiver !== 'self' && f.name !== 'initialize');
  const impls = (mod.impls || []).filter(x => x.type.split('::').pop().replace(/\(.*$/, '') === t.name || x.type.replace(/\s.*$/, '').split('(')[0].split('::').pop() === t.name);
  const kids = Array.isArray(t.types) ? t.types : [];
  const section = (h, list, pre) => list.length ? `<section class="docs-section"><h2 class="docs-section-heading">${h}</h2>${list.map((f, i) => member(ctx, f, pre + i, mod.module, file)).join('')}</section>` : '';
  return `${crumbs([...baseCrumbs(ctx), [mod.module, href(ctx.base + '/' + mod.module)], ...typePath.map((s, i) => [s, href(ctx.base + '/' + mod.module + '/' + typePath.slice(0, i + 1).join('/'))])])}${ctx.pkg ? olderNotice(ctx) : ''}
    <header class="docs-type-header"><span class="docs-kind">${esc(t.kind)}</span><h1 class="docs-type-name">${esc(full)}</h1>
    <p class="docs-ancestry">in <a href="${href(ctx.base + '/' + mod.module)}">${esc(mod.module)}</a>${t.alias_of ? ` / alias of ${sig(ctx, t.alias_of, '\u0000', mod.module)}` : ''}${impls.length ? ` / implements ${impls.map(x => esc(x.trait)).join(', ')}` : ''}${t.assoc_types ? ` / associated types ${esc(JSON.stringify(t.assoc_types))}` : ''}</p>${typeImport(ctx, mod, typePath)}</header>
    ${t.doc ? `<div class="docs-doc docs-section">${md(t.doc, 2)}</div>` : '<p class="text-muted docs-section">No doc comment.</p>'}
    ${t.members && t.members.length ? `<section class="docs-section"><h2 class="docs-section-heading">Members</h2>${t.members.map(x => `<div class="docs-member" id="member-${esc(x.name)}"><p class="docs-member-signature"><span class="docs-member-name">${esc(x.name)}</span> = ${esc(x.value)}</p></div>`).join('')}</section>` : ''}
    ${section('Constructors', ctor, 'c')}${section('Class methods', cls, 's')}${section('Instance methods', inst, 'i')}
    ${kids.length ? `<section class="docs-section"><h2 class="docs-section-heading">Nested types</h2><ul class="docs-toc">${kids.map(k => `<li><a class="docs-toc-link" href="${href(ctx.base + '/' + mod.module + '/' + typePath.concat(k.name).join('/'))}">${esc(k.name)}</a><span class="docs-toc-meta">${esc(k.kind)}</span></li>`).join('')}</ul></section>` : ''}
    ${!ms.length && !(t.members || []).length && !kids.length ? '<p class="text-muted">This type exports no public methods.</p>' : ''}`;
}

function docsHome() {
  page.title = 'Documentation for every iyi module';
  const recent = MODS.filter(m => m.versions.length).sort((a, b) => latest(b).date.localeCompare(latest(a).date));
  const ex = bySlug.db;
  return `<section class="intro"><div class="intro-copy"><h1 class="intro-title">Documentation for every iyi module</h1>
    <p class="intro-lede">API documentation for the standard library and every module on packs.iyi.dev, built by <code>iyi doc --json</code> from the source at each tag.</p></div>
    <dl class="intro-stats"><div><dt>Modules</dt><dd>${MODS.length}</dd></div><div><dt>Built versions</dt><dd>${totalBuilt()} / ${totalVersions()}</dd></div><div><dt>Std modules</dt><dd>${STD.modules.length}</dd></div></dl></section>
    <section><h2 class="visually-hidden">Using iyi docs</h2><div class="recipe-grid">
      <article class="recipe"><h3>Pin a version</h3><p>The version in the path is the version you read. Omit it and you follow the current release.</p><pre>https://docs.iyi.dev/${esc(ex.module)}@v0.5.0</pre></article>
      <article class="recipe"><h3>Link a module or type</h3><p>In-package modules and types are paths below the version. Methods are anchors on the type page.</p><pre>https://docs.iyi.dev/${esc(ex.module)}@v0.6.0/db/core/Database</pre></article>
      <article class="recipe"><h3>Read it as data</h3><p>Every page has a Markdown twin, and every version its compiler exports as JSON.</p><pre>https://docs.iyi.dev/${esc(ex.module)}@v0.6.0/-/exports.json</pre></article></div></section>
    <section class="home-section"><div class="section-head"><h2>Recently Updated</h2><span class="rule"></span><a href="#/docs/browse">View All Documentation →</a></div><div class="doc-grid">${recent.slice(0, 6).map(m => docCard(m, 3)).join('')}</div></section>
    <section class="home-section"><div class="section-head"><h2>Standard library</h2><span class="rule"></span><a href="#/docs/std">All ${STD.modules.length} modules →</a></div>${stdList(STD.modules.filter(s => ['std/json', 'std/http', 'std/time', 'std/file', 'std/log', 'std/uri'].includes(s.module)))}</section>`;
}
function docCard(m, level = 2) {
  const v = latest(m);
  const meta = !v ? `<span>${ICON.file} No release yet</span>` : v.docs.status === 'built' ? `<span>${ICON.file} Built</span><span>${ICON.clock} ${esc(fmtDate(v.date))}</span>` : `<span>${ICON.warn} Did not build</span>${builtVersions(m).length ? `<span>${plural(builtVersions(m).length, 'older version')} built</span>` : ''}`;
  return `<article class="doc-card"><div class="doc-card-header"><h${level} class="doc-name"><a href="${docsHref(m)}">${esc(m.module)}</a></h${level}>${v ? `<span class="doc-version">${esc(v.tag)}</span>` : ''}</div>${m.description ? `<p class="doc-description">${esc(m.description)}</p>` : '<p class="doc-description"></p>'}<div class="doc-meta">${meta}</div></article>`;
}
function stdList(list) {
  return `<ul class="std-list">${list.map(s => { const has = STD.exports[s.module]; return `<li>${has ? `<a href="${href('/docs/' + s.module)}">${esc(s.module)}</a>` : `<span class="std-name">${esc(s.module)}</span><span class="not-in-mock">not in this mock</span>`}${s.summary ? `<p>${esc(s.summary)}</p>` : ''}</li>`; }).join('')}</ul>`;
}
function docsBrowse() {
  page.title = 'Browse documentation';
  const list = MODS.slice().sort((a, b) => a.module.localeCompare(b.module));
  return `<section class="docs-page"><div class="page-header"><h1>Browse documentation</h1><p class="search-results-count">${MODS.length} modules from packs.iyi.dev; ${totalBuilt()} of ${totalVersions()} tagged versions built.</p></div><div class="doc-grid" style="margin-top:24px">${list.map(m => docCard(m, 2)).join('')}</div></section>`;
}
function stdIndex() {
  page.title = 'Standard library';
  page.md = href('/docs/std/-/index.md');
  return `<section class="docs-page">${crumbs([['Home', '#/docs'], ['Standard library', '']])}<header class="docs-type-header"><span class="docs-kind">standard library</span><h1 class="docs-type-name">std</h1>
    <p class="docs-ancestry">iyi ${esc(STD.compiler)} / ${STD.modules.length} modules / <a class="docs-external" href="https://github.com/iyilang/iyi/tree/v${esc(STD.compiler)}/src/std" target="_blank" rel="noopener">source</a></p>
    <p class="docs-summary">Ships with the compiler; nothing to install. The line under each module is the first sentence of the comment at the top of its source file.</p></header>${stdList(STD.modules)}</section>`;
}
function stdPage(p) {
  if (p === 'std/-/index.md') return twinView('Markdown twin', ['# The iyi standard library', '', `iyi ${STD.compiler}`, '', ...STD.modules.map(s => `- ${s.module}: ${s.summary}`)].join('\n'), 'text/markdown', '#/docs/std');
  const segs = p.split('/');
  const modName = segs.slice(0, 2).join('/');
  const key = STD.exports[modName];
  const entry = STD.modules.find(s => s.module === modName);
  if (!entry) return notFound(`No standard library module ${modName}.`);
  if (!key) { page.title = modName; return `<section class="docs-page">${crumbs([['Home', '#/docs'], ['Standard library', '#/docs/std'], [modName, '']])}<header class="docs-type-header"><span class="docs-kind">module</span><h1 class="docs-type-name">${esc(modName)}</h1><p class="docs-summary">${esc(entry.summary)}</p></header><p class="docs-notice">Not in this mock: only std/json and std/http carry exports here. The real site builds every std module the same way.</p></section>`; }
  const exp = EXPORTS[key];
  const ctx = { pkg: null, v: null, exp, key, base: '/docs', label: 'std', summary: entry.summary };
  let inner = segs.join('/');
  if (inner.endsWith('/-/index.md')) { inner = inner.replace(/\/-\/index\.md$/, ''); return twinView('Markdown twin', docsMarkdown(ctx, inner), 'text/markdown', href('/docs/' + inner)); }
  if (inner.endsWith('/-/exports.json')) return twinView(`${modName} exports.json`, JSON.stringify(exp, null, 1), 'application/json', href('/docs/' + modName));
  const html = docsInner(ctx, inner);
  page.json = href('/docs/' + modName + '/-/exports.json');
  return html;
}

// crystaldocs VersionPage without a document: a failed build.
function docsNotBuilt(m, v, explicit) {
  page.title = `${m.module} ${v.tag}`;
  const others = builtVersions(m);
  return `<section class="docs-page">${crumbs([['Home', '#/docs'], ['Documentation', '#/docs/browse'], [m.module, docsHref(m)], [v.tag, '']])}
    <header class="docs-type-header"><span class="docs-kind">package</span><h1 class="docs-type-name">${esc(m.module)}</h1><p class="docs-ancestry">${esc(v.tag)} / published ${fmtDate(v.date)} / <a class="docs-external" href="${esc(m.source)}/tree/${esc(v.tag)}" target="_blank" rel="noopener">repository</a></p>${m.description ? `<p class="docs-summary">${esc(m.description)}</p>` : ''}</header>
    <section class="docs-section build-state"><h2 class="docs-section-heading">Documentation could not be built</h2>
      <div class="build-state-status" role="status"><span class="build-status-badge build-status-failed">${ICON.warn} Failed</span></div>
      <p class="build-state-copy">The documentation build for this version ran and did not produce anything usable. <code>iyi doc --json</code> compiles the module's front end to read its exports, and at ${esc(v.tag)} it does not compile under iyi 0.22.0:</p>
      <pre class="build-state-reason">${esc(v.docs.reason ? v.docs.reason.replace(/^\S+@v\S+ does not compile: ?/, '') || 'The compiler gave no reason.' : 'The compiler gave no reason.')}</pre>
      <p class="build-state-meta">Built once with iyi 0.22.0 on ${esc(SNAPSHOT)}. Reloading will not start another build: a version that does not compile under the current compiler is terminal until a new compiler release.</p>
      <details class="build-state-error"><summary>What the builder reported</summary><pre>${esc(v.docs.reason || '(empty)')}</pre></details>
      <p>${others.length ? `Built versions: ${others.map(x => `<a href="${docsHref(m, x.tag)}">${esc(x.tag)}</a>`).join(', ')}. ` : 'No version of this module has built yet. '}<a href="${href('/docs/' + m.module + '/versions')}">Browse the other versions</a></p>
    </section>${useSection({ pkg: m, v })}</section>`;
}
function docsNoReleases(m) {
  page.title = m.module;
  return `<section class="docs-page"><div class="doc-header"><h1 class="docs-type-name">${esc(m.name)}</h1><p class="text-muted"><code>${esc(m.module)}</code></p>${m.description ? `<p class="docs-summary">${esc(m.description)}</p>` : ''}</div>
    <div class="docs-section" style="margin-top:28px"><h2 class="docs-section-heading">No documentation yet</h2><p class="empty-state" style="text-align:left">${esc(m.name)} has no published releases. Documentation is built from a release, so there is nothing to build yet. Tag one and this page becomes the documentation.</p></div>
    ${useSection({ pkg: m, v: null })}
    <div class="docs-section"><div class="error-actions"><a class="button button--ghost" href="${esc(m.source)}" target="_blank" rel="noopener">View the repository</a><a class="button" href="#/docs/browse">Browse all packages</a></div></div></section>`;
}
function docsVersionNotFound(m, tag) { page.title = 'Version not found'; return `<section class="docs-page"><h1 class="docs-type-name">${esc(m.module)}</h1><p class="docs-summary">${esc(m.name)} has no version ${esc(tag)}.</p><p><a href="${href('/docs/' + m.module + '/versions')}">See the versions it has</a></p></section>`; }
// crystaldocs Docs::ShowPage "Available Versions".
function docsVersions(m) {
  page.title = `${m.module} versions`;
  return `<section class="docs-page">${crumbs([['Home', '#/docs'], ['Documentation', '#/docs/browse'], [m.module, docsHref(m)], ['versions', '']])}<div class="doc-header"><h1 class="docs-type-name">${esc(m.module)}</h1>${m.description ? `<p class="docs-summary">${esc(m.description)}</p>` : ''}
    <div class="shard-stats-block"><span class="stat-item">${ICON.file}<strong>${builtVersions(m).length}</strong> of ${m.versions.length} built</span>${m.versions.length ? `<span class="stat-item">${ICON.clock} Updated ${fmtDate(latest(m).date)}</span>` : ''}</div></div>
    <div class="docs-section" style="margin-top:28px"><h2 class="docs-section-heading">Available Versions</h2>${m.versions.length ? `<ul class="dependency-list">${m.versions.map(v => `<li><a class="dependency-link" href="${docsHref(m, v.tag)}"><strong>${esc(v.tag)}</strong></a><span class="dependency-requirement">${fmtDate(v.date)}</span><span class="badge ${v.docs.status === 'built' ? 'badge-latest' : 'badge-warn'}">${v.docs.status === 'built' ? 'built' : 'did not build'}</span>${v.docs.status === 'built' ? '' : `<span class="version-reason">${esc(shortReason(v.docs.reason))}</span>`}</li>`).join('')}</ul>` : '<p class="empty-state">No documentation versions available yet</p>'}</div></section>`;
}

function docsSearch() {
  const qRaw = (route.query.get('q') || '').trim(); const q = qRaw.toLowerCase();
  page.title = qRaw ? `Search: ${qRaw}` : 'Search documentation';
  if (!q) return `<section class="docs-page"><div class="page-header"><h1>Search documentation</h1><p class="search-results-count">Type in the search box above.</p></div></section>`;
  const mods = MODS.filter(m => (m.module + ' ' + m.description).toLowerCase().includes(q));
  const std = STD.modules.filter(s => (s.module + ' ' + s.summary).toLowerCase().includes(q));
  const names = [];
  const scan = (label, base, exp) => exp.modules.forEach(mod => { mod.types.forEach(t => { if (t.name.toLowerCase().includes(q)) names.push([label, mod.module + '/' + t.name, href(base + '/' + mod.module + '/' + t.name), t.kind]); }); mod.functions.forEach((f, i) => { if (f.name.toLowerCase().includes(q)) names.push([label, mod.module + '.' + f.name, href(base + '/' + mod.module, { anchor: anchorOf(f, i) }), 'function']); }); });
  MODS.forEach(m => { const v = latest(m); const e = docsOf(v); if (e) scan(m.module + ' ' + v.tag, '/docs/' + m.module, e); });
  Object.entries(STD.exports).forEach(([mod, key]) => scan('std', '/docs', EXPORTS[key]));
  const group = (h, items) => `<div class="result-group"><h2>${h} <span class="docs-toc-meta">${items.length}</span></h2>${items.length ? `<ul class="docs-toc">${items.join('')}</ul>` : '<p class="text-muted">None.</p>'}</div>`;
  return `<section class="docs-page"><div class="page-header"><h1>${esc(page.title)}</h1><p class="search-results-count">Searched module paths, the standard library list, and the type and function names in the latest built version of each module.</p></div>
    ${group('Modules', mods.map(m => `<li><a class="docs-toc-link" href="${docsHref(m)}">${esc(m.module)}</a><span class="docs-toc-meta">${esc(m.description)}</span></li>`))}
    ${group('Standard library', std.map(s => `<li>${STD.exports[s.module] ? `<a class="docs-toc-link" href="${href('/docs/' + s.module)}">${esc(s.module)}</a>` : `<span class="docs-toc-link" style="text-decoration:none">${esc(s.module)}</span>`}<span class="docs-toc-meta">${esc(s.summary)}</span></li>`))}
    ${group('Types and functions', names.slice(0, 80).map(([l, n, h, k]) => `<li><a class="docs-toc-link" href="${h}">${esc(n)}</a><span class="docs-toc-meta">${esc(k)} · ${esc(l)}</span></li>`))}${names.length > 80 ? `<p class="text-muted">and ${names.length - 80} more</p>` : ''}</section>`;
}

function docsMarkdown(ctx, inner) {
  const r = resolveInner(ctx.exp, inner); const L = [];
  const fn = f => { L.push('```iyi', f.rendered, '```'); if (f.doc) L.push('', f.doc); L.push(''); };
  if (r.type) { const t = r.type; L.push(`# ${r.typePath.join('::')} (${t.kind})`, '', `Module \`${r.mod.module}\` of ${ctx.label}${ctx.v ? ' ' + ctx.v.tag : ''}.`, '', '## Import', '', ...useMarkdown(ctx.pkg, ctx.v, r.mod.module, ctx.key, typeLine(ctx, r.mod, r.typePath).line)); if (t.doc) L.push(t.doc, ''); (t.members || []).forEach(x => L.push(`- ${x.name} = ${x.value}`)); (t.methods || []).forEach(fn); }
  else if (r.mod) { L.push(`# ${r.mod.module}`, '', `Module of ${ctx.label}${ctx.v ? ' ' + ctx.v.tag : ''}.`, '', '## Import', '', ...useMarkdown(ctx.pkg, ctx.v, r.mod.module, ctx.key)); if (r.mod.types.length) { L.push('## Types', ''); r.mod.types.forEach(t => L.push(`- ${t.name} (${t.kind})${t.doc ? ': ' + firstSentence(t.doc) : ''}`)); L.push(''); } if (r.mod.functions.length) { L.push('## Functions', ''); r.mod.functions.forEach(fn); } if (r.mod.macros.length) { L.push('## Macros', ''); r.mod.macros.forEach(fn); } }
  else { L.push(`# ${ctx.pkg.module} ${ctx.v.tag}`, '', ctx.pkg.description || '', '', `Built with iyi ${ctx.exp.compiler}. Exports as JSON: https://docs.iyi.dev/${ctx.pkg.module}@${ctx.v.tag}/-/exports.json`, '', '## Get and import', '', ...useMarkdown(ctx.pkg, ctx.v, null, ctx.key), '## Modules', ''); const ex = importsOf(ctx.key); ctx.exp.modules.forEach(mod => L.push(`- ${mod.module}: ${mod.types.length} types, ${mod.functions.length} functions; \`${ex.modules[mod.module].shown}\``)); }
  return L.join('\n');
}

// ---------------------------------------------------------------- behaviour
function suggestionsFor(noun, q) {
  q = q.toLowerCase(); if (q.length < 2) return [];
  if (noun === 'docs') {
    const a = MODS.filter(m => m.module.toLowerCase().includes(q)).map(m => ({ label: m.module, detail: m.description, to: docsHref(m) }));
    const b = STD.modules.filter(s => s.module.toLowerCase().includes(q)).map(s => ({ label: s.module, detail: STD.exports[s.module] ? s.summary : 'standard library (not in this mock)', to: STD.exports[s.module] ? href('/docs/' + s.module) : href('/docs/std') }));
    return a.concat(b).slice(0, 8);
  }
  return MODS.filter(m => [m.name, m.module, m.description, m.topics.join(' ')].join(' ').toLowerCase().includes(q)).slice(0, 8).map(m => ({ label: m.name, detail: m.module, to: modHref(m) }));
}
function wireSuggest(form) {
  const input = form.querySelector('input[type=search]'); const box = form.querySelector('[role=listbox]'); const status = form.querySelector('[data-suggest-status]');
  let items = [], active = -1;
  const close = () => { box.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); active = -1; };
  const paint = () => { box.innerHTML = items.map((it, i) => `<li role="option" id="${box.id}-${i}" aria-selected="${i === active}" data-to="${it.to}">${esc(it.label)}<small>${esc(it.detail)}</small></li>`).join(''); if (active >= 0) input.setAttribute('aria-activedescendant', `${box.id}-${active}`); };
  input.addEventListener('input', () => { items = suggestionsFor(form.dataset.suggest, input.value); active = -1; if (!items.length) { close(); status.textContent = input.value.length >= 2 ? 'No suggestions' : ''; return; } paint(); box.hidden = false; input.setAttribute('aria-expanded', 'true'); status.textContent = `${items.length} suggestion${items.length === 1 ? '' : 's'}`; });
  input.addEventListener('keydown', e => { if (box.hidden) return; if (e.key === 'ArrowDown') { active = (active + 1) % items.length; paint(); e.preventDefault(); } else if (e.key === 'ArrowUp') { active = (active - 1 + items.length) % items.length; paint(); e.preventDefault(); } else if (e.key === 'Escape') { close(); } else if (e.key === 'Enter' && active >= 0) { e.preventDefault(); location.hash = items[active].to.slice(1); } });
  input.addEventListener('blur', () => setTimeout(close, 150));
  box.addEventListener('mousedown', e => { const li = e.target.closest('li'); if (li) { e.preventDefault(); location.hash = li.dataset.to.slice(1); } });
}
// The Relic viewer's sandbox has no allow-forms: a form submission is
// blocked before its submit event fires. So no route depends on submitting:
// Enter in a field, the submit button and a select change all call go()
// directly, and the submit event (a plain browser) calls the same thing.
function wire() {
  document.querySelectorAll('form[data-action]').forEach(form => {
    const go = inPlace => {
      const params = {}; new FormData(form).forEach((v, k) => { if (v !== '') params[k] = v; });
      // The packs home filters in place, as it does today; a typed search
      // goes to the search results page, crystalshards' listing.
      if (form.dataset.searchAction && params.q && !inPlace) { location.hash = href(form.dataset.searchAction, { q: params.q, topic: params.topic }).slice(1); return; }
      location.hash = href(form.dataset.action, params).slice(1);
    };
    form.addEventListener('submit', e => { e.preventDefault(); go(false); });
    if (form.dataset.suggest) wireSuggest(form);
    form.querySelectorAll('button[type=submit]').forEach(b => b.addEventListener('click', e => { e.preventDefault(); go(false); }));
    form.querySelectorAll('input:not([type=checkbox])').forEach(i => i.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.defaultPrevented) { e.preventDefault(); go(false); } }));
    form.querySelectorAll('select').forEach(s => s.addEventListener('change', () => go(form.id === 'filters')));
  });
  document.querySelectorAll('[data-nav-select]').forEach(s => s.addEventListener('change', () => { location.hash = s.value.slice(1); }));
  document.querySelectorAll('[data-jump]').forEach(a => a.addEventListener('click', e => { if (route.path === '/') { e.preventDefault(); document.getElementById(a.dataset.jump).scrollIntoView(); } }));
  // iyi.dev masthead: the scheme switch flips data-theme between dark (its
  // default) and light; the menu folds the nav on narrow screens.
  const scheme = document.querySelector('.scheme-toggle');
  if (scheme) scheme.addEventListener('click', () => { const light = document.documentElement.dataset.theme === 'light'; document.documentElement.dataset.theme = light ? 'dark' : 'light'; mockbar(); });
  const menu = document.querySelector('.menu-toggle'); const mast = document.querySelector('.masthead');
  if (menu && mast) menu.addEventListener('click', () => { const open = mast.dataset.open !== 'true'; mast.dataset.open = String(open); menu.setAttribute('aria-expanded', String(open)); });
  const filter = document.querySelector('[data-docs-filter]');
  document.querySelectorAll('.docs-nav-toggle').forEach(b => b.addEventListener('click', () => { const open = b.getAttribute('aria-expanded') !== 'true'; b.setAttribute('aria-expanded', String(open)); document.getElementById(b.getAttribute('aria-controls')).hidden = !open; }));
  if (filter) filter.addEventListener('input', () => {
    const q = filter.value.trim().toLowerCase(); let shown = 0;
    document.querySelectorAll('[data-docs-nav-tree] .docs-nav-item').forEach(li => { const hit = !q || li.dataset.name.includes(q) || [...li.querySelectorAll('.docs-nav-item')].some(c => c.dataset.name.includes(q)); li.hidden = !hit; if (hit) shown++; if (q && hit) { const b = li.querySelector(':scope > .docs-nav-row > .docs-nav-toggle'); if (b) { b.setAttribute('aria-expanded', 'true'); document.getElementById(b.getAttribute('aria-controls')).hidden = false; } } });
    document.querySelector('[data-docs-filter-status]').textContent = q ? `${shown} matching` : '';
  });
  const copy = document.querySelector('[data-copy]');
  if (copy) copy.addEventListener('click', () => { navigator.clipboard && navigator.clipboard.writeText(document.getElementById('twin-text').textContent).then(() => { copy.textContent = 'Copied'; }, () => { copy.textContent = 'Copy failed'; }); });
}
document.addEventListener('click', e => { const b = e.target.closest('[data-theme-set]'); if (!b) return; const t = b.dataset.themeSet; if (t === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t; mockbar(); });
// Copy for every get, require and import line. The Clipboard API can be
// refused (the Relic viewer's frame does not grant clipboard-write), so a
// selected textarea and execCommand('copy') back it up.
function copyText(text) {
  const fallback = () => { const t = document.createElement('textarea'); t.value = text; t.setAttribute('readonly', ''); t.style.cssText = 'position:fixed;top:0;left:0;opacity:0'; document.body.appendChild(t); t.select(); let ok = false; try { ok = document.execCommand('copy'); } catch (e) { ok = false; } t.remove(); return ok; };
  return navigator.clipboard && window.isSecureContext ? navigator.clipboard.writeText(text).then(() => true, fallback) : Promise.resolve(fallback());
}
document.addEventListener('click', e => {
  const b = e.target.closest('[data-copy-text]'); if (!b) return;
  copyText(b.dataset.copyText).then(ok => { b.textContent = ok ? 'Copied' : 'Select and copy'; if (!ok) { const r = document.createRange(); r.selectNodeContents(b.previousElementSibling); const s = getSelection(); s.removeAllRanges(); s.addRange(r); } setTimeout(() => { b.textContent = 'Copy'; }, 1600); });
});
document.addEventListener('keydown', e => { if (e.key === '/' && !e.ctrlKey && !e.metaKey && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) { const s = document.querySelector('#search') || document.querySelector('.search-input'); if (s) { e.preventDefault(); s.focus(); } } });
document.addEventListener('click', e => { const d = document.querySelector('details.version-picker[open]'); if (d && !d.contains(e.target)) d.open = false; });
// The Relic viewer's shim cancels link clicks inside the sandbox, so the
// mock routes its own #/ links, in the capture phase, before the shim sees
// them. The skip link moves focus to main without changing the route.
window.addEventListener('click', e => {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const a = e.target.closest('a[href^="#"]'); if (!a) return;
  e.preventDefault();
  if (a.hasAttribute('data-skip')) { document.getElementById('main').focus(); return; }
  const h = a.getAttribute('href').slice(1);
  if (h === location.hash.slice(1)) render(); else location.hash = h;
}, true);
// A region that scrolls sideways must take keyboard focus (WCAG 2.1.1), so
// code and tables that overflow at this width get a tab stop, and lose it
// again when they fit.
function markScrollables() {
  document.querySelectorAll('main pre, main .code-block, main .table-wrap').forEach(el => {
    if (el.closest('.code-block') && el.tagName === 'PRE') return;
    if (el.scrollWidth > el.clientWidth + 1) { el.setAttribute('tabindex', '0'); el.dataset.scroll = ''; }
    else if ('scroll' in el.dataset) { el.removeAttribute('tabindex'); delete el.dataset.scroll; }
  });
}
window.addEventListener('resize', markScrollables);
window.addEventListener('hashchange', render);
render();
