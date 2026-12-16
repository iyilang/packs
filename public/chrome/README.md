# iyi chrome kit

The website owns this directory. Consumers vendor it from an exact website commit:

```sh
git clone --depth 1 https://github.com/iyilang/website /tmp/iyi-website
sh /tmp/iyi-website/chrome/sync.sh pull COMMIT path/to/chrome
sh path/to/chrome/sync.sh check path/to/chrome path/to/app.css
```

Set `IYI_CHROME_REPO` to a fork URL when testing an unmerged kit. The lock records the fetch source and exact commit. A fork source fails `check`; pull the upstream merge commit before marking a consumer ready. Add `<path>/chrome/** -text` to `.gitattributes` to preserve vendored bytes. Run `sync.sh check` in CI.

Serve every file except HTML partials, this README, `sync.sh`, and `chrome.lock`. Render the partials on the server: replace `{{chrome}}` with the served URL prefix, mark one masthead `data-nav` key with `aria-current="page"`, and replace `{{footer}}` with escaped site-specific footer markup. Place the masthead first in the body, then any sub-row, one `<main id="main">`, and the footer.

A site may add its own class to a sub-row only to control its visibility. Do not style bare `header`, `nav`, or `footer` elements. Keep inline styles, scripts, and event handlers out of consumer markup.

Update the kit in the website first. Pull the new website commit into each consumer, then update its deployment pin.
