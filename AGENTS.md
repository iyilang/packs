# iyipacks

Do not pollute commit messages with co authored by Agents.

A catalog site of the iyi standard library and the iyi modules on GitHub,
served by `packs.iyi` (iyi-web) from PostgreSQL (iyi-db, iyi-pg).

The live site is available at <https://packs.iyi.dev>.

- The HTML is in `.eiy` templates under `src/views/`, rendered by iyi-web's
  `render`. `<%= %>` escapes; `raw(...)` is the only way past it and only
  takes markup the program built.
- The schema and the hand-written catalog (categories, the standard
  library, overrides) are miyrate migrations in `db/migrations`. A released
  migration is never edited: a catalog change is a new one,
  `make migration NAME=...`.
- `make update` imports the iyi modules on GitHub into the catalog;
  corrections go in the `overrides` table, through a migration.
- `data/applications.txt` names the modules that are applications, not
  packages. `make update` applies it, and a change to it is a pull request.
- Deploy catalog migrations before deploying a server that requires them.
  Keep migrations compatible with the server revision currently serving.
- The look is the website's chrome kit, vendored at `public/chrome` and
  rendered by `src/chrome.iyi` (masthead, sub-row with its search form,
  footer). Never edit the kit: pull it with `sync.sh` (README.md, "The
  look"). Put the kit's classes on the markup; `public/style.css` and
  `public/docs-assets/docs.css` only place things and never write an
  `.iyi-` selector or a kit token.
- `make serve` runs the site at <http://localhost:3000>.
- `make check` and `make test` must pass, and so must
  `sh public/chrome/sync.sh check public/chrome public/style.css public/docs-assets/docs.css`.
