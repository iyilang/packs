#!/usr/bin/env python3
"""Builds mockup.html: one self-contained file, no network requests.

Inputs, all in this directory or the repository:
  ../../../public/style.css, ../../../public/logo.svg   packs as it is today
  src/mock.css, src/app.js                             the mock
  data/catalog.json                                    catalog snapshot
  data/exports/*.json                                  `iyi doc --json` output

The data is gzipped and base64-encoded into the page and inflated with the
browser's DecompressionStream, which keeps the file under 3 MB.

    python3 build.py   # writes mockup.html next to this file
"""
import base64, gzip, json, pathlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]

catalog = json.loads((HERE / "data/catalog.json").read_text())
exports = {p.stem: json.loads(p.read_text()) for p in sorted((HERE / "data/exports").glob("*.json"))}
payload = json.dumps({"catalog": catalog, "exports": exports}, separators=(",", ":")).encode()
packed = base64.b64encode(gzip.compress(payload, 9, mtime=0)).decode()

style = (ROOT / "public/style.css").read_text()
mock_css = (HERE / "src/mock.css").read_text()
logo = (ROOT / "public/logo.svg").read_text().strip()
app = (HERE / "src/app.js").read_text()

html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="robots" content="noindex">
<title>iyipacks</title>
<style>{style}
{mock_css}</style>
</head>
<body>
<a class="skip-link" href="#main" onclick="event.preventDefault();document.getElementById('main').focus()">Skip to content</a>
<div class="mockbar" id="mockbar" role="region" aria-label="Mock controls"></div>
<div class="shell">
<header id="site-header"></header>
<main id="main" tabindex="-1"><p style="padding:60px 0">Loading the catalog snapshot…</p></main>
<div id="site-footer"></div>
</div>
<script id="payload" type="application/octet-stream">{packed}</script>
<script>
window.LOGO_SVG = {json.dumps(logo)};
(async () => {{
  const b64 = document.getElementById('payload').textContent.trim();
  const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
  const text = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
  window.DATA = JSON.parse(text);
  const s = document.createElement('script');
  s.textContent = {json.dumps(app)};
  document.body.appendChild(s);
}})();
</script>
</body>
</html>
"""
out = HERE / "mockup.html"
out.write_text(html)
print(f"{out}: {len(html.encode()):,} bytes; payload {len(payload):,} bytes raw, {len(packed):,} base64")
