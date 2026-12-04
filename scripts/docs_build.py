#!/usr/bin/env python3
"""Build a single planned tag using the pinned docs sandbox image.

No package code executes on the host. The fetched archive is unpacked only
after rejecting links, special files, traversal, duplicate names and excess
size. Output is a per-tag staging directory, not a published snapshot.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_sandbox
from docs_discover import SHA, parse_module, parse_version

MAX_UNPACKED = 512 * 1024 * 1024
MAX_MEMBERS = 100000
MAX_FILE = 64 * 1024 * 1024
MODULE_LINE = re.compile(r"^\s*module\s+(\S+)\s*(?:#.*)?$")


def unpack(archive, root):
    seen = set()
    total = 0
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        for count, member in enumerate(tar, 1):
            if count > MAX_MEMBERS:
                raise ValueError("fetch archive has too many entries")
            name = member.name.rstrip("/")
            parts = PurePosixPath(name).parts
            if not parts or any(part in ("", ".", "..") for part in parts) or parts[0] not in ("source", "cache", "consumer", "tag-date"):
                raise ValueError("fetch archive contains an unsafe path")
            if name in seen:
                raise ValueError("fetch archive contains duplicate paths")
            seen.add(name)
            target = root.joinpath(*parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                total += member.size
                if member.size > MAX_FILE or total > MAX_UNPACKED:
                    raise ValueError("fetch archive exceeds its size limit")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError("fetch archive file has no content")
                with target.open("xb") as dest:
                    shutil.copyfileobj(source, dest, 1024 * 1024)
            else:
                raise ValueError("fetch archive contains a link or special file")
    for name in ("source", "cache", "consumer"):
        if not (root / name).is_dir():
            raise ValueError(f"fetch archive is missing {name}")
    if not (root / "tag-date").is_file():
        raise ValueError("fetch archive is missing the commit date")


def manifest(source):
    path = source / "iyi.mod"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("tag has no regular iyi.mod at its root")
    module = None
    requires = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = MODULE_LINE.match(line)
        if match:
            if module:
                raise ValueError("tag manifest has multiple module declarations")
            module = match.group(1)
        elif line.strip().startswith("require "):
            requires.append(line.strip())
    if not module:
        raise ValueError("tag manifest has no module declaration")
    parse_module(module)
    return {"module": module, "require": requires}


def status_reason(stderr, default):
    text = stderr.decode("utf-8", "replace").strip()
    return next((line for line in text.splitlines() if line.startswith("Error:")), text[:4096] or default)


def build(image, module, tag, commit, alias, compiler, lines_command, output):
    parse_module(module)
    if not parse_version(tag) or not SHA.fullmatch(commit):
        raise ValueError("invalid tag or commit")
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    with tempfile.TemporaryDirectory(prefix="iyi-docs-tag-", dir=output.parent) as temp:
        work = Path(temp)
        for name in ("source", "cache", "consumer"):
            (work / name).mkdir()
        (work / ".docs-build-workspace").write_text("")
        with tempfile.TemporaryFile() as archive:
            status, _, err = docs_sandbox.run(image, work, "fetch", module, tag, alias, commit, stdout_sink=archive)
            missing = re.search(rb"(?m)^IYI_DOCS_NO_MANIFEST (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d))$", err)
            if status == 42 and missing:
                date = missing.group(1).decode("ascii")
                reason = f"{module}@{tag} has no iyi.mod at its root"
                record = {"tag": tag, "commit": commit, "date": date, "mod": None,
                          "install": {"alias": alias, "get": {"command": f"iyi get {module}@{tag} --as {alias}", "ok": False, "out": reason}},
                          "imports": [], "docs": {"status": "failed", "kind": "fetch", "reason": reason}}
                result_dir = work / "result"
                result_dir.mkdir()
                (result_dir / "record.json").write_text(json.dumps(record, separators=(",", ":")) + "\n")
                os.rename(result_dir, output)
                return record
            if status:
                raise RuntimeError("fetch failed: " + status_reason(err, "sandbox fetch failed"))
            for name in ("source", "cache", "consumer"):
                (work / name).rmdir()
            archive.seek(0)
            unpack(archive, work)
        declared = manifest(work / "source")
        date = (work / "tag-date").read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)", date):
            raise ValueError("fetch returned an invalid commit date")
        status, raw, err = docs_sandbox.run(image, work, "doc")
        marker = b"IYI_DOCS_COMPILER_STARTED\n"
        if status == 125 or marker not in err:
            raise RuntimeError("documentation sandbox failed before a trustworthy compiler result: " + status_reason(err, "no compiler marker"))
        err = err.replace(marker, b"", 1)
        record = {"tag": tag, "commit": commit, "date": date, "mod": declared,
                  "install": {"alias": alias, "get": {"command": f"iyi get {module}@{tag} --as {alias}", "ok": True}},
                  "imports": []}
        result_dir = work / "result"
        result_dir.mkdir()
        if status:
            reason = status_reason(err, "compiler failed")
            state = "empty" if "has no exporting modules" in reason else "failed"
            record["docs"] = {"status": state, "kind": "compile", "reason": reason}
        else:
            export = json.loads(raw)
            if export.get("package") != declared["module"] or export.get("compiler") != compiler:
                raise ValueError("compiler export does not match the tag manifest or compiler")
            if not isinstance(export.get("modules"), list) or not export["modules"]:
                raise ValueError("compiler export has no modules")
            export_path = result_dir / "exports.json"
            export_path.write_bytes(raw)
            line_env = {"PATH": os.defpath, "HOME": str(work), "DOCS_EXPORT": str(export_path),
                        "DOCS_PACKAGE": declared["module"], "DOCS_VERSION": tag, "DOCS_ALIAS": alias}
            lines = subprocess.run([str(lines_command)], env=line_env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=True)
            candidates = json.loads(lines.stdout)["imports"]
            checks = {}
            for candidate in candidates:
                line = candidate["line"]
                if not isinstance(line, str) or not line.startswith("import ") or "\n" in line or "\r" in line:
                    raise ValueError("invalid generated import line")
                if line not in checks:
                    (work / "consumer" / "docs-check.iyi").write_text(line + "\n")
                    result, _, detail = docs_sandbox.run(image, work, "check")
                    if result == 125 or marker not in detail:
                        raise RuntimeError("import sandbox failed before a trustworthy compiler result: " + status_reason(detail, "no compiler marker"))
                    detail = detail.replace(marker, b"", 1)
                    checks[line] = {"ok": result == 0, "error": status_reason(detail, "import check failed") if result else ""}
                candidate.update(checks[line])
                record["imports"].append(candidate)
            digest = hashlib.sha256(raw).hexdigest()
            record["docs"] = {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)}
        (result_dir / "record.json").write_text(json.dumps(record, separators=(",", ":")) + "\n")
        os.rename(result_dir, output)
    return record


def main():
    parser = argparse.ArgumentParser()
    for name in ("image", "module", "tag", "commit", "alias", "compiler"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--lines-command", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        record = build(args.image, args.module, args.tag, args.commit, args.alias, args.compiler, args.lines_command, args.output)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"docs build: {error}\n")
    print(f"docs build: {args.module}@{args.tag} {record['docs']['status']}, {len(record['imports'])} checked lines")


if __name__ == "__main__":
    main()
