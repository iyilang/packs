#!/usr/bin/env bash
set -euo pipefail

: "${IYI:=iyi}"
: "${WASI_CLANG:?Set WASI_CLANG to the wasi-sdk clang executable}"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
python3 -m unittest scripts.test_docs_wasm

"$IYI" run docs_test.iyi --no-color
"$IYI" build docs_wasm_test.iyi --target wasm32-wasi --cross-compile -o "$work/docs" --no-color
"$WASI_CLANG" "$work/docs.wasm" --target=wasm32-wasi -o "$work/docs-linked.wasm"
node scripts/run-docs-wasm.cjs "$work/docs-linked.wasm"
echo 'docs renderer: wasm build and execution passed'
