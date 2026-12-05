#!/usr/bin/env python3
"""Assemble builder results for the validated local docs store publisher."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import uuid
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
from docs_discover import SHA as COMMIT_SHA, parse_module, parse_version, select_plan_versions
from docs_catalog_build import result_id

SHA = re.compile(r"[0-9a-f]{64}\Z")


def make_std_publication(std_dir, catalog_source, target, output, plan_path=None, results_dir=None, image=None, reproducible=False):
    std_dir = std_dir.resolve(strict=True)
    manifest = json.loads((std_dir / "std.json").read_text())
    raw_path = std_dir / "exports.json"
    if raw_path.is_symlink() or not raw_path.is_file():
        raise ValueError("std export is not a regular file")
    size = raw_path.stat().st_size
    if size > 32 * 1024 * 1024 or size != manifest["export"]["bytes"]:
        raise ValueError("std export size mismatch")
    digest = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    if not SHA.fullmatch(digest) or digest != manifest["export"]["sha256"]:
        raise ValueError("std export digest mismatch")
    document = json.loads(raw_path.read_text())
    compiler = manifest["compiler"]
    version = compiler["version"]
    if document.get("package") != "std" or document.get("compiler") != version:
        raise ValueError("std export identity mismatch")
    if not SHA.fullmatch(compiler["sha256"]) or not target or not catalog_source:
        raise ValueError("compiler target and catalog source are required")
    key = f"exports/sha256/{digest}.json"
    records, modules, mapping = [], [], {}
    for original in manifest["modules"]:
        entry = dict(original)
        name, state = entry["module"], entry["status"]
        if not re.fullmatch(r"std/[a-z][a-z0-9_]*", name) or state not in ("built", "empty"):
            raise ValueError("invalid std module record")
        if state == "built":
            entry["exports"] = key
            mapping[name] = key
        outcome_hash = hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        record_path = f"builds/std/@v/{version}/{name}/{outcome_hash}.json"
        entry["record"] = record_path
        records.append({"path": record_path, "content": entry})
        modules.append(entry)
    generation = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:12]
    index = {"schema": 1, "generation": generation,
             "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
             "compiler": {"version": version, "sha256": compiler["sha256"], "target": target},
             "catalog": {"source": catalog_source}, "modules": [],
             "std": {"compiler": version, "modules": modules, "exports": mapping}}
    packages = []
    community_exports = []
    if (plan_path is None) != (results_dir is None) or (plan_path is not None and not image):
        raise ValueError("community plan, results directory and image must be supplied together")
    if plan_path is not None:
        plan = json.loads(plan_path.read_text())
        if plan.get("schema") != 1 or not isinstance(plan.get("modules"), list):
            raise ValueError("invalid discovery plan")
        select_plan_versions(plan)
        results_dir = results_dir.resolve(strict=True)
        seen_modules = set()
        for source in plan["modules"]:
            module = source["module"]
            parse_module(module)
            status = source.get("discovery", {}).get("status")
            if module in seen_modules or status not in ("complete", "deferred") or (status == "deferred" and source.get("versions")):
                raise ValueError("duplicate module or incomplete discovery")
            seen_modules.add(module)
            package = {key: source.get(key) for key in ("module", "repo", "name", "description", "latest", "selection", "discovery")}
            if not package["repo"] or not package["name"]:
                raise ValueError("module has no repository identity or name")
            package["description"] = package["description"] or ""
            readme = source.get("readme_markdown")
            if readme is not None:
                if not isinstance(readme, str):
                    raise ValueError("invalid package README")
                package["readme_markdown"] = readme
            package["versions"] = []
            for item in source["versions"]:
                tag, commit = item["tag"], item["object"]
                if not parse_version(tag) or not COMMIT_SHA.fullmatch(commit):
                    raise ValueError("invalid discovered tag or commit")
                result = results_dir / result_id(module, tag, commit, version, image)
                record_path = result / "record.json"
                if record_path.is_symlink() or not record_path.is_file():
                    raise ValueError(f"missing build result for {module}@{tag}")
                release = json.loads(record_path.read_text())
                if release.get("tag") != tag or release.get("commit") != commit:
                    raise ValueError("build result identity mismatch")
                release.pop("record", None)
                outcome_hash = hashlib.sha256(json.dumps(release, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                build_path = f"builds/{module}/@v/{tag}/{version}/{commit}/{outcome_hash}.json"
                release["record"] = build_path
                records.append({"path": build_path, "content": release})
                package["versions"].append(release)
                if release["docs"]["status"] == "built":
                    export_file = result / "exports.json"
                    if export_file.is_symlink() or not export_file.is_file() or export_file.stat().st_size > 32 * 1024 * 1024:
                        raise ValueError("missing or oversized community export")
                    raw = export_file.read_bytes()
                    export_hash = hashlib.sha256(raw).hexdigest()
                    export_key = f"exports/sha256/{export_hash}.json"
                    if release["docs"]["exports"] != export_key or release["docs"]["bytes"] != len(raw):
                        raise ValueError("community export digest mismatch")
                    community_exports.append((export_file, export_hash, export_key))
            packages.append(package)
    index["modules"] = packages
    if reproducible:
        if plan_path is not None:
            raise ValueError("reproducible publication requires std-only inputs")
        epoch = os.environ.get("SOURCE_DATE_EPOCH", "0")
        if not re.fullmatch(r"[0-9]+", epoch):
            raise ValueError("SOURCE_DATE_EPOCH must be a nonnegative integer")
        try:
            timestamp = datetime.fromtimestamp(int(epoch), timezone.utc)
        except (ValueError, OverflowError, OSError) as error:
            raise ValueError("SOURCE_DATE_EPOCH is outside the supported range") from error
        index["generated_at"] = timestamp.isoformat().replace("+00:00", "Z")
        del index["generation"]
        canonical = json.dumps(index, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        index["generation"] = "std-" + hashlib.sha256(canonical).hexdigest()
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise ValueError("publication output already exists")
    with tempfile.TemporaryDirectory(prefix="iyi-docs-publication-", dir=output.parent) as temp:
        staged = Path(temp) / "publication"
        (staged / "exports").mkdir(parents=True)
        shutil.copyfile(raw_path, staged / "exports/std.json")
        exports = [{"file": "exports/std.json", "path": key}]
        copied = {key}
        for source, export_hash, export_key in community_exports:
            if export_key in copied:
                continue
            filename = f"exports/{export_hash}.json"
            shutil.copyfile(source, staged / filename)
            exports.append({"file": filename, "path": export_key})
            copied.add(export_key)
        publication = {"exports": exports, "records": records, "index": index}
        (staged / "publication.json").write_text(json.dumps(publication, separators=(",", ":")) + "\n")
        os.rename(staged, output)
    return len(modules), len(records)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--std-dir", type=Path, required=True)
    parser.add_argument("--catalog-source", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--results-dir", type=Path)
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reproducible", action="store_true", help="derive a std-only generation from its contents")
    args = parser.parse_args()
    try:
        modules, records = make_std_publication(args.std_dir, args.catalog_source, args.target, args.output, args.plan, args.results_dir, args.image, args.reproducible)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.exit(1, f"docs publication: {error}\n")
    print(f"docs publication: {modules} std modules, {records} records")


if __name__ == "__main__":
    main()
