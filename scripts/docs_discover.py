#!/usr/bin/env python3
"""Enumerate every semver tag for the GitHub modules in a packs catalog.

The result is a build plan, not a published docs index. Git only reads remote
refs; no repository is checked out and no package code runs here. Each failed
lookup is recorded, and the command exits nonzero if any lookup is incomplete.
"""
import argparse
import heapq
import json
import os
from pathlib import Path
import re
import resource
import signal
import subprocess
import sys
import tempfile

MODULE = re.compile(r"github\.com/([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/([a-z0-9][a-z0-9._-]{0,99})(?:/(v(?:[2-9]|[1-9][0-9]+)))?\Z")
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\Z")
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
MAX_REF_BYTES = 16 * 1024 * 1024
MAX_TAGS = 50000
MAX_SELECTED_PER_MODULE = 8
MAX_SELECTED_PER_PLAN = 10000
# Import lines one release may have type-checked; iyilang/db alone has 64.
MAX_IMPORTS = 128


class DiscoveryDeferred(ValueError):
    """One repository exceeded a bounded listing limit."""


def parse_module(path):
    match = MODULE.fullmatch(path)
    if not match or ".." in match.group(2):
        raise ValueError("not a supported lowercase GitHub module path")
    major = int(match.group(3)[1:]) if match.group(3) else None
    if major is not None and major > 2147483647:
        raise ValueError("module major version is out of range")
    return match.group(1), match.group(2), major


def parse_version(tag):
    match = VERSION.fullmatch(tag)
    if not match:
        return None
    numbers = tuple(int(match.group(i)) for i in (1, 2, 3))
    if any(value > 2147483647 for value in numbers):
        return None
    prerelease = match.group(4)
    parts = []
    if prerelease:
        for part in prerelease.split("."):
            if part.isdigit():
                if len(part) > 1 and part.startswith("0"):
                    return None
                parts.append((0, int(part)))
            else:
                parts.append((1, part))
    return numbers, tuple(parts), bool(prerelease)

def version_sort_key(tag):
    numbers, prerelease, is_prerelease = parse_version(tag)
    # iyi get chooses a stable release whenever at least one exists.
    return not is_prerelease, numbers, prerelease, tag


def select_plan_versions(plan):
    """Admit a bounded, fair set of versions and record how many were deferred."""
    modules = plan.get("modules")
    if plan.get("schema") != 1 or not isinstance(modules, list):
        raise ValueError("invalid discovery plan")
    candidates = []
    for package in modules:
        versions = package.get("versions")
        if not isinstance(versions, list) or len(versions) > MAX_TAGS:
            raise ValueError("invalid or oversized version list")
        tags = set()
        for item in versions:
            tag, commit = item["tag"], item["object"]
            if not parse_version(tag) or not SHA.fullmatch(commit) or tag in tags:
                raise ValueError("invalid or duplicate discovered tag or commit")
            tags.add(tag)
        prior = package.get("selection", {})
        total = prior.get("total", len(versions))
        if type(total) is not int or total < len(versions):
            raise ValueError("invalid version selection total")
        newest = heapq.nlargest(MAX_SELECTED_PER_MODULE, versions, key=lambda item: version_sort_key(item["tag"]))
        candidates.append((package, newest, total))

    selected = [[] for _ in candidates]
    remaining = MAX_SELECTED_PER_PLAN
    for index in range(MAX_SELECTED_PER_MODULE):
        for slot, (_, versions, _) in enumerate(candidates):
            if remaining and index < len(versions):
                selected[slot].append(versions[index])
                remaining -= 1
    for (package, _, total), admitted in zip(candidates, selected):
        package["versions"] = admitted
        if "latest" in package:
            package["latest"] = admitted[0]["tag"] if admitted else None
        package["selection"] = {
            "total": total, "deferred": total - len(admitted),
            "per_module_limit": MAX_SELECTED_PER_MODULE,
        }
    return plan



def refs_from_output(output, module):
    _, _, major = parse_module(module)
    refs = {}
    peeled = {}
    for row in output.splitlines():
        pieces = row.split("\t")
        if len(pieces) != 2 or not SHA.fullmatch(pieces[0]):
            raise ValueError("git returned a malformed tag ref")
        sha, ref = pieces
        if not ref.startswith("refs/tags/"):
            raise ValueError("git returned a ref outside tags")
        tag = ref[len("refs/tags/"):]
        is_peeled = tag.endswith("^{}")
        if is_peeled:
            tag = tag[:-3]
        version = parse_version(tag)
        if not version:
            continue
        if major is not None and version[0][0] != major:
            continue
        if major is None and version[0][0] > 1:
            continue
        target = peeled if is_peeled else refs
        if tag in target and target[tag] != sha:
            raise ValueError("git returned conflicting tag refs")
        target[tag] = sha
        if len(refs) > MAX_TAGS:
            raise DiscoveryDeferred("repository has too many version tags")
    if any(tag not in refs for tag in peeled):
        raise ValueError("git returned a peeled tag without its tag ref")
    return [{"tag": tag, "object": peeled.get(tag, refs[tag]), "docs": {"status": "pending"}}
            for tag in sorted(refs, key=version_sort_key, reverse=True)]


def list_remote(module, home):
    owner, repo, _ = parse_module(module)
    url = f"https://github.com/{owner}/{repo}.git"
    env = {"PATH": os.defpath, "HOME": str(home), "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
    args = ["git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
            "-c", "protocol.file.allow=never", "ls-remote", "--tags", "--", url]
    def limit_output():
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_REF_BYTES, MAX_REF_BYTES))
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   env=env, start_new_session=True, preexec_fn=limit_output)
        try:
            status = process.wait(timeout=60)
        except subprocess.TimeoutExpired as error:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise RuntimeError("tag lookup timed out") from error
        size = stdout.tell()
        if size >= MAX_REF_BYTES:
            raise DiscoveryDeferred("repository tag lookup exceeded the output limit")
        if status:
            stderr.seek(0)
            detail = stderr.read(4096).decode("utf-8", "replace").strip()
            raise RuntimeError(f"tag lookup failed ({status}): {detail}")
        stdout.seek(0)
        return refs_from_output(stdout.read().decode("utf-8"), module)


def make_plan(catalog, fetch):
    packages = catalog.get("packages")
    if not isinstance(packages, list):
        raise ValueError("catalog has no packages array")
    result = {"schema": 1, "modules": []}
    failed = False
    for package in packages:
        if package.get("distribution") != "GitHub":
            continue
        module = package.get("module")
        entry = {"module": module, "repo": package.get("repo"), "name": package.get("name"),
                 "description": package.get("description"), "readme_markdown": package.get("readme_markdown"),
                 "versions": []}
        result["modules"].append(entry)
        try:
            if not isinstance(module, str):
                raise ValueError("module path is missing")
            entry["versions"] = fetch(module)
            entry["latest"] = entry["versions"][0]["tag"] if entry["versions"] else None
            entry["discovery"] = {"status": "complete"}
        except DiscoveryDeferred as error:
            entry["latest"] = None
            entry["discovery"] = {"status": "deferred", "reason": str(error)}
        except (ValueError, RuntimeError, OSError, UnicodeError) as error:
            entry["latest"] = None
            entry["discovery"] = {"status": "failed", "reason": str(error)}
            failed = True
    select_plan_versions(result)
    return result, failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("catalog", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        catalog = json.loads(args.catalog.read_text())
        with tempfile.TemporaryDirectory(prefix="iyi-docs-discover-") as home:
            plan, failed = make_plan(catalog, lambda module: list_remote(module, home))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".docs-plan-", dir=args.output.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(plan, stream, separators=(",", ":"))
                stream.write("\n")
            os.replace(name, args.output)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"docs discovery: {error}", file=sys.stderr)
        return 1
    print(f"docs discovery: {len(plan['modules'])} modules; "
          f"{sum(len(module['versions']) for module in plan['modules'])} tags; "
          f"{sum(module['discovery']['status'] == 'failed' for module in plan['modules'])} failed lookups")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
