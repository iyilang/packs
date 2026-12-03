// Layout assertions for the docs.iyi.dev half of mockup.html.
//
// Evaluate this file in the mock's own frame (a browser console, or CDP's
// Runtime.evaluate) at each viewport width you want checked; it visits every
// docs route the mock can draw, in dark and light, and returns the failures.
// The width is the driver's job: a page cannot resize its own viewport.
//
//   const failures = await (<this file's text>)({ themes: ['dark', 'light'] });
//
// Each route must hold, at the current width:
//   page       the document is no wider than the viewport
//   edge       no visible element ends past the viewport's right edge
//              (an element clipped by a scroll box that itself fits is fine)
//   search     the search form sits wholly inside the header and the viewport
//   centre     at 1152px and wider: the header is one row (brand, search and
//              menu share a centre line, the menu does not wrap) and the
//              search form's centre is within 2px of the header container's
//              centre, on rail pages and others alike
//   rail       on a page with the docs rail: above 64rem the rail's sticky box
//              scrolls vertically inside itself, is no taller than the
//              viewport and never scrolls sideways; at 64rem and below the
//              type tree scrolls inside its own fixed height; every rail row
//              ends inside the rail, and no name spills out of its row
// and, once per run, no rule in the docs sheets uses 100vw or sets a width,
// basis or horizontal offset in vw (vw includes a classic scrollbar, so such
// a box overflows only where the OS draws one; vw in padding is allowed)
// opts.routes replaces the derived list: a driver evaluating in an isolated
// world (CDP tooling often does) sees the DOM but not the page's DATA, so it
// takes the list from a main-world run with opts.list: true.
async (opts = {}) => {
  const themes = opts.themes || ['dark', 'light'];
  let routes = opts.routes;
  if (!routes) {
    const D = window.DATA;
    routes = ['#/docs', '#/docs/browse', '#/docs/std', '#/docs/search?q=db', '#/docs/search?q=zzzz'];
    D.catalog.modules.forEach(m => {
      routes.push('#/docs/' + m.module, '#/docs/' + m.module + '/versions');
      m.versions.forEach(v => {
        routes.push('#/docs/' + m.module + '@' + v.tag);
        const e = v.docs.exports && D.exports[v.docs.exports];
        if (!e) return;
        e.modules.forEach(mod => {
          routes.push('#/docs/' + m.module + '@' + v.tag + '/' + mod.module);
          const walk = (t, path) => { routes.push('#/docs/' + m.module + '@' + v.tag + '/' + path); (Array.isArray(t.types) ? t.types : []).forEach(k => walk(k, path + '/' + k.name)); };
          mod.types.forEach(t => walk(t, mod.module + '/' + t.name));
        });
      });
    });
    D.catalog.std.modules.forEach(s => routes.push('#/docs/' + s.module));
    Object.entries(D.catalog.std.exports).forEach(([mod, key]) => D.exports[key].modules.forEach(m => m.types.forEach(t => routes.push('#/docs/' + mod + '/' + t.name))));
  }
  if (opts.list) return [...new Set(routes)];
  // opts.from / opts.to check a slice, so a driver with a time limit can page.
  const unique = [...new Set(routes)].slice(opts.from || 0, opts.to ?? Infinity);
  const total = new Set(routes).size;

  const settle = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const box = e => e.getBoundingClientRect();
  const fits = e => { const cw = document.documentElement.clientWidth; for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) { if (/(hidden|auto|scroll|clip)/.test(getComputedStyle(p).overflowX) && box(p).right <= cw + 0.5) return true; } return false; };
  const name = e => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className.trim() ? '.' + e.className.trim().split(/\s+/).join('.') : '');
  const failures = [];
  let checked = 0;
  // vw counts the classic scrollbar, so a box sized in vw is wider than the
  // page wherever the OS draws one.
  for (const id of ['css-docs', 'css-fonts', 'css-mock']) {
    const el = document.getElementById(id);
    const hits = el ? (el.textContent.match(/[^{}]*\{[^{}]*(?:\b100vw\b|(?:^|[;{])\s*(?:min-|max-)?(?:width|inline-size|flex-basis|left|right|inset)\s*:[^;}]*\d(?:\.\d+)?vw\b)[^{}]*\}/g) || []) : [];
    hits.forEach(rule => failures.push({ width: innerWidth, theme: '-', route: '-', kind: 'vw', detail: `#${id}: ${rule.trim().slice(0, 140)}` }));
  }
  for (const theme of themes) {
    document.documentElement.dataset.theme = theme;
    for (const h of unique) {
      // The mock renders on hashchange; wait for it, then for a painted frame.
      // A hash the browser normalises to the current one fires no event, so
      // the wait is bounded.
      if (location.hash !== h) await new Promise(r => { const t = setTimeout(r, 400); addEventListener('hashchange', () => { clearTimeout(t); setTimeout(r, 0); }, { once: true }); location.hash = h.slice(1); });
      await settle();
      // Every branch of the rail open, so every row is laid out and checked.
      const closed = document.querySelectorAll('.docs-sidebar .docs-nav-toggle[aria-expanded=false]');
      if (closed.length) { closed.forEach(b => b.click()); await settle(); }
      checked++;
      const fail = (kind, detail) => failures.push({ width: innerWidth, theme, route: h, kind, detail });
      const de = document.documentElement, cw = de.clientWidth, vh = de.clientHeight;
      if (de.scrollWidth > cw) fail('page', `scrollWidth ${de.scrollWidth} > clientWidth ${cw}`);
      const site = document.getElementById('site');
      const past = [...site.querySelectorAll('*')].filter(e => { const b = box(e); return b.width && b.right > cw + 0.5 && !e.closest('.visually-hidden,[hidden]') && !fits(e); });
      past.filter(e => !past.some(o => o !== e && e.contains(o))).slice(0, 3).forEach(e => fail('edge', `${name(e)} ends at ${Math.round(box(e).right)} > ${cw}`));
      const form = document.querySelector('.site-header .search-form'), header = document.querySelector('.site-header');
      if (!form || !header) fail('search', 'no search form in the header');
      else { const f = box(form), hb = box(header); if (f.left < hb.left - 0.5 || f.right > hb.right + 0.5 || f.top < hb.top - 0.5 || f.bottom > hb.bottom + 0.5 || f.right > cw + 0.5 || f.left < -0.5) fail('search', `form ${Math.round(f.left)}-${Math.round(f.right)}×${Math.round(f.top)}-${Math.round(f.bottom)} outside header ${Math.round(hb.left)}-${Math.round(hb.right)}×${Math.round(hb.top)}-${Math.round(hb.bottom)}`); }
      if (form && header && innerWidth >= 1152) {
        const nav = header.querySelector('.navbar'), ns = getComputedStyle(nav), nb = box(nav);
        const mid = (nb.left + parseFloat(ns.paddingLeft) + nb.right - parseFloat(ns.paddingRight)) / 2;
        const f = box(form), fmid = (f.left + f.right) / 2;
        if (Math.abs(fmid - mid) > 2) fail('centre', `search centre ${fmid.toFixed(1)} is ${(fmid - mid).toFixed(1)}px from the header container's ${mid.toFixed(1)}`);
        const cy = e => { const b = box(e); return (b.top + b.bottom) / 2; };
        const parts = [header.querySelector('.navbar-brand'), form, ...header.querySelectorAll('.navbar-menu > *')].filter(Boolean);
        const ys = parts.map(cy), spread = Math.max(...ys) - Math.min(...ys);
        if (spread > 4) fail('centre', `header is not one row: centre lines spread ${spread.toFixed(1)}px across ${parts.map(name).join(', ')}`);
      }
      const rail = document.querySelector('.docs-sidebar');
      if (rail) {
        const inner = rail.querySelector('.docs-sidebar-inner'), tree = rail.querySelector('.docs-nav-tree');
        const wide = innerWidth > 1024;
        const cs = getComputedStyle(inner);
        if (inner.scrollWidth > inner.clientWidth) fail('rail', `rail scrolls sideways: ${inner.scrollWidth} > ${inner.clientWidth}`);
        if (wide) {
          if (cs.position !== 'sticky' || cs.overflowY !== 'auto') fail('rail', `rail box is ${cs.position}/${cs.overflowY}, not sticky/auto`);
          if (inner.clientHeight > vh + 0.5) fail('rail', `rail box ${inner.clientHeight}px is taller than the ${vh}px viewport`);
        } else if (tree) {
          const ts = getComputedStyle(tree);
          if (ts.overflowY !== 'auto' || tree.clientHeight > parseFloat(ts.maxHeight) + 0.5) fail('rail', `tree is ${ts.overflowY}, ${tree.clientHeight}px against max ${ts.maxHeight}`);
          if (tree.scrollWidth > tree.clientWidth) fail('rail', `tree scrolls sideways: ${tree.scrollWidth} > ${tree.clientWidth}`);
        }
        const rr = box(rail).right;
        const row = [...rail.querySelectorAll('.docs-nav-link, .docs-nav-heading, .docs-nav-filter, .docs-nav-version-select')].find(e => e.getClientRects().length && box(e).right > rr + 0.5);
        if (row) fail('rail', `${name(row)} "${row.textContent.trim().slice(0, 40)}" ends at ${Math.round(box(row).right)} past the rail's ${Math.round(rr)}`);
        // A name wraps inside its own row: text spilling past it, even into
        // the rail's padding, is the overflow this guards against.
        const spill = [...rail.querySelectorAll('.docs-nav-name, .docs-nav-heading')].find(e => e.getClientRects().length && e.scrollWidth > e.clientWidth + 1);
        if (spill) fail('rail', `"${spill.textContent.trim().slice(0, 40)}" is ${spill.scrollWidth}px in a ${spill.clientWidth}px row`);
      }
    }
  }
  return { width: innerWidth, routes: total, from: opts.from || 0, slice: unique.length, checked, failures };
}
