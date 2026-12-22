#!/usr/bin/env python3
"""Build a planned tag in the pinned sandbox without publishing it."""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import resource
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
if os.environ.get("DOCS_SANDBOX_BACKEND", "docker") == "confine":
    import docs_confine as docs_sandbox
elif os.environ.get("DOCS_SANDBOX_BACKEND", "docker") == "docker":
    import docs_sandbox
else:
    raise RuntimeError("unknown DOCS_SANDBOX_BACKEND")
from docs_discover import MAX_IMPORTS, SHA, parse_module, parse_version

MAX_UNPACKED = 512 * 1024 * 1024
MAX_MEMBERS = 100000
MAX_FILE = 64 * 1024 * 1024
MAX_HELPER_OUTPUT = 8 * 1024 * 1024
MAX_EXPORT_BYTES = 16 * 1024 * 1024
MAX_EXPORT_DEPTH = 48
MAX_EXPORT_TOKENS = 100000
MAX_API_ENTRIES = 128
MAX_IMPORT_LINE = 256
MAX_REQUIRES = 64
MODULE_LINE = re.compile(r"^\s*module\s+(\S+)\s*(?:#.*)?$")
DATE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)\Z")
FETCH_MARKER = b"IYI_DOCS_FETCH_STARTED\n"
COMPILER_MARKER = b"IYI_DOCS_COMPILER_STARTED\n"


class Rejected(ValueError):
    """Untrusted input or package output cannot be published."""


class BudgetExceeded(Rejected):
    """A tag exceeded a bounded amount of work or output."""


def unpack(archive, root):
    seen = set()
    total = 0
    with tarfile.open(fileobj=archive, mode="r:gz") as tar:
        for count, member in enumerate(tar, 1):
            if count > MAX_MEMBERS:
                raise BudgetExceeded("fetch archive has too many entries")
            name = member.name.rstrip("/")
            parts = PurePosixPath(name).parts
            if (not parts or name != "/".join(parts) or
                    any(part in ("", ".", "..") or len(part.encode()) > 255 for part in parts) or
                    len(name.encode()) > 4096 or parts[0] not in ("source", "cache", "consumer", "tag-date")):
                raise Rejected("fetch archive contains an unsafe or noncanonical path")
            if name in seen:
                raise Rejected("fetch archive contains duplicate paths")
            seen.add(name)
            target = root.joinpath(*parts)
            try:
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    target.chmod(0o755)
                elif member.isfile():
                    total += member.size
                    if member.size > MAX_FILE or total > MAX_UNPACKED:
                        raise BudgetExceeded("fetch archive exceeds its size limit")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    # Parent directories can have been created implicitly, even
                    # when the host runs with a restrictive umask.
                    parent = target.parent
                    while parent != root:
                        parent.chmod(0o755)
                        parent = parent.parent
                    source = tar.extractfile(member)
                    if source is None:
                        raise Rejected("fetch archive file has no content")
                    with target.open("xb") as dest:
                        os.fchmod(dest.fileno(), 0o644)
                        shutil.copyfileobj(source, dest, 1024 * 1024)
                else:
                    raise Rejected("fetch archive contains a link or special file")
            except OSError as error:
                if error.errno in (errno.EEXIST, errno.EISDIR, errno.ENOTDIR, errno.ENAMETOOLONG, errno.ELOOP):
                    raise Rejected("fetch archive contains colliding paths") from error
                raise
    for name in ("source", "cache", "consumer"):
        if not (root / name).is_dir():
            raise Rejected(f"fetch archive is missing {name}")
    if not (root / "tag-date").is_file():
        raise Rejected("fetch archive is missing the commit date")


def manifest(source):
    path = source / "iyi.mod"
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise Rejected("tag has no regular iyi.mod at its root")
    module = None
    requires = []
    for line in path.read_text(encoding="utf-8").splitlines():
        match = MODULE_LINE.match(line)
        if match:
            if module:
                raise Rejected("tag manifest has multiple module declarations")
            module = match.group(1)
        elif line.strip().startswith("require "):
            require = line.strip()
            if len(require) > MAX_IMPORT_LINE or len(requires) >= MAX_REQUIRES:
                raise BudgetExceeded("tag manifest exceeds dependency limits")
            requires.append(require)
    if not module:
        raise Rejected("tag manifest has no module declaration")
    try:
        parse_module(module)
    except ValueError as error:
        raise Rejected(str(error)) from error
    return {"module": module, "require": requires}


def status_reason(stderr, default):
    text = stderr.decode("utf-8", "replace").strip()
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    # The sandbox's own preamble is not why the build stopped.
    said = " ".join(line for line in text.splitlines() if not line.startswith(("no-egress:", "watcher=")))
    reason = next((line for line in text.splitlines() if line.startswith("Error:")), said or default)
    return "".join(char for char in reason if char.isprintable())[:1024]


def helper_output(lines_command, env):
    if hasattr(docs_sandbox, "run_helper"):
        try:
            code, output = docs_sandbox.run_helper(lines_command, env, MAX_HELPER_OUTPUT)
        except RuntimeError as error:
            raise BudgetExceeded(str(error)) from error
        if code:
            raise Rejected("import helper could not read the compiler export")
        try:
            result = json.loads(output)
        except (ValueError, UnicodeError) as error:
            raise Rejected("import helper returned invalid JSON") from error
        if not isinstance(result, dict) or not isinstance(result.get("imports"), list):
            raise Rejected("import helper returned invalid imports")
        if result.get("truncated"):
            raise BudgetExceeded("compiler export exceeds the import discovery limit")
        return result["imports"]
    def limit_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_HELPER_OUTPUT, MAX_HELPER_OUTPUT))
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            process = subprocess.run([str(lines_command)], env=env, stdin=subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr, timeout=120,
                                     preexec_fn=limit_output, check=False)
        except subprocess.TimeoutExpired as error:
            raise BudgetExceeded("import helper timed out") from error
        if stdout.tell() >= MAX_HELPER_OUTPUT or stderr.tell() >= MAX_HELPER_OUTPUT:
            raise BudgetExceeded("import helper exceeded its output limit")
        if process.returncode:
            raise Rejected("import helper could not read the compiler export")
        stdout.seek(0)
        try:
            result = json.load(stdout)
        except (ValueError, UnicodeError) as error:
            raise Rejected("import helper returned invalid JSON") from error
    if not isinstance(result, dict) or not isinstance(result.get("imports"), list):
        raise Rejected("import helper returned invalid imports")
    if result.get("truncated"):
        raise BudgetExceeded("compiler export exceeds the import discovery limit")
    return result["imports"]


def unique_candidates(candidates):
    """Drop repeats of one generated import (kind, module, line), keeping order.

    The helper lists a type once per declaration, so a type reopened in a module
    or declared under several parents repeats an identical entry. A repeat adds
    no information and no check, but counted toward the limit: iyilang/db lists
    70 candidates for 64 distinct ones and was refused at 64.
    """
    seen = set()
    unique = []
    for entry in candidates:
        key = None
        if isinstance(entry, dict):
            parts = (entry.get("kind"), entry.get("module"), entry.get("line"))
            # Malformed entries stay in the list for the validation that rejects them.
            key = parts if all(isinstance(part, str) for part in parts) else None
        if key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        unique.append(entry)
    return unique


def validate_export(raw):
    if len(raw) > MAX_EXPORT_BYTES:
        raise BudgetExceeded("compiler export exceeds transfer limit")
    # Bound nested containers and structural work before allocating a JSON tree.
    depth = tokens = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped:
                escaped = False
            elif byte == 92:
                escaped = True
            elif byte == 34:
                quoted = False
        elif byte == 34:
            quoted = True
        elif byte in (91, 123):
            depth += 1
            tokens += 1
            if depth > MAX_EXPORT_DEPTH:
                raise Rejected("compiler export nesting exceeds limit")
        elif byte in (93, 125):
            depth -= 1
            if depth < 0:
                raise Rejected("compiler export nesting is invalid")
        elif byte in (44, 58):
            tokens += 1
        if tokens > MAX_EXPORT_TOKENS:
            raise BudgetExceeded("compiler export exceeds structure limit")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Rejected("compiler export contains duplicate keys")
            result[key] = value
        return result
    document = json.loads(raw, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    if isinstance(document, dict) and isinstance(document.get("modules"), list):
        for module in document["modules"]:
            if not isinstance(module, dict):
                continue
            api = module.get("api", module)
            if not isinstance(api, dict):
                continue
            for key in ("types", "functions", "macros"):
                value = api.get(key)
                if isinstance(value, list) and len(value) > MAX_API_ENTRIES:
                    raise BudgetExceeded("compiler export API exceeds import extraction limit")
    return document


def _write_result(work, output, record, raw=None):
    result_dir = work / "result"
    result_dir.mkdir()
    if raw is not None:
        (result_dir / "exports.json").write_bytes(raw)
    (result_dir / "record.json").write_text(json.dumps(record, separators=(",", ":")) + "\n")
    os.rename(result_dir, output)
    return record


def write_budget(output, module, tag, commit, alias, reason):
    record = {"tag": tag, "commit": commit, "date": None, "mod": None,
              "install": {"alias": alias, "get": {"command": f"iyi get {module}@{tag} --as {alias}",
                                                    "ok": False, "out": reason}},
              "imports": [], "docs": {"status": "failed", "kind": "budget", "reason": reason,
                                      "phase": "scheduling", "retryable": True, "retry_after": 0, "retry_attempts": 0}}
    with tempfile.TemporaryDirectory(prefix="iyi-docs-budget-", dir=output.parent) as temp:
        return _write_result(Path(temp), output, record)




def build(image, module, tag, commit, alias, compiler, lines_command, output, *, deadline=None, discovered=False):
    parse_module(module)
    if not parse_version(tag) or not SHA.fullmatch(commit):
        raise ValueError("invalid tag or commit")
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    with tempfile.TemporaryDirectory(prefix="iyi-docs-tag-", dir=output.parent) as temp:
        work = Path(temp)
        # Docker binds this directory directly. Only this input tree is
        # world-readable; its private parent and the result stay mode 0700.
        input_dir = work / "input"
        input_dir.mkdir(mode=0o755)
        input_dir.chmod(0o755)
        for name in ("source", "cache", "consumer"):
            entry = input_dir / name
            entry.mkdir(mode=0o755)
            entry.chmod(0o755)
        marker_file = input_dir / ".docs-build-workspace"
        marker_file.write_text("")
        marker_file.chmod(0o644)
        record = {"tag": tag, "commit": commit, "date": None, "mod": None,
                  "install": {"alias": alias, "get": {"command": f"iyi get {module}@{tag} --as {alias}", "ok": False}},
                  "build": {"image": image, "compiler": compiler, "inputs": None},
                  "imports": []}

        def fail(kind, reason, *, retryable=True):
            reason = status_reason(str(reason).encode("utf-8", "replace"), "package failed")
            phase = "compile" if record["install"]["get"]["ok"] else "fetch"
            record["docs"] = {"status": "failed", "kind": kind, "reason": reason, "phase": phase,
                              "retryable": retryable, "retry_after": int(time.time()) + 60 if retryable else 0, "retry_attempts": 1}
            if not record["install"]["get"]["ok"]:
                record["install"]["get"]["out"] = reason
            return _write_result(work, output, record)

        def check_deadline():
            if deadline is not None and time.monotonic() >= deadline:
                raise BudgetExceeded("catalog attempt exceeded its work deadline")

        with tempfile.TemporaryFile() as archive:
            status, _, err = docs_sandbox.run(image, input_dir, "fetch", module, tag, alias, commit, stdout_sink=archive)
            if status == 125 or FETCH_MARKER not in err:
                raise RuntimeError("fetch sandbox failed before isolation was established: " + status_reason(err, "no fetch marker"))
            err = err.replace(FETCH_MARKER, b"", 1)
            missing = re.search(rb"(?m)^IYI_DOCS_NO_MANIFEST (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d))$", err)
            if status == 42 and missing:
                record["date"] = missing.group(1).decode("ascii")
                return fail("fetch", f"{module}@{tag} has no iyi.mod at its root")
            if status == 48 and b"IYI_DOCS_APPLICATION\n" in err:
                return fail("rejected", "application: this module is an application", retryable=False)
            if status == 49 and b"IYI_DOCS_KIND_UNSUPPORTED\n" in err:
                return fail("rejected", "kind package requires a compiler release with iyi#355", retryable=False)
            if status == 50 and b"IYI_DOCS_INVALID_MANIFEST\n" in err:
                return fail("rejected", "invalid kind directive or manifest", retryable=False)
            if status == 124:
                return fail("budget", status_reason(err, "fetch exceeded its budget"))
            if status:
                return fail("fetch", status_reason(err, "dependency fetch failed"))
            try:
                for name in ("source", "cache", "consumer"):
                    (input_dir / name).rmdir()
                archive.seek(0)
                archive_digest = hashlib.sha256()
                while block := archive.read(1024 * 1024):
                    archive_digest.update(block)
                record["build"]["inputs"] = archive_digest.hexdigest()
                archive.seek(0)
                unpack(archive, input_dir)
                if (input_dir / "tag-date").stat().st_size > 64:
                    raise Rejected("fetch returned an invalid commit date")
                date = (input_dir / "tag-date").read_text(encoding="utf-8").strip()
                if not DATE.fullmatch(date):
                    raise Rejected("fetch returned an invalid commit date")
                record["date"] = date
                record["mod"] = manifest(input_dir / "source")
            except BudgetExceeded as error:
                return fail("budget", error)
            except (Rejected, tarfile.TarError, EOFError, UnicodeError) as error:
                return fail("rejected", error)
        record["install"]["get"]["ok"] = True
        try:
            check_deadline()
        except BudgetExceeded as error:
            return fail("budget", error)
        status, raw, err = docs_sandbox.run(image, input_dir, "doc")
        if status == 125 or COMPILER_MARKER not in err:
            raise RuntimeError("documentation sandbox failed before a trustworthy compiler result: " + status_reason(err, "no compiler marker"))
        err = err.replace(COMPILER_MARKER, b"", 1)
        if status == 124:
            return fail("budget", status_reason(err, "documentation build exceeded its budget"))
        if status:
            reason = status_reason(err, "compiler failed")
            if "has no exporting modules" in reason:
                record["docs"] = {"status": "empty", "kind": "compile", "reason": reason}
                return _write_result(work, output, record)
            return fail("compile", reason)
        try:
            export = validate_export(raw)
            if not isinstance(export, dict) or export.get("package") != record["mod"]["module"] or export.get("compiler") != compiler:
                raise Rejected("compiler export does not match the tag manifest or compiler")
            if not isinstance(export.get("modules"), list) or not export["modules"]:
                raise Rejected("compiler export has no modules")
            check_deadline()
            export_path = work / "export.json"
            export_path.write_bytes(raw)
            line_env = {"PATH": os.defpath, "HOME": str(work), "DOCS_EXPORT": str(export_path),
                        "DOCS_PACKAGE": record["mod"]["module"], "DOCS_VERSION": tag, "DOCS_ALIAS": alias}
            candidates = unique_candidates(helper_output(lines_command, line_env))
            if len(candidates) > MAX_IMPORTS:
                raise BudgetExceeded("tag exceeds the import-check limit")
            checks = {}
            for candidate in candidates:
                check_deadline()
                if not isinstance(candidate, dict):
                    raise Rejected("invalid generated import")
                line = candidate.get("line")
                kind = candidate.get("kind")
                name = candidate.get("module")
                if (not isinstance(line, str) or not line.startswith("import ") or len(line) > MAX_IMPORT_LINE or
                        "\n" in line or "\r" in line or not isinstance(kind, str) or len(kind) > MAX_IMPORT_LINE or
                        not isinstance(name, str) or len(name) > MAX_IMPORT_LINE):
                    raise Rejected("invalid generated import line")
                if line not in checks:
                    if len(checks) >= MAX_IMPORTS:
                        raise BudgetExceeded("tag exceeds the import-check limit")
                    check_file = input_dir / "consumer" / "docs-check.iyi"
                    check_file.write_text(line + "\n")
                    check_file.chmod(0o644)
                    result, _, detail = docs_sandbox.run(image, input_dir, "check")
                    if result == 125 or COMPILER_MARKER not in detail:
                        raise RuntimeError("import sandbox failed before a trustworthy compiler result: " + status_reason(detail, "no compiler marker"))
                    detail = detail.replace(COMPILER_MARKER, b"", 1)
                    if result == 124:
                        raise BudgetExceeded(status_reason(detail, "import check exceeded its budget"))
                    checks[line] = {"ok": result == 0, "error": status_reason(detail, "import check failed") if result else ""}
                record["imports"].append({"kind": kind, "module": name, "line": line, **checks[line]})
            digest = hashlib.sha256(raw).hexdigest()
            record["docs"] = {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)}
            return _write_result(work, output, record, raw)
        except BudgetExceeded as error:
            record["imports"] = []
            return fail("budget", error)
        except (Rejected, ValueError, UnicodeError, RecursionError) as error:
            record["imports"] = []
            return fail("rejected", error)


def main():
    parser = argparse.ArgumentParser()
    for name in ("image", "module", "tag", "commit", "alias", "compiler"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--lines-command", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        record = build(args.image, args.module, args.tag, args.commit, args.alias, args.compiler, args.lines_command, args.output)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"docs build: {error}\n")
    print(f"docs build: {args.module}@{args.tag} {record['docs']['status']}, {len(record['imports'])} checked lines")


if __name__ == "__main__":
    main()
