#!/usr/bin/env bash
# Invoked inside RUN --network=none after the compiler dependencies are cached.
set -euo pipefail
: "${IYI:?IYI must name the compiler}"
work=$(mktemp -d "${TMPDIR:-/tmp}/docs-std-proof.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
export DOCS_CATALOG_SOURCE=std-proof
export SOURCE_DATE_EPOCH=0

/usr/bin/time -f 'U1 bake_wall_seconds=%e bake_peak_rss_kib=%M' -o "$work/bake.time" \
  env DOCS_DIR="$work/first" scripts/docs_std_store.sh
cat "$work/bake.time"
env DOCS_DIR="$work/second" scripts/docs_std_store.sh
python3 - "$work/first" "$work/second" <<'PY'
import json
from pathlib import Path
import sys

first, second = (Path(path) for path in sys.argv[1:])
def snapshot(root):
    pointer = (root / 'current').read_bytes()
    path = pointer.decode().split()[0]
    raw = (root / path).read_bytes()
    return pointer, raw, json.loads(raw)
left, right = snapshot(first), snapshot(second)
if left[0] != right[0] or left[1] != right[1]:
    print('FAIL reproducibility: generation, index bytes or current pointer differ', file=sys.stderr)
    for name, item in [('first', left), ('second', right)]:
        index = item[2]
        print(f"{name} generation={index['generation']} current={item[0].decode().strip()} "
              f"std_exports={index['std']['exports'].get('std/json')}", file=sys.stderr)
    raise SystemExit(1)
print(f"PASS reproducible generation={left[2]['generation']} index_bytes={len(left[1])}")
PY
DOCS_DIR="$work/first" python3 scripts/proof_docs_std_store.py
