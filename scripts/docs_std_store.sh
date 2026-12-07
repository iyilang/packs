#!/usr/bin/env bash
# Build a std-only documentation store from the installed compiler.
set -euo pipefail

: "${IYI:?IYI must name an installed compiler}"
: "${DOCS_DIR:?DOCS_DIR must name an empty directory}"
: "${DOCS_CATALOG_SOURCE:?DOCS_CATALOG_SOURCE must identify the catalog source}"

root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
if ! compiler=$(command -v "$IYI"); then
  echo "std store: compiler unavailable: $IYI" >&2
  exit 1
fi
IYI=$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve(strict=True))' "$compiler")
if [[ ! -f "$IYI" || ! -x "$IYI" ]]; then
  echo "std store: compiler unavailable: $IYI" >&2
  exit 1
fi
export IYI
DOCS_DIR=$(python3 - "$DOCS_DIR" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
path.mkdir(parents=True, exist_ok=True)
if not path.is_dir() or any(path.iterdir()):
    raise SystemExit("std store: DOCS_DIR must be an empty directory")
print(path.resolve())
PY
)
export DOCS_DIR
version_output=$("$IYI" --version)
version=$(python3 - "$version_output" <<'PY'
import re
import sys

match = re.match(r"iyi ([0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?)(?:\s|$)", sys.argv[1])
if not match:
    raise SystemExit("std store: compiler did not report an iyi version")
print(match.group(1))
PY
)

# IYI_PATH is the compiler's effective search order, with $ORIGIN expanded.
std_dir=
IFS=: read -r -a search_paths <<< "$("$IYI" env IYI_PATH)"
for entry in "${search_paths[@]}"; do
  if [[ -d "$entry/std" ]]; then
    std_dir=$(cd "$entry/std" && pwd -P)
    break
  fi
done
if [[ -z "$std_dir" ]]; then
  echo "std store: compiler search path contains no std directory" >&2
  exit 1
fi
python3 - "$std_dir" <<'PY'
from pathlib import Path
import sys

if not any(p.is_file() and not p.name.startswith('.') for p in Path(sys.argv[1]).glob('*.iyi')):
    raise SystemExit('std store: std directory contains no modules')
PY

work=$(mktemp -d "${TMPDIR:-/tmp}/iyi-std-store.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
run_step() {
  local name=$1 start=$SECONDS
  shift
  "$@"
  printf 'STEP %s seconds=%s\n' "$name" "$((SECONDS - start))"
}

# The language's version command does not print its target. Ask the compiler
# to emit LLVM IR and read the target triple it actually selected.
printf 'module docs_target\n' > "$work/target.iyi"
run_step target "$IYI" build "$work/target.iyi" --single-module --emit llvm-ir -o "$work/target" --no-color
target=$(python3 - "$work/target.ll" <<'PY'
from pathlib import Path
import re
import sys

match = re.search(r'^target triple = "([^"\n]+)"', Path(sys.argv[1]).read_text(), re.MULTILINE)
if not match:
    raise SystemExit('std store: compiler did not emit a target triple')
print(match.group(1))
PY
)
printf 'std store: compiler=%s target=%s std=%s\n' "$version" "$target" "$std_dir"
run_step build make build-docs "IYI=$IYI"
run_step std python3 scripts/docs_std.py --iyi "$IYI" --std-dir "$std_dir" \
  --compiler-version "$version" --lines-command "$root/bin/docs_lines" --output "$work/std"
run_step publication python3 scripts/docs_publication.py --std-dir "$work/std" \
  --catalog-source "$DOCS_CATALOG_SOURCE" --target "$target" --reproducible \
  --categories "$root/scripts/docs_std_categories.json" --output "$work/publication"
export DOCS_PUBLICATION="$work/publication"
run_step publish "$root/bin/docs_publish"
start=$SECONDS
"$root/bin/docs_read_current" > "$work/readback"
printf 'STEP validate seconds=%s\n' "$((SECONDS - start))"
python3 - "$work/std/std.json" "$work/readback" "$DOCS_DIR" <<'PY'
import json
from pathlib import Path
import sys

manifest = json.loads(Path(sys.argv[1]).read_text())
index = json.loads(Path(sys.argv[2]).read_text().splitlines()[0])
store = Path(sys.argv[3])
current = (store / 'current').read_text().split()
expected = 'index/' + index['generation'] + '.json'
if len(current) != 2 or current[0] != expected:
    raise SystemExit('std store: current does not name the validated generation')
modules = manifest['modules']
imports = {item['line']: item['ok'] for module in modules for item in module['imports']}
built = sum(m['status'] == 'built' for m in modules)
empty = sum(m['status'] == 'empty' for m in modules)
failed = sum(not ok for ok in imports.values())
print(f"std store: generation={index['generation']} built={built} empty={empty} "
      f"export_bytes={manifest['export']['bytes']} index_bytes={(store / expected).stat().st_size}")
print(f'std store: import_checks={len(imports)} passed={len(imports) - failed} failed={failed}')
groups = index['std'].get('categories', [])
print(f"std store: groups={len(groups)} grouped_modules={sum(len(group['modules']) for group in groups)} "
      f"curated_summaries={len(index['std'].get('summaries', {}))}")
PY
