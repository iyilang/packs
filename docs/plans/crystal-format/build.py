#!/usr/bin/env python3
"""Builds mockup.html: one self-contained file, no network requests.

Inputs, all in this directory or the repository:
  ../../../public/style.css, ../../../public/logo.svg   packs as it is today
  src/mock.css, src/app.js                             the mock
  data/catalog.json                                    catalog snapshot
  data/exports/*.json                                  `iyi doc --json` output
  data/import-check.json                               imports.py run against iyi

Every `iyi get`, `require` and `import` line comes from imports.derive(),
computed from the module path and the exports, never typed into the page.

The data is gzipped and base64-encoded into the page and inflated with the
browser's DecompressionStream, which keeps the file under 3 MB.

The page carries exactly one executable script, written into the document,
and no inline event handlers. A sandbox that allows only the page's own
scripts (the Relic viewer serves author HTML under a CSP that admits its
scripts and blob: URLs, never a script built at runtime with textContent or
an onclick attribute) runs it the same as a browser opening the file.

    python3 build.py   # writes mockup.html next to this file
"""
import base64, gzip, json, pathlib, re, sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BRAND = HERE / "brand/iyi-dev"

catalog = json.loads((HERE / "data/catalog.json").read_text())
exports = {p.stem: json.loads(p.read_text()) for p in sorted((HERE / "data/exports").glob("*.json"))}
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import imports
derived = imports.derive(catalog, exports)
derived["check"] = json.loads((HERE / "data/import-check.json").read_text())
payload = json.dumps({"catalog": catalog, "exports": exports, "imports": derived}, separators=(",", ":")).encode()
packed = base64.b64encode(gzip.compress(payload, 9, mtime=0)).decode()

def data_uri(path, mime):
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"

# packs.iyi.dev: the live public/style.css, unmodified, then the additions.
packs_css = (ROOT / "public/style.css").read_text() + "\n" + (HERE / "src/packs.css").read_text()
# docs.iyi.dev: iyi.dev's own Page.css, unmodified, then the docs layout.
docs_css = (BRAND / "page.css").read_text() + "\n" + (HERE / "src/docs.css").read_text()
# iyi.dev's faces, inlined: the Relic sandbox allows fonts only as data: URIs.
fonts_css = re.sub(r"url\((fonts/[^)]+)\)", lambda m: f"url({data_uri(BRAND / m.group(1), 'font/woff2')})", (BRAND / "fonts.css").read_text())
mock_css = (HERE / "src/mock.css").read_text()
logo = (ROOT / "public/logo.svg").read_text().strip()
brand = {
    "mascot28": data_uri(BRAND / "mascot-28.webp", "image/webp"),
    "mascot28x2": data_uri(BRAND / "mascot-28@2x.webp", "image/webp"),
    "mascot40": data_uri(BRAND / "mascot-40.webp", "image/webp"),
    "mascot40x2": data_uri(BRAND / "mascot-40@2x.webp", "image/webp"),
}
app = (HERE / "src/app.js").read_text()

html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="robots" content="noindex">
<title>iyipacks</title>
<style id="css-fonts">{fonts_css}</style>
<style id="css-mock">{mock_css}</style>
<style id="css-packs">{packs_css}</style>
<style id="css-docs" media="not all">{docs_css}</style>
</head>
<body>
<div class="mockbar" id="mockbar" role="region" aria-label="Mock controls"></div>
<div id="site"><main id="main" tabindex="-1"><p style="padding:60px 24px">Loading the catalog snapshot…</p></main></div>
<script id="payload" type="application/octet-stream">{packed}</script>
<script>
(async () => {{
  try {{
    window.LOGO_SVG = {json.dumps(logo)};
    window.BRAND = {json.dumps(brand)};
    const b64 = document.getElementById('payload').textContent.trim();
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const text = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).text();
    window.DATA = JSON.parse(text);
  }} catch (e) {{
    document.getElementById('main').textContent = 'The catalog snapshot could not be read: ' + e.message;
    throw e;
  }}
{app}
}})();
</script>
</body>
</html>
"""
out = HERE / "mockup.html"
out.write_text(html)
print(f"{out}: {len(html.encode()):,} bytes; payload {len(payload):,} bytes raw, {len(packed):,} base64")
