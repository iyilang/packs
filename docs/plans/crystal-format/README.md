# packs.iyi.dev and docs.iyi.dev in the Crystal Shards / Crystal Docs format

`mockup.html` is one self-contained file: open it in a browser. It makes no network requests. The yellow bar at the top is mock-only: it switches between the two sites, shows the URL each page would have, links each page's Markdown and JSON twins, and sets light, dark or automatic theme.

- packs.iyi.dev keeps the current packs home and look. The module page, search results and version picker follow crystalshards.org.
- docs.iyi.dev follows crystaldocs.org and serves the standard library and every module's API reference.
- The standard library is not a pack, so it is not on packs.iyi.dev at all.

`INVENTORY.md` lists what is copied from where, page by page.

## Routes

| Mock route | Real URL |
|---|---|
| `#/` | `packs.iyi.dev/` |
| `#/search?q=…&sort=…&license=…&min_stars=…&topic=…&has_docs=true&page=N` | `packs.iyi.dev/search?…` |
| `#/<module path>` and `#/<module path>@<version>` | `packs.iyi.dev/<module path>[@<version>]` |
| `#/<module path>/-/index.md`, `/-/module.json` | Markdown and JSON twins of the module page |
| `#/packages/<slug>` | 301 to `/<module path>` |
| `#/docs` | `docs.iyi.dev/` |
| `#/docs/std`, `#/docs/std/<module>[/<Type>]` | `docs.iyi.dev/std/<module>[/<Type>]` |
| `#/docs/<module path>[@<version>][/<in-package module>[/<Type>]]` | `docs.iyi.dev/<module path>[@<version>][/…]` |
| `…/-/exports.json`, `…/-/index.md` | the `iyi doc --json` exports and the page's Markdown twin |
| `#/docs/<module path>/versions` | every version with its build result |

## Data

All of it is real and was gathered on 2026-12-01:

- `data/catalog.json`: the 21 community modules from <https://iyi-packs.web.app/packages.json> (the 43 standard library rows dropped), their GitHub tags and dates (GitHub GraphQL), the `iyi.mod` at every tag (`git archive`), the README HTML packs already renders (scraped from packs.iyi.dev), and the result of `iyi doc --json` at every tag.
- `data/exports/*.json`: `iyi doc --json` output from the iyi 0.22.0 darwin-arm64 release (checked against its `SHA256SUMS`), deduplicated by content. Private and protected entries and instance-variable `fields` are removed to keep the file small.
- Standard library: `iyi doc --json` reads only a directory with an `iyi.mod`, so `std/json` and `std/http` were each copied into a scratch package with `module std/json` changed to `module json`. The one-line summaries of the 121 std modules are the first sentence of the comment at the top of each source file.
- Topics are the repository's own GitHub topics, as the catalog importer already stores them, minus `iyi` itself. A module with none is Uncategorized.

`python3 build.py` rebuilds `mockup.html` from `../../../public/style.css`, `../../../public/logo.svg`, `src/` and `data/`.
