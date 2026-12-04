#!/usr/bin/env python3
"""Build every discovered community tag, leaving the active store untouched."""
import argparse
import hashlib
import json
import os
import subprocess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_build
from docs_discover import SHA, parse_module, parse_version


def alias_for(module, tag, lines):
    result = subprocess.run([str(lines)], env={"PATH": os.defpath, "DOCS_PACKAGE": module, "DOCS_VERSION": tag},
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=30, check=True)
    value = json.loads(result.stdout)["alias"]
    if not isinstance(value, str) or not value:
        raise ValueError("import helper returned no alias")
    return value


def result_id(module, tag, commit, compiler, image):
    return hashlib.sha256("\0".join((module, tag, commit, compiler, image)).encode()).hexdigest()


def build_plan(plan, results, image, compiler, lines):
    if plan.get("schema") != 1 or not isinstance(plan.get("modules"), list):
        raise ValueError("invalid discovery plan")
    results.mkdir(parents=True, exist_ok=True)
    total = built = reused = 0
    for package in plan["modules"]:
        module = package["module"]
        parse_module(module)
        if package.get("discovery", {}).get("status") != "complete":
            raise ValueError(f"tag discovery is incomplete for {module}")
        for item in package["versions"]:
            tag, commit = item["tag"], item["object"]
            if not parse_version(tag) or not SHA.fullmatch(commit):
                raise ValueError("invalid discovered tag or commit")
            total += 1
            output = results / result_id(module, tag, commit, compiler, image)
            if output.exists():
                record = json.loads((output / "record.json").read_text())
                if record.get("tag") != tag or record.get("commit") != commit:
                    raise ValueError("existing build result identity mismatch")
                if record.get("docs", {}).get("status") == "built" and not (output / "exports.json").is_file():
                    raise ValueError("existing build result has no export")
                reused += 1
                continue
            docs_build.build(image, module, tag, commit, alias_for(module, tag, lines), compiler, lines, output)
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
        plan = json.loads(args.plan.read_text())
        total, built, reused = build_plan(plan, args.results, args.image, args.compiler, args.lines_command)
    except (OSError, ValueError, RuntimeError, KeyError, json.JSONDecodeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"docs catalog: {error}\n")
    print(f"docs catalog: {total} tags, {built} built, {reused} reused")


if __name__ == "__main__":
    main()
