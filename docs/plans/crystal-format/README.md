# packs.iyi.dev and docs.iyi.dev in the Crystal Shards / Crystal Docs format

`mockup.html` is one self-contained file: open it in a browser. It makes no network requests. The yellow bar at the top is mock-only: it switches between the two sites, shows the URL each page would have, links each page's Markdown and JSON twins, and sets light, dark or automatic theme.

- packs.iyi.dev is drawn with the live packs `public/style.css`, unmodified, and the live packs header, home and footer (`src/views/layout.eiy`, `listing.eiy`). The module page, search results and version picker follow crystalshards.org, built from packs' own components (`.detail`, `.stats`, `.metadata`, `.filters`, `.package`); `src/packs.css` adds only what those need.
- docs.iyi.dev is an iyi.dev-family site: iyi.dev's own `Page.css` (`brand/iyi-dev/page.css`, as iyi.dev serves it from iyilang/website `45d9fb7`), its Mona Sans and JetBrains Mono faces, its wordmark, scheme switch, colophon and heart mascot, dark by default with its light scheme. The header, the rail and the breakpoints are crystaldocs.org's (crystalshards/monorepo `f5c7a1de`, `apps/crystaldocs`), measured against the live site; `src/docs.css` uses only iyi.dev tokens.
- Only the active site's stylesheet applies, so neither site borrows the other's rules.
- The standard library is not a pack, so it is not on packs.iyi.dev at all.

It runs as a Relic: the page carries one executable script and no inline event handlers or runtime-built scripts, so it runs under the Relic viewer's sandbox CSP (`script-src` with hashes and `blob:`, `font-src data:`), and the fonts and mascot are inlined as `data:` URIs.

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
- `data/import-check.json`: `python3 imports.py <path to iyi>` run against the same iyi 0.22.0. For every version it makes a scratch consumer (`iyi init`, `iyi get PATH@TAG --as ALIAS`), records what `iyi get` wrote or why it refused, and runs `iyi check` on a file holding each import line the page shows.

## Get and import lines

Every module page (packs Installation; docs package, in-package module and std module pages; the failed-build and no-release pages) shows how to fetch it and the exact import line, each with Copy, and type pages show the one line that brings the type in. None of it is typed into the page: `imports.py derive()` computes it from the module path and the `iyi doc --json` exports, and the page shows the `iyi check` result beside each line.

The rule, read from SPEC.md ("A short name for a requirement", R-2b), `iyi get --help` and iyi 0.22.0 itself:

- The path `iyi get` takes is the tag's iyi.mod `module` line. It refuses capitals (`github.com/Tuntii/kilim` "is not a module path") and a path the iyi.mod disagrees with (`github.com/canermastan/itui` "says it is github.com/canermastan/iyi-tui").
- `--as` is one lower-case word other than `std` (`iyi-web` and `Web` are refused). The page derives it from the path's last segment, a `/vN` suffix dropped and `-` written `_`: `db`, `iyi_web`, `ccharts`.
- `iyi get PATH --as ALIAS` writes `require PATH TAG as ALIAS`.
- A module the exports name M is `import ALIAS/M`. The bare `import ALIAS` is the file named after the path's last segment: `import db` and `import db/db` are the same module; iyi-web has no `iyi-web.iyi`, so `import iyi_web` fails and its modules are `import iyi_web/iyi_web/dsl`.
- `::{…}` takes exported types, functions and macros. Namespaces (the exports' `module` and `lib` entries, which carry no visibility) cannot be selected, and neither can a setter (`connection_url=` fails to parse in braces). `::*` takes every name. The page lists the names when there are 8 or fewer and shows `::*` otherwise, with the full list a click away.
- std is `import std/<module>::{…}` with nothing to get.

For the real generator, `iyi doc --json` already carries what this needs: `package` (the path) and each module's name, its types with `kind` and `visibility`, its functions and macros. It does not carry whether a module imports cleanly, whether the package has a root file, or what a version that did not build contains, so the builder has to run `iyi check` on each line itself and list the checkout's files for a version with no doc build.

`layout-check.js` holds the docs layout to its rules on every docs route (1,352 of them): no page wider than the viewport, no element past its right edge, search inside the header and, at 1152px and wider, on the header's centre line in a one-row header, the rail scrolling inside itself and its names wrapping inside their rows, and no layout box sized in `vw`. Evaluate it in the mock's frame at each width; its header says how. `node layout-run.mjs` runs it in headless Chromium and WebKit (Playwright) at 1920 down to 320 in both themes.

`python3 build.py` rebuilds `mockup.html` from `../../../public/style.css`, `../../../public/logo.svg`, `src/`, `data/` and `imports.py`.
