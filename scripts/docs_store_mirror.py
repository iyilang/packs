#!/usr/bin/env python3
"""Copy one immutable store generation and verify its complete object manifest."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from docs_gcs import GCS

POINTER = re.compile(rb"(index/([A-Za-z0-9_.+-]+)\.json) ([0-9a-f]{64})\n\Z")
SAFE_PATH = re.compile(r"(?:[A-Za-z0-9_.@+-]+/)*[A-Za-z0-9_.@+-]+\Z")
MAX_BYTES = 64 * 1024 * 1024


def parse_pointer(data):
    match = POINTER.fullmatch(data)
    if not match or match.group(2) in (b".", b".."):
        raise ValueError("invalid current pointer")
    return match.group(1).decode(), match.group(2).decode(), match.group(3).decode()


def validate_path(path):
    if not isinstance(path, str) or not SAFE_PATH.fullmatch(path) or any(p in (".", "..") for p in path.split("/")):
        raise ValueError("unsafe object path")
    if not (path.startswith("builds/") or re.fullmatch(r"exports/sha256/[0-9a-f]{64}\.json", path)):
        raise ValueError("invalid object path")
    return path


def mirror(client, out, pointer=None):
    out = Path(out)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise ValueError("mirror destination must be empty")
    current = client.get("current") if pointer is None else (pointer, 0)
    if current is None:
        raise ValueError("current is missing")
    pointer = current[0]
    path, generation, expected = parse_pointer(pointer)
    result = client.get(path)
    if result is None:
        raise ValueError("index is missing")
    raw = result[0]
    if len(raw) > MAX_BYTES or hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("index digest mismatch")
    index = json.loads(raw)
    if index.get("generation") != generation or not isinstance(index.get("objects"), list):
        raise ValueError("invalid index manifest")
    out.mkdir(parents=True, exist_ok=True)
    entries = {}
    for entry in index["objects"]:
        name = validate_path(entry["path"])
        digest, size = entry["sha256"], entry["bytes"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest) or type(size) is not int or not 0 <= size <= MAX_BYTES:
            raise ValueError("invalid object digest or size")
        if name in entries:
            if entries[name] != (digest, size):
                raise ValueError("conflicting object manifest")
            continue
        entries[name] = (digest, size)
        obj = client.get(name)
        if obj is None or len(obj[0]) != size or hashlib.sha256(obj[0]).hexdigest() != digest:
            raise ValueError("object digest mismatch: " + name)
        target = out / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(obj[0])
    target = out / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)
    (out / "current").write_bytes(pointer)
    return generation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(mirror(GCS(args.bucket), args.out))


if __name__ == "__main__":
    main()
