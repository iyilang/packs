#!/usr/bin/env python3
"""Generate a complete standard-library export from an installed iyi release.

The output directory is created atomically and never replaces an existing
one. Only the compiler's own std source is compiled by this command.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile

MAX_EXPORT = 32 * 1024 * 1024
MAX_ERROR = 64 * 1024
NAME = re.compile(r"[a-z][a-z0-9_]*\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?\Z")


def digest(path):
    hashed = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hashed.update(chunk)
    return hashed.hexdigest()


def summary(path):
    lines = []
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.startswith("#"):
                break
            text = line[1:].strip()
            if not text:
                if lines:
                    break
                continue
            lines.append(text)
    paragraph = " ".join(lines)
    match = re.search(r"(?<=[.!?])\s", paragraph)
    return paragraph[:match.start()] if match else paragraph


def compile_docs(iyi, package, work, output, error):
    env = {"PATH": os.defpath, "HOME": str(work / "home"), "LC_ALL": "C",
           "IYI_CACHE_DIR": str(work / "cache"), "IYI_MOD_MIRROR": str(work / "no-mirror"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
    def limit_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_EXPORT, MAX_EXPORT))
    with output.open("wb") as out, error.open("wb") as err:
        process = subprocess.Popen([str(iyi), "doc", "--json", str(package)], cwd=package, env=env,
                                   stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True, preexec_fn=limit_output)
        try:
            code = process.wait(timeout=120)
        except subprocess.TimeoutExpired as failure:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise RuntimeError("std documentation compiler timed out") from failure
    if output.stat().st_size >= MAX_EXPORT or error.stat().st_size > MAX_ERROR:
        raise RuntimeError("std documentation compiler exceeded its output limit")
    return code, error.read_text(encoding="utf-8", errors="replace").strip()


def generate(iyi, std_dir, expected, output, lines_command=None):
    if not VERSION.fullmatch(expected):
        raise ValueError("invalid compiler version")
    iyi = iyi.resolve(strict=True)
    std_dir = std_dir.resolve(strict=True)
    if not iyi.is_file() or not os.access(iyi, os.X_OK) or not std_dir.is_dir():
        raise ValueError("compiler or std directory is unavailable")
    files = sorted(path for path in std_dir.glob("*.iyi") if not path.name.startswith("."))
    if not files:
        raise ValueError("std directory contains no modules")
    for source in files:
        if source.is_symlink() or not source.is_file() or not NAME.fullmatch(source.stem):
            raise ValueError(f"invalid std source: {source.name}")
    output = output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    with tempfile.TemporaryDirectory(prefix="iyi-std-build-", dir=output.parent) as temp:
        work = Path(temp)
        for directory in ("home", "cache", "no-mirror", "package/std", "result"):
            (work / directory).mkdir(parents=True)
        package = work / "package"
        (package / "iyi.mod").write_text("module std\n")
        for source in files:
            shutil.copyfile(source, package / "std" / source.name)
        export = work / "result" / "exports.json"
        errors = work / "compile.err"
        code, log = compile_docs(iyi, package, work, export, errors)
        if code:
            raise RuntimeError(f"std export failed ({code}): {log}")
        document = json.loads(export.read_text())
        if document.get("package") != "std" or document.get("compiler") != expected:
            raise ValueError("compiler export package or version mismatch")
        modules = document.get("modules")
        if not isinstance(modules, list) or not modules:
            raise ValueError("compiler export has no modules")
        names = set()
        for entry in modules:
            name = entry.get("module") if isinstance(entry, dict) else None
            if not isinstance(name, str) or not name.startswith("std/") or name in names or not isinstance(entry.get("api"), dict):
                raise ValueError("invalid or duplicate compiler module")
            names.add(name)
        expected_names = {"std/" + source.stem for source in files}
        if not names <= expected_names:
            raise ValueError("compiler returned a module absent from the source directory")
        records = []
        for source in files:
            name = "std/" + source.stem
            record = {"module": name, "summary": summary(source), "imports": []}
            if name in names:
                record["status"] = "built"
            else:
                single = work / "single"
                if single.exists():
                    shutil.rmtree(single)
                (single / "std").mkdir(parents=True)
                (single / "iyi.mod").write_text("module std\n")
                shutil.copyfile(source, single / "std" / source.name)
                code, log = compile_docs(iyi, single, work, work / "single.json", work / "single.err")
                if code and "has no exporting modules" in log:
                    record["status"] = "empty"
                    record["reason"] = log.replace(str(work), "<build>")
                else:
                    raise RuntimeError(f"std module {name} was missing from the combined export: {log}")
            records.append(record)
        if lines_command:
            env = {"PATH": os.defpath, "HOME": str(work / "home"), "DOCS_EXPORT": str(export), "DOCS_PACKAGE": "std"}
            lines_result = subprocess.run([str(lines_command)], env=env, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=True)
            candidates = json.loads(lines_result.stdout)["imports"]
            checks = {}
            for candidate in candidates:
                line = candidate["line"]
                name = candidate["module"]
                if not isinstance(line, str) or not line.startswith("import std/") or "\n" in line or name not in names:
                    raise ValueError("invalid generated std import")
                if line not in checks:
                    source = package / "docs-check.iyi"
                    source.write_text(line + "\n")
                    env = {"PATH": os.defpath, "HOME": str(work / "home"), "IYI_CACHE_DIR": str(work / "cache"),
                           "IYI_MOD_MIRROR": str(work / "no-mirror")}
                    done = subprocess.run([str(iyi), "check", str(source)], cwd=package, env=env,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
                    error = (done.stderr + done.stdout).decode("utf-8", "replace")[:MAX_ERROR].replace(str(work), "<build>")
                    checks[line] = {"ok": done.returncode == 0, "error": error}
                candidate.update(checks[line])
                next(record for record in records if record["module"] == name)["imports"].append(candidate)
        manifest = {"schema": 1, "compiler": {"version": expected, "sha256": digest(iyi)},
                    "export": {"sha256": digest(export), "bytes": export.stat().st_size}, "modules": records}
        (work / "result" / "std.json").write_text(json.dumps(manifest, separators=(",", ":")) + "\n")
        os.rename(work / "result", output)
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iyi", required=True, type=Path)
    parser.add_argument("--std-dir", required=True, type=Path)
    parser.add_argument("--compiler-version", required=True)
    parser.add_argument("--lines-command", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = generate(args.iyi, args.std_dir, args.compiler_version, args.output, args.lines_command)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        print(f"std docs: {error}", file=sys.stderr)
        return 1
    counts = {state: sum(item["status"] == state for item in result["modules"]) for state in ("built", "empty")}
    print(f"std docs: {counts['built']} built, {counts['empty']} empty, {result['export']['bytes']} export bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
