#!/usr/bin/env python3
"""A standard library directory for tests whose modules are the ones docs_std_categories.json groups."""
import hashlib
import json
from pathlib import Path

from docs_publication import STD_CATEGORIES

COMPILER = "0.22.0"


def packaged_categories():
    """The packaged groups and curated summaries, as the publication reads them."""
    return json.loads(STD_CATEGORIES.read_text(encoding="utf-8"))


def write_std(directory, compiler=COMPILER):
    """Write std.json and exports.json into an existing directory and return the groups document.

    A real module has a summary in its doc comment except the few the groups file
    summarizes itself, so the fixture does the same and the packaged file passes
    the publication's checks against it. The first module is built; the rest are
    empty, which the store accepts without an export of their own.
    """
    document = packaged_categories()
    names = [name for group in document["categories"] for name in group["modules"]]
    raw = json.dumps({"package": "std", "compiler": compiler, "modules": [{"module": names[0], "api": {}}]}).encode()
    modules = [{"module": name, "status": "built" if name == names[0] else "empty",
                "summary": "" if name in document["summaries"] else name + " from its doc comment.",
                "imports": []} for name in names]
    directory = Path(directory)
    (directory / "exports.json").write_bytes(raw)
    (directory / "std.json").write_text(json.dumps({
        "compiler": {"version": compiler, "sha256": "a" * 64},
        "export": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
        "modules": modules}))
    return document
