# iyipacks

[![Net CI time saved in this repository over the last 30 days](https://metrics.stoop.build/b/yle37qljx6aew7zbjoqp3q2iht.svg)](https://metrics.stoop.build/r/yle37qljx6aew7zbjoqp3q2iht)

The website is available at [https://packs.iyi.dev](https://packs.iyi.dev).

A package directory written in iyi, inspired by the
[Ruby Toolbox](https://www.ruby-toolbox.com/). One iyi program serves it:
[iyi-web](https://github.com/sdogruyol/iyi-web) answers the requests and
renders the pages, and the catalog lives in PostgreSQL, read through
[iyi-db](https://github.com/iyilang/db) and
[iyi-pg](https://github.com/iyilang/pg). Its schema and the
hand-written part of the catalog are
[miyrate](https://github.com/iyilang/miyrate) migrations.

This is a rewrite of the static site generator that served packs.iyi.dev
before: the same pages, data and import rules, with search, filtering and
sorting done by the server.

## Getting started

Requirements: **iyi 0.22.0 or later**, `make`, and PostgreSQL 16.

From the project root:

```sh
export DATABASE_URL='postgres://postgres:password@localhost:5432/packs?sslmode=disable'
make migrate     # applies the catalog schema
make update      # fills the catalog with the iyi modules on GitHub
make serve       # http://localhost:3000
```

Create the PostgreSQL database before running migrations. Migrations add the
categories and standard library; `make update` adds the modules on GitHub.
The server checks the schema version and never applies migrations.

`PACKS_PORT` sets the port the site listens on: `PACKS_PORT=8080 make serve`.
`-p` on the command line comes before it, and iyi-web's `PORT` after it.
`PACKS_URL` is the address the site is served at, `https://packs.iyi.dev`
unless set; canonical links, the sitemap and link previews use it.
`DATABASE_URL` is required and names the catalog. `IYI_WEB_ENV=production`
hides error details from visitors.
`PACKS_DOCS_DIR` points to the API docs the site serves itself, defaulting
to `./data/docs`.
It contains `packages.txt`, then each package's `@v/list` and versioned
`.json` exports or `.error.txt` build failures. Without that data the
directory behaves as before.

## Standard library documentation

`make build-docs IYI=/path/to/iyi` builds the renderer, import-line generator,
publisher and store reader. On a cold compiler cache, the build uses Git over
HTTPS to fetch the module graph pinned by `iyi.mod` and `iyi.sum`. It includes
iyi-web and the db, miyrate and pg repositories. Keep the same
`IYI_CACHE_DIR` for the subsequent bake. Installing the C toolchain and
downloading the iyi release archive also require network access.

Build the image with network access for those prerequisites, then run the
standard-library bake in a `RUN --network=none` layer:

```sh
IYI=/opt/iyi/bin/iyi DOCS_DIR=/app/docs-store \
  DOCS_CATALOG_SOURCE=std-only scripts/docs_std_store.sh
```

`DOCS_DIR` must be empty or absent. The script derives the standard library,
version and target from that compiler, validates the published store, and
prints its generation, sizes, module counts, import checks and step timings.
It documents only the compiler's standard library; it does not build
documentation for community packages. Serve the result from the project root
with `DOCS_DIR=/app/docs-store IYI_WEB_ENV=production bin/docs`.

The standard library index groups the modules:
`scripts/docs_std_categories.json` names each group, says in one sentence what
it holds and lists its modules. A module's line in the index is the first
sentence of its own doc comment; the file's `summaries` give one only to a
module whose doc comment has none. The bake refuses a store in which a module
of that compiler's standard library is in no group or in two, a group names a
module the compiler does not ship, a module has no summary, or a curated
summary would hide a doc comment's, and it names every such module at once. A
new standard module therefore ships only once it has a group. The hosted
worker publishes the same groups from the copy of the file in its image, and a
publication it cannot check against them fails instead of listing every module
in one block.

The Docs server defaults to `noindex, nofollow`. Set
`DOCS_CANONICAL_ORIGIN=https://docs.iyi.dev` in production to allow indexing
on that host. The home, browse, standard library, packages and built
unversioned reference pages receive canonical links. Search results, versioned
pages, build placeholders, errors, assets and machine-readable responses
remain `noindex, nofollow`. `/robots.txt` names a sitemap of the navigation
pages and built standard-library and package roots from the current catalog.

The server compares `X-Forwarded-Host`, when present, with the configured
host exactly; otherwise it compares `Host`. Firebase Hosting forwards the
original host, while callers can supply these headers directly to the Cloud
Run URL. This controls crawler guidance, not authorization. When the origin
is unset, the sitemap is unavailable and all responses remain noindex.

`/std` and `/` show the groups; `/browse` and `/packages` list the community
packages this store documents, and says plainly that there are none in a
std-only store.

The std-only generation is content-addressed. `SOURCE_DATE_EPOCH` sets its
`generated_at` field and defaults to zero, the reproducible-build epoch
sentinel, rather than a claimed build time. Use the same value to reproduce a
generation. Compiler output, compiler bytes, target, catalog source,
standard-library content or group changes produce a different generation.


## Docs built on the first visit

With `DATABASE_URL` set to the pipeline database, `docs.iyi` builds a
module's docs the first time anyone opens them. A path under `github.com/`
whose latest or named release has no finished docs in the published index is
recorded in `docs_requests`, and the visitor gets a page that follows the
build to the docs. Applications, hidden modules and repositories that are not
iyi modules get the reason instead. A module with no release, or without the
tag asked for, is checked on GitHub again after 2 minutes; other refusals hold
for a day.

The page polls `GET /<module>[@<tag>]/-/status.json`:

| Field | Meaning |
|---|---|
| `stage` | `checking`, `queued`, `building`, `publishing`, `ready`, `failed` or `unavailable` |
| `title`, `detail`, `reason` | what the page says, and the compiler's output when a build failed |
| `tag` | the release being built, once GitHub has been asked |
| `position` | the place in line, or null |
| `elapsed` | seconds in the current step, or null |
| `steps` | `id`, `label`, `state` (`done`, `current`, `failed`, `waiting`) and `seconds` of each step |
| `poll` | seconds to wait before asking again, 0 when the answer is final |
| `ready`, `url` | whether the docs are published, and their path |

## Hosted builder

`docker/docs-pipeline.Dockerfile` builds the image used by the hosted builder
and worker. The builder fetches a tagged GitHub module through a restricted
proxy, then runs documentation generation and import checks under separate
unprivileged identities and syscall filters. It removes the fetch proxy before
compilation and cleans up confined processes and scratch after each phase.

The builder serves `/health`, `/probe`, and `/build`. Build requests include the
expected revision in `X-Docs-Expect-Revision`; a successful response contains
the build record, log, and, when built, the export in a gzip archive. The
worker uses the same image's baked compiler and standard-library data.
The Linux integration check exercises both the confined path and an unsafe
negative control; unsafe mode is for CI only.

The pinned iyi 0.22.0 compiler does not recognize an explicit `kind package`
directive. The hosted builder returns a nonretryable rejection for that
directive until a compiler release includes iyilang/iyi#355. It checks the
manifest at the requested commit and rejects `kind application` before
dependency resolution or compilation.


## Routes

| Path | |
|---|---|
| `/` | Every package, the most recently pushed first; `?q=`, `?category=` and `?sort=` (`packages`, `name`, `reverse`, `stars`, `used`, `updated`) search, filter and sort |
| `/categories/:slug` | One category |
| `/search` | Search results: `?q=` with `?sort=`, `?license=`, `?min_stars=`, `?topic=`, `?has_docs=` and `?page=`; the sub-row's search form submits here |
| `/applications` | The applications: programs built with iyi, each with its site and its source |
| `/packages/:slug` | Redirects to the module page, including for renamed slugs |
| `/github.com/OWNER/REPO[@VERSION]` | Module page with installation, dependencies, releases, and README |
| `/github.com/OWNER/REPO[@VERSION]/-/index.md` | Module page as Markdown |
| `/github.com/OWNER/REPO[@VERSION]/-/module.json` | Module data as JSON |
| `/github.com/OWNER/REPO[@VERSION]/MODULE` | API reference for an allowed package and version |
| `/github.com/OWNER/REPO[@VERSION]/-/exports.json` | The compiler's stored exports JSON |
| `/about` | About the directory |
| `/packages.json` | The catalog as JSON |
| `/sitemap.xml`, `/robots.txt` | For search engines |
| `/llms.txt` | The directory in Markdown for language models ([llmstxt.org](https://llmstxt.org)) |
| `/health` | `ok` when the catalog can be read, 503 otherwise |

The addresses of the old static site (`/packages/http/index.html`, ...)
redirect to these. Every page works without JavaScript; the kit's
`chrome.js` gives `/` to the sub-row's search field, and `public/app.js`
applies a filter as soon as it is chosen and wires the Copy buttons.
Every response carries a Content Security Policy, and every value a
template prints is HTML-escaped.

## The look

Every iyi property draws its masthead, sub-row, footer, type, buttons, code
blocks, cards and chips from one kit that the website owns.
`public/chrome/` is a copy of it at the commit named in
`public/chrome/chrome.lock`; packs and docs both render from it. Never edit
it: pull a website commit, then check it.

```sh
sh public/chrome/sync.sh pull COMMIT public/chrome
sh public/chrome/sync.sh check public/chrome public/style.css public/docs-assets/docs.css
```

`src/chrome.iyi` renders the partials on the server: the head tags, the
masthead with its current key, the footer, and the sub-row
(`subbar.html`) with its search form (`search.html`). The sub-row's search
is `GET /search?q=` on both sites and shows the query on the results page.
packs puts the catalog's links on the left of it (Browse packages,
Categories) and its other pages on the right (Applications, About); docs
puts its three links on the left.

`public/style.css` holds only where the directory's pages put things: the
catalog, the filters, a package card, the module page, the version picker
and the application cards. The look itself goes on the markup as the kit's
classes (`iyi-h1`, `iyi-eyebrow`, `iyi-button--brand`, `iyi-code`,
`iyi-card`, `iyi-chip`, `iyi-prose`, ...). `sync.sh check` refuses a
stylesheet that writes a kit selector, declares a kit token or makes dark
the default; with no colour of its own, the site follows the reader's
system until they flip the scheme, and their choice from then on.

## Search engines

- Every page has its own title, description and canonical address, and
  Open Graph and Twitter tags with `public/og.png` as its card.
- A search or another sort order is `noindex, follow`: crawlers follow
  its links, and the plain listing is the page that is listed.
  `/?category=web` names `/categories/web` as its canonical address.
- JSON-LD: `WebSite` on the listing, `CollectionPage` and `BreadcrumbList`
  on a category, `SoftwareSourceCode` and `BreadcrumbList` on a package.
- `/sitemap.xml` lists the listing, every category and package (a module
  with its last push as `lastmod`) and the about page; `robots.txt` names it.
- Package pages link to each other: the modules a package requires, and
  the listed modules that require it.
- A module's README is imported with it and rendered as a safe subset of
  Markdown (`src/markdown.iyi`): headings, lists, code, tables, quotes and
  links. Raw HTML and images are left out, everything else is escaped, a
  link goes to http(s) or mailto only and carries `rel="nofollow ugc"`.
- Responses are compressed (zstd or gzip). Pages are cached for five
  minutes; the stylesheet and the script are linked with their content's
  version and cached for a year.

## The catalog

| Table | Written by |
|---|---|
| `categories` | migrations |
| `packages` | migrations (the standard library) and `make update` (the modules on GitHub) |
| `overrides` | migrations: a non-NULL `category`, `description` or `note` replaces the imported one, `hidden = 1` leaves the module out |
| `moved` | `make update`: the slugs imported modules had before, each with the repository it leads to now |
| `versions` | `make update`: up to 50 matching version tags per module, with commit SHA, tag date and `iyi.mod` |

The site reads the `listed` view: the packages with their overrides
applied and the hidden ones left out. A listing puts the modules last
pushed to first and the standard library after them; `/packages.json` and
`/llms.txt` keep the modules from GitHub first and the standard library
after them, each by name.

### Changing the hand-written part

Categories, the standard library and overrides change through a new
migration; a migration that was released is never edited:

```sh
make migration NAME=hide_some_module   # writes db/migrations/<time>_hide_some_module.sql
```

```sql
-- +miyrate Up
INSERT INTO overrides (repo, hidden) VALUES ('someone/some-module', 1);

-- +miyrate Down
DELETE FROM overrides WHERE repo = 'someone/some-module';
```

```sh
make migrate                 # applies it before the new server is deployed
make migrate ARGS=status     # or down, redo, dbversion
```

A statement ends at a line ending in `;`.

### Importing the modules on GitHub

```sh
GITHUB_TOKEN=… make update
```

The token may also be kept in `.env` in the project root, as a line
`GITHUB_TOKEN=…`; git ignores that file and the Makefile reads it. A
fine-grained token with read-only access to public repositories and no
permissions is enough.

`make update` (`update.iyi`) looks at four kinds of repository: those with
an `iyi.mod` at their root, found by GitHub code search; those with the
topic `iyi`; those named in `overrides`; and the modules of the last
import. It keeps a repository, archived or not, whose `iyi.mod` says
`module github.com/OWNER/REPO` for itself, or `github.com/OWNER/REPO/vN` for
major version N of 2 or more, as `iyi get` requires; that leaves out
programs whose `iyi.mod` names no repository, and forks that only copy
a module. For each it records `default_branch`, the repository's numbers,
the up to 50 newest `vMAJOR.MINOR.PATCH` tags of the module's major
version (0 or 1 without a suffix) in `versions` (with each tag's commit
SHA, its `iyi.mod`, and its tag date when authenticated or for the latest
tag only without a token), the number of contributors (up to 100), and the
modules its `iyi.mod` requires, from which "used by" is counted (the
packages that require a module, see Applications). The
category comes from the repository's topics, or is `other`.
module or a standard module has that name.

A renamed repository still answers under its old name, so the last
import's name and the new one found by search are one module: it is
written once, under its new name, once its `iyi.mod` names the new path.
Until then it is left out, and the import says so. The slug it had goes in
`moved`, and the old page redirects to the new one. An override names a
repository, so a renamed one's no longer applies; the import says so, and
a migration moves it to the new name.

The requests go through `curl`, and the token is given to curl on its
standard input; only the API gets it. Without `GITHUB_TOKEN` code search is
skipped and GitHub allows 60 requests an hour, enough for a handful of
modules. When GitHub does not answer for a module, its record from the last
run is kept; a token GitHub rejects (401) or the rate limit stops the run
without writing anything.

An organization may refuse a token for its repositories alone, as one that
forbids fine-grained tokens with a lifetime over 366 days or enforces SAML
single sign-on does (403). The import then says so once and reads that
organization's repositories without the token, under the 60 requests an
hour; a module it cannot read that way keeps its record from the last run.

The imported modules are replaced in one transaction, so a running server
never shows half an import.

Downloads are not counted: `iyi get` fetches from git, which no one can see.

### Applications

A module is a package or an application. An application is a program built
with iyi, to run or to visit rather than to depend on. The catalog keeps the
kind in `packages.kind`, and the site keeps the two apart. An application is
listed on `/applications`, with a link to its source and, when its GitHub
repository names a homepage, to its site. It has no install command. It is
left out of the package listing, the categories, the counts,
the search, `/packages.json`, the sitemap, `/llms.txt`, "used by" and the
generated documentation. Its own page, `/github.com/OWNER/REPO`, stays. "Used
by" counts the packages whose `iyi.mod` requires a module, so an application
that requires one does not add to its count.

The kind of a module comes from two places, in this order:

1. `data/applications.txt` names the modules that are applications: one
   module path per line, as its `iyi.mod` spells it (`github.com/OWNER/REPO`),
   with blank lines and `#` comments allowed. A listed module is an
   application whatever its tags and its `iyi.mod` say: when it has no
   release, and when its `iyi.mod` says `kind package`. The list is a decision
   of this repository, so a change to it is a pull request. It names the
   first-party applications of iyi.dev: guides, modproxy, newsletter, packs
   and try.
2. Otherwise the `iyi.mod` of the module's newest release decides, with
   `kind application` or `kind package`. A module without the directive, or
   without a release, is a package.

`make update` applies the list on every run, to a module GitHub answered for
and to one it did not (a module kept from the last run takes the new kind
too). A module whose line is removed is read from its `iyi.mod` again on the
next import GitHub answers for it. The import says on standard error when a
line names no module in the catalog, as a mistyped path does. `update` reads
the file when it is
built, and the binary carries it, so the catalog job needs no data directory
at run time.

The directive needs a compiler that accepts it. iyi 0.22.0 rejects `kind` in
an `iyi.mod`, and [iyilang/iyi#355](https://github.com/iyilang/iyi/pull/355)
adds it, so until a release carries that change the list is how an
application is declared. After that release a module can declare
`kind application` in its own `iyi.mod` and cut a tag, the next import reads
it, and its line in the list can go.

## Validation

```sh
make check       # type-checks the server, the import and the migration tool
make test        # the import rules, and every route against a scratch catalog
```

Set `PACKS_TEST_DATABASE_URL` to a PostgreSQL administrator URL for the
database tests. Each scenario creates a separate test database. The database
tests skip when the variable is missing and fail in CI when it is missing.
`site_test.iyi` adds modules and overrides, and sends requests through the
router in-process: listing order,
categories, search, sorting, escaping, package pages, JSON, redirects, 404s,
and the 503 page when the catalog cannot be read.

## Project layout

- `packs.iyi`: the server; `update.iyi`: the GitHub import; `migrate.iyi`:
  miyrate's command line.
- `src/storage.iyi`: checks the catalog schema and applies migrations.
- `src/catalog.iyi`: the row types and the queries.
- `src/site.iyi`: the routes, the pages and their helpers.
- `src/modules.iyi`: the import rules, and the dates shown.
- `src/application_list.iyi`: `data/applications.txt`, read when the program is built.
- `src/github.iyi`: which of GitHub's refusals stop the import.
- `src/seo.iyi`: page metadata, JSON-LD, the sitemap and robots.txt.
- `src/markdown.iyi`: READMEs as HTML.
- `src/views/`: the `.eiy` templates.
- `db/migrations/`: the schema and the hand-written catalog.
- `data/applications.txt`: the modules that are applications, not packages.
- `public/`: CSS, JavaScript, the logo and the link preview card, served as static files.
- `modules_test.iyi`, `github_test.iyi`, `markdown_test.iyi`, `site_test.iyi`, `applications_test.iyi`: the tests.

## Design

The color palette comes from
[iyi.dev’s stylesheet](https://iyi.dev/_astro/Page.CPHo-8Vg.css): white paper,
neutral gray surfaces, and red accents in light mode; charcoal surfaces and
coral accents in dark mode. The theme follows the system color preference.
Font stacks follow the same reference: Figtree and IBM Plex Mono with system
fallbacks; font files are not bundled.

## License

MIT, see [LICENSE](LICENSE).

## Thanks

Thanks to [Domify](https://github.com/domify), who wrote the original
[iyipacks website](https://github.com/domify/iyipacks-website): its design,
its pages and its catalog are the ground this rewrite stands on.
