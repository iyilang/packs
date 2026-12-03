# What is copied, page by page

Sources: crystalshards/monorepo at `f5c7a1de` (`apps/crystalshards/src/pages`, `apps/crystaldocs/src/pages`, both `public/css/app.css`), and the live crystalshards.org and crystaldocs.org on 2026-12-01 (screenshots taken in an isolated headless browser).

Page → sections → components → interactions. "Same" means the section exists in the mock in the same order with the same component.

## crystalshards.org

| Page | Sections, in order | Components | Interactions | In the mock |
|---|---|---|---|---|
| Masthead (every page) | logo, search, Browse / Stats / Documentation / API | `Header`, `SearchBar` (compact) | typeahead (`search_suggest.js`: listbox, arrows, Enter, Escape, live status), `/` focuses search | Same on packs, with Packages / Browse / Documentation / Standard library reference |
| Home (`Home::IndexPage`) | intro + stats, recipes, Most starred, Recently updated, Bits strip | `ShardCard`, recipe cards | links | Not copied: Jason keeps the current packs home. Std rows and seeded categories removed; topics replace categories |
| Search (`Shards::IndexPage`) | title + "Found N shards matching q", filters row, list, pagination, empty state | `ShardCard` list, filter selects, Has Documentation checkbox, Apply / Clear Filters | GET form, pagination links | Same at `#/search`; Topic select added; "Most Popular" sort dropped (no measure) |
| Shard card | name, version badge, repository identity, description, stars, dependents, Docs link, license | `ShardCard` | links | Same, plus topic chips |
| Shard page (`Shards::ShowPage`) | header: title + version picker, identity, description, stats (stars, dependents, license) | `VersionSelector` (`details` with links, latest badge, not-indexed badge, date) | picker opens, each version is its own URL, current row is not a link | Same; "no iyi.mod" replaces "not indexed" |
| ↳ main | notices (no tags, not indexed, unreachable, yanked), Installation (manifest snippet + "Then run:" command), shard.yml facts, Dependencies (runtime / development), README (older-version note) | `shard-notice`, `code-block`, `manifest-facts`, `dependency-list` | — | Same order: notices, Installation (`iyi get` then the iyi.mod line it writes), iyi.mod, Dependencies ("Requires"), README with the same older-version note |
| ↳ sidebar | Documentation (lead, "Read the API docs"), Links, This release (version, tagged, commit, Crystal, indexed), Dependents (named, "and N more"), Repository, Metadata (created, updated, synced, versions) | `sidebar-section`, `meta-facts`, `link-list` | — | Same order; This release adds API docs status; Metadata adds the packs facts (forks, watchers, issues, contributors, topics); Links adds the Markdown and JSON twins |

## crystaldocs.org

| Page | Sections, in order | Components | Interactions | In the mock |
|---|---|---|---|---|
| Masthead (`Components::Header`) | logo, "Search documentation…", Browse Docs / CrystalShards / About | `SearchBar` (compact) | typeahead | Same structure and CSS: one bar, a grid of brand / search / menu with the field on the centre line (`minmax(0,32rem)`), full bleed beside the docs rail; below 48rem brand and menu share a row and search takes the next. Menu: Browse docs / Standard library / Packages, plus iyi.dev's scheme switch. The outer tracks never shrink below their content, so the switch never wraps to a row of its own. iyi.dev's section links (Why iyi … GitHub) live in the colophon |
| Docs layout (`main.container:has(.docs-shell)`, "left rail") | 18rem rail at the viewport's left edge, reading column the rest | grid `18rem minmax(0,1fr)`; rail box stretched to the row; sticky inner box `top:0; max-height:100vh; overflow-y:auto` | rail scrolls inside itself | Same, in iyi.dev tokens. At 64rem and below the rail becomes a band above the content and the tree scrolls in 17rem (13rem at 40rem). Long names wrap inside their row, never widening the rail or the page. Checked by `layout-check.js` |
| Home | intro + stats (packages, built versions), recipes (pin a version, link a type, publish), Recently Updated, Popular Packages | `DocCard` | — | Same; stats are modules, built versions of tagged versions, std modules; Popular Packages dropped (no views); Standard library section added |
| Version page (`Docs::VersionPage`) | breadcrumb, kind badge "package", name, "version / published date / repository", summary, README, API (top-level types) | `Breadcrumb`, `DocsSidebarNav` | sidebar version `select` (Documented / not built groups), type filter with live status, type tree | Same; API lists in-package modules (iyi exports are grouped by module) |
| Sidebar (`DocsSidebarNav`) | package heading link, Version select, Filter types, Types tree | tree of `details` | filter narrows tree and opens branches | Same, with crystaldocs' spacing, cut-box disclosure mark and short names only (the kind is the link's title and the type page's badge); rows are a toggle button beside the link (a link inside `summary` fails axe nested-interactive) |
| Type page (`Docs::TypePage`) | kind, name, ancestry, doc, Constants, Constructors, Class methods, Instance methods, Macros, Nested types; each member: signature with linked types, doc, Source link | `docs-member` | anchors per method | Same headings where data exists; Members for enums; "implements" and "alias of" in the ancestry line; Source links the module file at the tag |
| Build failed / queued | "Documentation could not be built", status badge, copy, last attempt, "What the builder reported", Browse the other versions | `build-state` | auto refresh while queued | Same for failed (real `iyi doc` reason); no queued state in the mock |
| No releases (`NoReleasesPage`) | name, slug, "No documentation yet", explanation, View the repository / Browse all packages | — | — | Same copy, iyi words |
| Package versions (`Docs::ShowPage`) | name, stats, Available Versions list with dates | `version-list` | — | Same, with built / did-not-build per version |
