#!/usr/bin/env python3
"""Build discovered community tags, leaving the active store untouched."""
import argparse
from collections import deque
import hashlib
import json
import os
import resource
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_build
from docs_discover import SHA, parse_module, parse_version

MAX_PLAN_BYTES = 32 * 1024 * 1024
MAX_PLAN_TAGS = 10000
MAX_ATTEMPT_BUILDS = 200
MAX_MODULE_BUILDS = 8
MAX_ATTEMPT_SECONDS = 3600
MAX_ATTEMPT_ALIASES = 200
MAX_ALIAS_OUTPUT = 8 * 1024 * 1024


def alias_for(module, tag, lines):
    def limit_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_ALIAS_OUTPUT, MAX_ALIAS_OUTPUT))
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        result = subprocess.run([str(lines)], env={"PATH": os.defpath, "DOCS_PACKAGE": module, "DOCS_VERSION": tag},
                                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                timeout=30, check=False, preexec_fn=limit_output)
        if result.returncode or stdout.tell() >= MAX_ALIAS_OUTPUT or stderr.tell() >= MAX_ALIAS_OUTPUT:
            raise RuntimeError("import alias helper failed or exceeded its output limit")
        stdout.seek(0)
        value = json.load(stdout)["alias"]
    if not isinstance(value, str) or not value:
        raise ValueError("import helper returned no alias")
    return value


def require_sandbox(image):
    docker = shutil.which("docker")
    if not docker or not docs_build.docs_sandbox.IMAGE.fullmatch(image):
        raise RuntimeError("pinned Docker sandbox is unavailable")
    result = subprocess.run([docker, "image", "inspect", image], stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("pinned Docker sandbox image or daemon is unavailable")


def result_id(module, tag, commit, compiler, image):
    return hashlib.sha256("\0".join((module, tag, commit, compiler, image)).encode()).hexdigest()


def build_plan(plan, results, image, compiler, lines):
    if plan.get("schema") != 1 or not isinstance(plan.get("modules"), list):
        raise ValueError("invalid discovery plan")
    queue = deque()
    total = 0
    names = set()
    for package in plan["modules"]:
        module = package["module"]
        parse_module(module)
        if module in names or package.get("discovery", {}).get("status") != "complete":
            raise ValueError(f"duplicate module or incomplete discovery for {module}")
        names.add(module)
        versions = package.get("versions")
        if not isinstance(versions, list):
            raise ValueError("invalid version list")
        total += len(versions)
        if total > MAX_PLAN_TAGS:
            raise ValueError("discovery plan exceeds the catalog tag limit")
        tags = set()
        for item in versions:
            tag, commit = item["tag"], item["object"]
            if not parse_version(tag) or not SHA.fullmatch(commit) or tag in tags:
                raise ValueError("invalid or duplicate discovered tag or commit")
            tags.add(tag)
        if versions:
            queue.append((module, iter(versions)))
    require_sandbox(image)
    results.mkdir(parents=True, exist_ok=True)
    built = reused = attempts = 0
    per_module = {}
    aliases = {}
    deadline = time.monotonic() + MAX_ATTEMPT_SECONDS
    while queue:
        module, versions = queue.popleft()
        item = next(versions, None)
        if item is None:
            continue
        queue.append((module, versions))
        tag, commit = item["tag"], item["object"]
        available = (attempts < MAX_ATTEMPT_BUILDS and per_module.get(module, 0) < MAX_MODULE_BUILDS
                     and time.monotonic() < deadline and
                     (module in aliases or len(aliases) < MAX_ATTEMPT_ALIASES))
        output = results / result_id(module, tag, commit, compiler, image)
        if output.exists() or output.is_symlink():
            if output.is_symlink() or not output.is_dir():
                raise ValueError("existing build result is not a directory")
            record = json.loads((output / "record.json").read_text())
            if record.get("tag") != tag or record.get("commit") != commit:
                raise ValueError("existing build result identity mismatch")
            if record.get("docs", {}).get("status") == "built" and not (output / "exports.json").is_file():
                raise ValueError("existing build result has no export")
            if record.get("docs", {}).get("kind") != "budget" or not available:
                reused += 1
                continue
            if module not in aliases:
                aliases[module] = alias_for(module, tag, lines)
            replacement = results / (output.name + ".retry")
            backup = results / (output.name + ".previous")
            if replacement.exists() or replacement.is_symlink() or backup.exists() or backup.is_symlink():
                raise RuntimeError("unfinished budget-result replacement exists")
            docs_build.build(image, module, tag, commit, aliases[module], compiler, lines, replacement, deadline=deadline, discovered=True)
            attempts += 1
            per_module[module] = per_module.get(module, 0) + 1
            os.rename(output, backup)
            try:
                os.rename(replacement, output)
            except BaseException:
                os.rename(backup, output)
                raise
            shutil.rmtree(backup)
            built += 1
            continue
        if not available:
            docs_build.write_budget(output, module, tag, commit, "", "catalog attempt exhausted its build budget")
        else:
            if module not in aliases:
                aliases[module] = alias_for(module, tag, lines)
            attempts += 1
            per_module[module] = per_module.get(module, 0) + 1
            docs_build.build(image, module, tag, commit, aliases[module], compiler, lines, output, deadline=deadline, discovered=True)
        built += 1
        print(f"docs catalog: {module}@{tag} recorded", flush=True)
    return total, built, reused


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--compiler", required=True)
    parser.add_argument("--lines-command", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.plan.stat().st_size > MAX_PLAN_BYTES:
            raise ValueError("discovery plan exceeds the byte limit")
        plan = json.loads(args.plan.read_text())
        total, built, reused = build_plan(plan, args.results, args.image, args.compiler, args.lines_command)
    except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"docs catalog: {error}\n")
    print(f"docs catalog: {total} tags, {built} built, {reused} reused")


if __name__ == "__main__":
    main()
