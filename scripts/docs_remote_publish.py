#!/usr/bin/env python3
"""Compose and publish a validated, immutable docs store generation."""
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
import uuid
from pathlib import Path
import subprocess
import tempfile

import docs_publication
from docs_gcs import GCS, GcsError
from docs_store_mirror import mirror, parse_pointer, validate_path


def _canonical(data):
    index = json.loads(data)
    index.pop("generation", None)
    index.pop("generated_at", None)
    return index


def _pointer(client):
    current = client.get("current")
    if current is None:
        return None, 0
    parse_pointer(current[0])
    return current[0], int(current[1])


def _index(client, pointer):
    name, _, digest = parse_pointer(pointer)
    item = client.get(name)
    if item is None or hashlib.sha256(item[0]).hexdigest() != digest:
        raise ValueError("current index is missing or corrupt")
    return item[0]


def _ensure_object(client, name, data):
    metadata = client.metadata(name)
    if metadata is not None:
        md5 = base64.b64encode(hashlib.md5(data).digest()).decode("ascii")
        if int(metadata["size"]) != len(data) or metadata.get("md5Hash") != md5:
            raise ValueError("immutable object conflict: " + name)
    else:
        client.create(name, data)


def _cas(client, pointer, previous_generation):
    try:
        client.cas("current", pointer, previous_generation)
    except GcsError as error:
        if error.status is not None and error.status != 429 and not 500 <= error.status <= 599:
            raise
        current = client.get("current")
        if current is None or current[0] != pointer:
            raise


def _retained_objects(index, modules):
    """Keep only objects referenced by the retained packages and standard library."""
    referenced = set()
    standard = index.get("std")
    if not isinstance(standard, dict) or not isinstance(standard.get("modules"), list):
        raise ValueError("invalid standard index")
    for entry in standard["modules"]:
        if not isinstance(entry, dict):
            raise ValueError("invalid standard entry")
        referenced.add(validate_path(entry.get("record")))
        if entry.get("exports"):
            referenced.add(validate_path(entry["exports"]))
    exports = standard.get("exports")
    if not isinstance(exports, dict):
        raise ValueError("invalid standard exports")
    for name in exports.values():
        referenced.add(validate_path(name))
    for module in modules:
        if not isinstance(module, dict) or not isinstance(module.get("versions"), list):
            raise ValueError("invalid package entry")
        for release in module["versions"]:
            if not isinstance(release, dict) or not isinstance(release.get("docs"), dict):
                raise ValueError("invalid release entry")
            referenced.add(validate_path(release.get("record")))
            if release["docs"].get("exports"):
                referenced.add(validate_path(release["docs"]["exports"]))
    objects = index.get("objects")
    if not isinstance(objects, list) or len(objects) > 100000:
        raise ValueError("invalid object manifest")
    selected = {}
    for item in objects:
        if not isinstance(item, dict):
            raise ValueError("invalid object entry")
        name = validate_path(item.get("path"))
        if name not in referenced:
            continue
        digest, size = item.get("sha256"), item.get("bytes")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
                or type(size) is not int or not 0 <= size <= 64 * 1024 * 1024):
            raise ValueError("invalid object identity")
        if name in selected and selected[name] != item:
            raise ValueError("conflicting object entry")
        selected[name] = item
    if set(selected) != referenced or sum(item["bytes"] for item in selected.values()) > 1024 * 1024 * 1024:
        raise ValueError("moderation snapshot exceeds object capacity or is incomplete")
    return list(selected.values())


def publish_filtered(bucket, allowed_modules, *, gcs=None, source_generation=None,
                     expected_generation=None, reader="/opt/docs/bin/docs_read_current"):
    """Atomically move to a validated snapshot with ineligible modules removed."""
    client = gcs or GCS(bucket)
    previous, current_generation = _pointer(client)
    if expected_generation is not None and current_generation != expected_generation:
        raise GcsError(412, "current generation changed before moderation")
    if source_generation is None:
        if previous is None:
            return {"published": False, "generation": "", "pointer": ""}
        pointer = previous
    else:
        if (not isinstance(source_generation, str) or not source_generation
                or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.+-"
                       for c in source_generation) or source_generation in (".", "..")):
            raise ValueError("invalid pinned generation")
        name = "index/" + source_generation + ".json"
        item = client.get(name)
        if item is None:
            raise ValueError("pinned index is missing")
        pointer = (name + " " + hashlib.sha256(item[0]).hexdigest() + "\n").encode()
    raw = _index(client, pointer)
    index = json.loads(raw)
    modules = index.get("modules")
    if not isinstance(modules, list) or not isinstance(allowed_modules, list):
        raise ValueError("invalid moderation input")
    allowed = set(allowed_modules)
    if any(not isinstance(module, dict) for module in modules):
        raise ValueError("invalid package entry")
    filtered = [module for module in modules if module.get("module") in allowed]
    objects = _retained_objects(index, filtered)
    if len(filtered) == len(modules):
        if source_generation is None:
            return {"published": False, "generation": index["generation"], "pointer": pointer.decode()}
        return publish(bucket, None, None, None, None, None, None, gcs=client,
                       pin_generation=source_generation, expected_generation=current_generation)
    with tempfile.TemporaryDirectory(prefix="docs-moderation-", dir=os.environ.get("DOCS_PUBLICATION_TEMP_DIR")) as temp:
        store = Path(temp) / "store"
        store.mkdir()
        for item in objects:
            obj = client.get(item["path"], max_bytes=item["bytes"])
            if (obj is None or len(obj[0]) != item["bytes"]
                    or hashlib.sha256(obj[0]).hexdigest() != item["sha256"]):
                raise ValueError("moderation object is missing or corrupt")
            target = store / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(obj[0])
        generation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
        index["generation"] = generation
        index["generated_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        index["modules"] = filtered
        index["objects"] = objects
        data = json.dumps(index, separators=(",", ":"), ensure_ascii=False).encode()
        if len(data) > 64 * 1024 * 1024:
            raise ValueError("moderated index exceeds size limit")
        name = "index/" + generation + ".json"
        updated = (name + " " + hashlib.sha256(data).hexdigest() + "\n").encode()
        target = store / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        (store / "current").write_bytes(updated)
        env = os.environ.copy()
        env["DOCS_DIR"] = str(store)
        subprocess.run([str(reader)], env=env, check=True, capture_output=True, timeout=120)
        _ensure_object(client, name, data)
        _cas(client, updated, current_generation)
        return {"published": True, "generation": generation, "pointer": updated.decode(),
                "removed": len(modules) - len(filtered)}


def publish(bucket, std_dir, catalog_source, target, plan_path, results_dir, image, *, gcs=None,
            publisher="/opt/docs/bin/docs_publish", pin_generation=None,
            categories=docs_publication.STD_CATEGORIES, expected_generation=None):
    # A standard library published without its groups lists every module in one
    # block, so the groups are required and an unreadable file fails the publication.
    if pin_generation is None and categories is None:
        raise ValueError("a standard library publication needs its categories file")
    client = gcs or GCS(bucket)
    previous, previous_generation = _pointer(client)
    if expected_generation is not None:
        if type(expected_generation) is not int or expected_generation < 0:
            raise ValueError("invalid expected current generation")
        if previous_generation != expected_generation:
            raise GcsError(412, "current generation changed before publication")
        previous_generation = expected_generation
    if pin_generation is not None:
        if not isinstance(pin_generation, str) or not pin_generation or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.+-" for c in pin_generation) or pin_generation in (".", ".."):
            raise ValueError("invalid pinned generation")
        name = "index/" + pin_generation + ".json"
        item = client.get(name)
        if item is None:
            raise ValueError("pinned index is missing")
        pointer = (name + " " + hashlib.sha256(item[0]).hexdigest() + "\n").encode()
        with tempfile.TemporaryDirectory(prefix="docs-pin-", dir=os.environ.get("DOCS_PUBLICATION_TEMP_DIR")) as temp:
            mirror(client, Path(temp) / "store", pointer)
        if previous == pointer:
            return {"published": False, "generation": pin_generation, "pointer": pointer.decode()}
        _cas(client, pointer, previous_generation)
        return {"published": True, "generation": pin_generation, "pointer": pointer.decode()}

    with tempfile.TemporaryDirectory(prefix="docs-publication-", dir=os.environ.get("DOCS_PUBLICATION_TEMP_DIR")) as temp:
        root = Path(temp)
        publication, store = root / "publication", root / "store"
        docs_publication.make_std_publication(Path(std_dir), catalog_source, target, publication,
                                              Path(plan_path) if plan_path is not None else None,
                                              Path(results_dir) if results_dir is not None else None,
                                              image, categories=Path(categories))
        store.mkdir()
        env = os.environ.copy()
        env.update(DOCS_DIR=str(store), DOCS_PUBLICATION=str(publication))
        subprocess.run([str(publisher)], env=env, check=True, capture_output=True, timeout=120)
        pointer = (store / "current").read_bytes()
        index_name, generation, expected = parse_pointer(pointer)
        index_data = (store / index_name).read_bytes()
        if hashlib.sha256(index_data).hexdigest() != expected:
            raise ValueError("local index digest mismatch")
        if previous is not None and _canonical(_index(client, previous)) == _canonical(index_data):
            return {"published": False, "generation": parse_pointer(previous)[1], "pointer": previous.decode()}
        index = json.loads(index_data)
        for entry in index["objects"]:
            name = validate_path(entry["path"])
            data = (store / name).read_bytes()
            if len(data) != entry["bytes"] or hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError("local object digest mismatch: " + name)
            _ensure_object(client, name, data)
        _ensure_object(client, index_name, index_data)
        _cas(client, pointer, previous_generation)
        return {"published": True, "generation": generation, "pointer": pointer.decode()}
