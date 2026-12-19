# iyi chrome kit

The website owns this directory. Consumers vendor it from an exact website commit:

```sh
git clone --depth 1 https://github.com/iyilang/website /tmp/iyi-website
sh /tmp/iyi-website/chrome/sync.sh pull COMMIT path/to/chrome
sh path/to/chrome/sync.sh check path/to/chrome path/to/app.css
```

Set `IYI_CHROME_REPO` to a fork URL when testing an unmerged kit. The lock records the fetch source and exact commit. A fork source fails `check`; pull the upstream merge commit before marking a consumer ready. Add `<path>/chrome/** -text` to `.gitattributes` to preserve vendored bytes. Run `sync.sh check` in CI.

## What is in it

| File | What it is |
|---|---|
| `head.html` | the tags every `<head>` needs, in order |
| `masthead.html` | the skip link and the sticky header |
| `subbar.html`, `search.html` | the optional second row, and its search form |
| `footer.html` | the colophon |
| `fonts.css`, `tokens.css`, `chrome.css`, `content.css` | the stylesheets, in the order `head.html` loads them |
| `theme.js`, `chrome.js` | the scheme script (blocking, first) and the masthead's script (deferred) |
| fonts, mascots, icons | what the partials and stylesheets name |
| `CONFORMANCE_REQUIRED` | the switch the live check reads, see Live conformance |
| `sync.sh` | vendoring |

Serve every file except the HTML partials, this README, `sync.sh`, `chrome.lock` and `CONFORMANCE_REQUIRED`. A consumer that serves a fixed list of kit files adds the new ones to it when it syncs: a stylesheet named in `head.html` that answers 404 breaks the page.

## Rendering

Render the partials on the server: replace `{{chrome}}` with the served URL prefix, mark one masthead `data-nav` key with `aria-current="page"`, and replace `{{footer}}` with escaped site-specific footer markup. Place the masthead first in the body, then the optional sub-row, one `<main id="main">`, and the footer.

A site may add its own class to a sub-row only to control its visibility. Do not style bare `header`, `nav`, or `footer` elements. Keep inline styles, scripts, and event handlers out of consumer markup. Consumer stylesheets never write an `.iyi-` selector or declare a kit token: they put the kit's classes on their markup.

## The color scheme

`<html data-theme>` is unset, `light` or `dark`. Unset follows the reader's system (`prefers-color-scheme`) in CSS alone, so a first visit has no script and no flash. `theme.js` is a blocking script, an external file on the page's own origin for a consumer, and inlined by iyi.dev's layout, which compiles the kit. It reads the `iyi-theme` cookie and sets the attribute before first paint, and with no cookie it leaves the attribute unset.

The masthead's switch flips what is on screen: the attribute if it is set, otherwise the system's scheme. It writes `iyi-theme=light|dark; Path=/; Max-Age=31536000; SameSite=Lax`, with `Domain=iyi.dev` on every iyi.dev host and `Secure` on https, and repaints every `<meta name="theme-color">` from `--paper`, making one if the page has none. From then on the cookie wins over the system. `chrome.js` rewrites the cookie on every load so a browser's cap on script cookies rolls forward. The `localStorage` keys `iyi-theme` and `iyi-guides-theme` are read as a fallback and never written.

`head.html` ships the browser's own chrome colour as one `<meta name="theme-color">` per scheme, `media="(prefers-color-scheme: dark)"` with `--paper-dark` and `media="(prefers-color-scheme: light)"` with `--paper`, at the very top, so the system's scheme colours the browser before any script or stylesheet has loaded. They are literals, and a test holds them to `tokens.css`. `chrome.js` sets every `theme-color` meta to the colour on screen, so a stored choice that disagrees with the system is right as soon as the script has run. A consumer that renders `head.html` ships no `theme-color` of its own: a third, or a different colour, can win over the kit's pair, and the live monitor reports it. A page that does not render `head.html`, iyi.dev's layout, ships the same two metas itself, with the colours read out of `tokens.css` at build time.

A cookie named `iyi-theme` with no Domain, on an iyi.dev host, is a stale copy for that host alone, and a script cannot see which of two cookies carries the Domain. So `theme.js` and `chrome.js` expire it before every read and every write, and the domain cookie is the only one left to read.

A consumer stylesheet that has scheme-dependent values of its own uses the same three states: `:root[data-theme="dark"]`, and `:root:not([data-theme="light"], [data-theme="dark"])` inside `@media screen and (prefers-color-scheme: dark)`. The old `:root:not([data-theme="light"])` alone makes dark the default and ignores the system, so a page would draw the kit's chrome in the system's scheme and its own content in dark. `sync.sh check` refuses it in a consumer stylesheet.

## The content layer

`content.css` is opt in by class. Nothing outside `.iyi-prose` restyles a bare element.

| Class | What it draws |
|---|---|
| `.iyi-button`, `--brand`, `--ink`, `--ghost` | the three buttons: red for the thing to do, ink for a footer, ghost for the second choice |
| `.iyi-eyebrow` | the line above a section heading |
| `.iyi-h1`, `.iyi-h2`, `.iyi-h3` | the heading scale, the first being the page's hero |
| `.iyi-prose` | long-form rhythm for headings, paragraphs, lists, quotes, tables, links and inline code that are its direct children |
| `.iyi-code`, `.iyi-code-head` | a block of code on the code ground, with an optional file header; a `pre` directly inside `.iyi-prose` is the same block |
| `.iyi-card`, `.iyi-card-bar`, `.iyi-card-body` | a bordered surface with an optional header bar |
| `.iyi-chip`, `--ok`, `--brand`, `--warn`, `.iyi-chips` | a status or tag, and a row of them |

Every value is a token from `tokens.css`. The file declares none of its own.

## The second row

A page has at most one sub-row. It sits after the masthead and before `<main id="main">`, never inside `<main>` and never after it. A wrapper around `<main>`, such as a sidebar frame, comes after it too. iyi.dev and try have no sub-row. Docs, packs and guides have one.

`subbar.html` has these slots, all filled on the server (an unused slot is the empty string):

| Slot | Fill with |
|---|---|
| `{{label}}` | the row's accessible name, attribute-escaped, such as `Documentation` |
| `{{lead}}` | HTML. Usually `<ul class="iyi-subbar-links"><li><a href="/browse">Browse</a></li></ul>`, with `aria-current="page"` on the current link. Guides puts its contents button and a label here |
| `{{search}}` | the contents of `search.html`, or the empty string |
| `{{end}}` | HTML for actions, right aligned. Empty collapses |

The search form is the same everywhere: `GET /search?q=`, a field named `q`, centered in the row, with a `/` key hint. The property serves `/search`, and `chrome.js` focuses the field when `/` is pressed outside a field. `search.html` has two slots of its own, both attribute-escaped: `{{placeholder}}`, which is the field's label and its placeholder (`Search packages`), and `{{query}}`, the current query, empty off the results page. With no search the lead takes the whole row.

The lead and its links shrink to their column, and links that do not fit on one line wrap onto the next, so nothing runs under the search field and no wrapper is needed around them. Beside the search the lead has 257px at 961px, growing to 356px on a wide screen, and below 961px it has the whole row. Keep it to the few links a reader needs: a lead that wraps makes the row taller.

## The menu below 960px

The sections fold behind the menu button once the script has loaded. The open menu starts exactly where the shut bar ends, and the bar does not move when it opens. It is as tall as its ten links, or the screen less the bar if that is less, and it scrolls inside that: the bar is sticky, so anything that ran off the bottom of the screen could not be scrolled to. A scroll that reaches the end of the menu stays in it. A consumer adds nothing. With scripts blocked the sections are simply there, in the bar.

Add `iyi-subbar--sticky` to the class list to keep the row under the masthead while the page scrolls.

## Live conformance

`node scripts/chrome-live.mjs` fetches representative pages of iyi.dev, guides, packs, docs and try, and compares them with this directory. The list of pages is at the top of the script. It only ever sends GET requests. The nightly in `.github/workflows/site.yml` runs it. Findings come in four classes:

- **asset**: the served `theme.js`, `chrome.js`, `chrome.css`, `tokens.css`, `content.css` and `fonts.css` are byte for byte the kit's, and a page that never references one is a miss. iyi.dev compiles the kit into hashed bundles, so there it is compared where bytes survive: the inline `theme.js` byte for byte, and the custom properties, scheme-switch selectors, `.iyi-` class names and font names the kit's stylesheets declare, which must all appear in the served stylesheets.
- **markup**: the masthead and the footer equal the partials once the `{{chrome}}` prefix, `aria-current` and the footer slot are set aside, and the page's `theme-color` metas are the pair `head.html` ships, in either order.
- **structure**: the masthead comes first, then at most one sub-row, then one `<main id="main">`, then the footer, and iyi.dev and try have no sub-row.
- **fetch**: a page or an asset could not be fetched.

The kit's version is the first 12 hex of the digest of the manifest that `chrome.lock` lists, leaving out `chrome.lock` and `CONFORMANCE_REQUIRED`. Print it with `node scripts/chrome-live.mjs --version` or `sh chrome/sync.sh version chrome`. `CONFORMANCE_REQUIRED` names a version. When it names the current kit, every finding fails the run. Otherwise, because it is empty or names an older kit, asset and markup findings are reported and do not fail it, so consumers that have not synced yet do not turn the nightly red. Structure and fetch findings always fail. Name the new version once every consumer has synced it and deployed.

## Changing the kit

Update the kit in the website first. Pull the new website commit into each consumer, then update its deployment pin. Then name the new kit version in `CONFORMANCE_REQUIRED`.
