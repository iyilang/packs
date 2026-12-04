#!/usr/bin/env python3
"""Fetch one tag or run a documentation build or import check in a container.

Fetch gets network access but no host mount or credentials. Builds and checks
get a read-only workspace and no network. Their writable filesystem is tmpfs.
"""
import os
import re
import selectors
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from docs_discover import SHA, parse_module, parse_version

MAX_STDOUT = 32 * 1024 * 1024
MAX_STDERR = 64 * 1024
TIMEOUTS = {"fetch": 300, "doc": 300, "check": 120}
IMAGE = re.compile(r"(?:sha256:[0-9a-f]{64}|[a-zA-Z0-9][a-zA-Z0-9._/:-]*@sha256:[0-9a-f]{64})\Z")


def command(docker, image, workspace, action, name, module="", tag="", alias="", expected=""):
    if not IMAGE.fullmatch(image):
        raise ValueError("sandbox image must be an immutable sha256 image reference")
    if action not in TIMEOUTS:
        raise ValueError("action must be fetch, doc or check")
    original = Path(workspace)
    if original.is_symlink():
        raise ValueError("workspace must not be a symlink")
    root = original.resolve(strict=True)
    marker = root / ".docs-build-workspace"
    if not root.is_dir() or marker.is_symlink() or not marker.is_file():
        raise ValueError("workspace is not a docs builder workspace")
    for child in ("source", "cache", "consumer"):
        entry = root / child
        if entry.is_symlink() or not entry.is_dir():
            raise ValueError(f"workspace {child} must be a directory")
    if action == "check":
        check = root / "consumer" / "docs-check.iyi"
        if check.is_symlink() or not check.is_file():
            raise ValueError("workspace has no regular import-check file")
    # Docker's --mount syntax treats commas as separators. Refuse an ambiguous
    # path rather than letting it add mount options.
    if "," in str(root) or "\n" in str(root):
        raise ValueError("workspace path cannot be represented as a bind mount")
    if action == "fetch":
        owner, repo, major = parse_module(module)
        version = parse_version(tag)
        if not version or (major is not None and version[0][0] != major) or (major is None and version[0][0] > 1):
            raise ValueError("tag does not belong to this module")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", alias) or alias == "std":
            raise ValueError("invalid consumer alias")
        if not SHA.fullmatch(expected):
            raise ValueError("invalid expected commit")
        script = (
            'mkdir -p /work/home /work/cache /work/consumer; '
            'git -c credential.helper= -c core.hooksPath=/dev/null clone --quiet --depth=1 --branch "$3" -- "$6" /work/source; '
            'actual=$(git -C /work/source rev-parse --verify HEAD); '
            '[ "$actual" = "$5" ] || { echo "tag changed during fetch" >&2; exit 1; }; '
            'git -C /work/source show -s --format=%cI HEAD > /work/tag-date; '
            'if [ ! -f /work/source/iyi.mod ]; then '
            'echo "IYI_DOCS_NO_MANIFEST $(cat /work/tag-date)" >&2; exit 42; fi; '
            'rm -rf /work/source/.git; '
            'printf "module example.test/docs-consumer\\n" > /work/consumer/iyi.mod; '
            'cd /work/consumer; iyi get "$2@$3" --as "$4" >&2; '
            'resolved="/work/cache/mod/$2@$3"; test -d "$resolved"; '
            'diff -qr /work/source "$resolved" >/dev/null || { echo "tag changed during dependency fetch" >&2; exit 1; }; '
            'tar -C /work -czf - source cache consumer tag-date'
        )
    else:
        script = (
            'cp -RP /input/. /work/; mkdir -p /work/home /work/no-mirror; '
            'if [ "$1" = doc ]; then cd /work/source; else cd /work/consumer; fi; '
            'echo "IYI_DOCS_COMPILER_STARTED" >&2; '
            'if [ "$1" = doc ]; then exec iyi doc --json .; else exec iyi check docs-check.iyi; fi'
        )
    args = [
        docker, "run", "--rm", "--name", name,
        "--network", "bridge" if action == "fetch" else "none", "--read-only",
        "--tmpfs", "/work:rw,exec,nosuid,size=768m,mode=1777",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=128m,mode=1777",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--pids-limit", "256",
        "--memory", "2g", "--memory-swap", "2g", "--cpus", "2",
    ]
    if action != "fetch":
        args += ["--mount", f"type=bind,source={root},destination=/input,readonly"]
        args += ["--env", "IYI_MOD_MIRROR=/work/no-mirror"]
    args += [
        "--env", "HOME=/work/home", "--env", "IYI_CACHE_DIR=/work/cache",
        "--env", "GIT_CONFIG_NOSYSTEM=1", "--env", "GIT_CONFIG_GLOBAL=/dev/null",
        "--env", "GIT_TERMINAL_PROMPT=0", "--env", "PATH=/opt/iyi/bin:/usr/bin:/bin",
        image, "/bin/sh", "-eu", "-c", script, "docs-sandbox", action,
    ]
    if action == "fetch":
        args += [module, tag, alias, expected, f"https://github.com/{owner}/{repo}.git"]
    return args


def run(image, workspace, action, module="", tag="", alias="", expected="", *, stdout_sink=None):
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker is required; no unsandboxed build is available")
    name = "iyi-docs-" + uuid.uuid4().hex
    args = command(docker, image, workspace, action, name, module, tag, alias, expected)
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    sizes = {"stdout": 0, "stderr": 0}
    limits = {"stdout": 64 * 1024 * 1024 if action == "fetch" else MAX_STDOUT, "stderr": MAX_STDERR}
    deadline = time.monotonic() + TIMEOUTS[action]
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    failure = None
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                failure = "sandbox timed out"
                break
            for key, _ in selector.select(min(remaining, 1)):
                data = os.read(key.fileobj.fileno(), 65536)
                if not data:
                    selector.unregister(key.fileobj)
                    continue
                sizes[key.data] += len(data)
                if sizes[key.data] > limits[key.data]:
                    failure = f"sandbox {key.data} exceeded its output limit"
                    break
                if key.data == "stdout" and stdout_sink is not None:
                    stdout_sink.write(data)
                else:
                    captured[key.data].extend(data)
            if failure:
                break
        if failure:
            process.kill()
        process.wait(timeout=5)
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdout.close()
        process.stderr.close()
        # This is only the uniquely named container from this invocation.
        subprocess.run([docker, "rm", "--force", name], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=False)
    if failure:
        return 125, b"", failure.encode() + b"\n"
    return process.returncode, bytes(captured["stdout"]), bytes(captured["stderr"])


def main():
    if len(sys.argv) not in (4, 8) or (sys.argv[3] == "fetch") != (len(sys.argv) == 8):
        print("usage: docs_sandbox.py IMAGE WORKSPACE doc|check | IMAGE WORKSPACE fetch MODULE TAG ALIAS COMMIT", file=sys.stderr)
        return 2
    try:
        status, stdout, stderr = run(*sys.argv[1:])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"docs sandbox: {error}", file=sys.stderr)
        return 125
    sys.stdout.buffer.write(stdout)
    sys.stderr.buffer.write(stderr)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
