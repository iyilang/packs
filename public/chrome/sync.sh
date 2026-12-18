#!/bin/sh
set -eu

source_url=https://github.com/iyilang/website
hash_file() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'; else shasum -a 256 "$1" | awk '{print $1}'; fi
}
hash_stdin() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum | awk '{print $1}'; else shasum -a 256 | awk '{print $1}'; fi
}
manifest() {
  dir=$1
  (cd "$dir" && find . -type f ! -name chrome.lock -print | LC_ALL=C sort | while IFS= read -r file; do
    hash=$(hash_file "$file")
    printf '%s  %s\n' "$hash" "${file#./}"
  done)
}
check_dir() {
  [ "$(basename "$1")" = chrome ] || { echo 'sync: destination basename must be chrome' >&2; exit 1; }
}
command=${1:-}
case "$command" in
  pull)
    [ "$#" -eq 3 ] || { echo 'usage: sync.sh pull REF DIR' >&2; exit 1; }
    ref=$2; dest=$3; check_dir "$dest"
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/iyi-chrome.XXXXXX")
    trap 'rm -rf "$tmp"' 0 HUP INT TERM
    git init -q "$tmp/repo"
    git -C "$tmp/repo" fetch -q --depth 1 "${IYI_CHROME_REPO:-$source_url}" "$ref"
    commit=$(git -C "$tmp/repo" rev-parse FETCH_HEAD^{commit})
    mkdir "$tmp/extract"
    git -C "$tmp/repo" archive "$commit" chrome | tar -xf - -C "$tmp/extract"
    [ -d "$tmp/extract/chrome" ] || { echo 'sync: commit has no chrome directory' >&2; exit 1; }
    rm -rf "$dest"
    mkdir -p "$(dirname "$dest")"
    mv "$tmp/extract/chrome" "$dest"
    "$dest/sync.sh" lock "$dest" "$commit"
    ;;
  lock)
    [ "$#" -eq 3 ] || { echo 'usage: sync.sh lock DIR COMMIT' >&2; exit 1; }
    dir=$2; commit=$3; check_dir "$dir"
    case "$commit" in *[!0-9a-f]*|'') echo 'sync: invalid commit' >&2; exit 1;; esac
    [ "${#commit}" -eq 40 ] || { echo 'sync: invalid commit' >&2; exit 1; }
    tmp=$(mktemp "${TMPDIR:-/tmp}/iyi-lock.XXXXXX")
    trap 'rm -f "$tmp"' 0 HUP INT TERM
    { printf '# iyi chrome kit\nsource %s\ncommit %s\n' "${IYI_CHROME_REPO:-$source_url}" "$commit"; manifest "$dir"; } > "$tmp"
    mv "$tmp" "$dir/chrome.lock"
    ;;
  version)
    # The kit's version: the first 12 hex of the digest of the manifest below,
    # without chrome.lock (not part of the kit) and CONFORMANCE_REQUIRED (it names
    # a version, so counting it would make that version unreachable).
    [ "$#" -eq 2 ] || { echo 'usage: sync.sh version DIR' >&2; exit 1; }
    dir=$2; check_dir "$dir"
    manifest "$dir" | grep -v '  CONFORMANCE_REQUIRED$' | hash_stdin | cut -c1-12
    ;;
  check)
    [ "$#" -ge 2 ] || { echo 'usage: sync.sh check DIR [CSS...]' >&2; exit 1; }
    dir=$2; shift 2; check_dir "$dir"
    [ -f "$dir/chrome.lock" ] || { echo 'sync: missing chrome.lock' >&2; exit 1; }
    [ "$(sed -n '2p' "$dir/chrome.lock")" = "source $source_url" ] || { echo 'sync: invalid source' >&2; exit 1; }
    commit=$(sed -n '3s/^commit //p' "$dir/chrome.lock")
    case "$commit" in *[!0-9a-f]*|'') echo 'sync: invalid commit' >&2; exit 1;; esac
    [ "${#commit}" -eq 40 ] || { echo 'sync: invalid commit' >&2; exit 1; }
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/iyi-check.XXXXXX")
    trap 'rm -rf "$tmp"' 0 HUP INT TERM
    manifest "$dir" > "$tmp/actual"
    sed '1,3d' "$dir/chrome.lock" > "$tmp/expected"
    cmp -s "$tmp/actual" "$tmp/expected" || { echo 'sync: files differ from chrome.lock' >&2; diff -u "$tmp/expected" "$tmp/actual" >&2 || :; exit 1; }
    for css do
      [ -f "$css" ] || { echo "sync: missing stylesheet $css" >&2; exit 1; }
      if grep -Eq '\.iyi-|--iyi-[[:alnum:]_-]+[[:space:]]*:' "$css"; then echo "sync: reserved kit selector or token in $css" >&2; exit 1; fi
      if grep -Eq ':root:not\([[:space:]]*\[data-theme[^],)]*light[^],)]*\][[:space:]]*\)' "$css"; then echo "sync: $css makes dark the default with :root:not([data-theme=light]); chrome/README.md has the three states" >&2; exit 1; fi
      grep -Eo -- '--[a-zA-Z0-9_-]+[[:space:]]*:' "$dir/tokens.css" "$dir/chrome.css" | sed -E 's/.*(--[a-zA-Z0-9_-]+)[[:space:]]*:/\1/' | LC_ALL=C sort -u > "$tmp/tokens"
      while IFS= read -r token; do
        if grep -Eq -- "(^|[^[:alnum:]_-])${token}[[:space:]]*:" "$css"; then echo "sync: kit token $token declared in $css" >&2; exit 1; fi
      done < "$tmp/tokens"
    done
    echo 'sync: chrome.lock matches'
    ;;
  *) echo 'usage: sync.sh pull REF DIR | lock DIR COMMIT | version DIR | check DIR [CSS...]' >&2; exit 1;;
esac
