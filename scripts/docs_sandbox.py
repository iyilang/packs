#!/usr/bin/env python3
"""Fetch one tag or run a documentation build or import check in a container.

Fetch has no network of its own. Its only route out is a host-side proxy that
allows github.com over HTTPS, pins each connection to validated public
addresses, and refuses every other destination (see docs_egress.py). Builds and
checks get a read-only input directory and no network. Their writable
filesystem is tmpfs.
"""
import json
import os
import re
import selectors
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import nullcontext
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from docs_discover import SHA, parse_module, parse_version
from docs_egress import EgressProxy

MAX_STDOUT = 32 * 1024 * 1024
MAX_STDERR = 64 * 1024
TIMEOUTS = {"fetch": 300, "doc": 300, "check": 120}
IMAGE = re.compile(r"(?:sha256:[0-9a-f]{64}|[a-zA-Z0-9][a-zA-Z0-9._/:-]*@sha256:[0-9a-f]{64})\Z")


def command(docker, image, workspace, action, name, module="", tag="", alias="", expected="", *, egress_dir=None):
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
        if egress_dir is None:
            raise ValueError("fetch requires an isolated egress proxy")
        egress = Path(egress_dir)
        if egress.is_symlink() or not egress.is_dir() or "," in str(egress) or "\n" in str(egress):
            raise ValueError("invalid egress socket directory")
        script = (
            'mkdir -p /work/home /work/cache /work/consumer || exit 121; '
            'socat TCP-LISTEN:3128,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/egress/proxy.sock >/dev/null 2>&1 & relay=$!; '
            'trap \'code=$?; kill -0 "$relay" 2>/dev/null || code=121; kill "$relay" 2>/dev/null || :; exit "$code"\' EXIT; '
            'retries=0; until [ "$(printf "IYI_DOCS_PROXY_HEALTH\\n" | timeout 1 socat - TCP:127.0.0.1:3128 2>/dev/null)" = IYI_DOCS_PROXY_READY ]; do '
            'kill -0 "$relay" 2>/dev/null || exit 121; retries=$((retries+1)); '
            '[ "$retries" -lt 30 ] || exit 121; sleep 0.1; done; '
            'echo "IYI_DOCS_FETCH_STARTED" >&2; '
            'git clone --quiet --depth=1 --branch "$3" -- "$6" /work/source || exit 43; '
            'actual=$(git -C /work/source rev-parse --verify HEAD) || exit 43; '
            '[ "$actual" = "$5" ] || { echo "tag changed during fetch" >&2; exit 44; }; '
            'git -C /work/source show -s --format=%cI HEAD > /work/tag-date || exit 43; '
            'if [ ! -f /work/source/iyi.mod ]; then '
            'echo "IYI_DOCS_NO_MANIFEST $(cat /work/tag-date)" >&2; exit 42; fi; '
            'rm -rf /work/source/.git; '
            'printf "module example.test/docs-consumer\\n" > /work/consumer/iyi.mod; '
            'cd /work/consumer; iyi get "$2@$3" --as "$4" >&2 || exit 45; '
            'resolved="/work/cache/mod/$2@$3"; test -d "$resolved" || exit 45; '
            'diff -qr /work/source "$resolved" >/dev/null || { diff -qr /work/source "$resolved" >&2 || :; echo "tag changed during dependency fetch" >&2; exit 46; }; '
            'tar -C /work -czf - source cache consumer tag-date || exit 47'
        )
    else:
        script = (
            '(cp -RP /input/. /work/ && mkdir -p /work/home /work/no-mirror && '
            'if [ "$1" = doc ]; then cd /work/source; else cd /work/consumer; fi) '
            '2>/work/setup-errors || { echo "docs sandbox: input setup failed" >&2; exit 121; }; '
            'if [ "$1" = doc ]; then cd /work/source; else cd /work/consumer; fi; '
            'echo "IYI_DOCS_COMPILER_STARTED" >&2; '
            # iyi's own exit codes 124 and 125 become 1. Shell codes 126 and 127 mean iyi could not run, so they become 125, the launcher's own code, and stop the run.
            'status=0; '
            'if [ "$1" = doc ]; then iyi doc --json . || status=$?; else iyi check docs-check.iyi || status=$?; fi; '
            'if [ "$status" -eq 124 ] || [ "$status" -eq 125 ]; then status=1; fi; '
            'if [ "$status" -eq 126 ] || [ "$status" -eq 127 ]; then status=125; fi; '
            'exit "$status"'
        )
    args = [
        docker, "run", "--pull=never", "--name", name,
        "--network", "none", "--read-only",
        "--tmpfs", "/work:rw,exec,nosuid,size=768m,mode=1777",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=128m,mode=1777",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", "65534:65534", "--pids-limit", "256",
        "--memory", "2g", "--memory-swap", "2g", "--cpus", "2",
    ]
    if action == "fetch":
        args += ["--mount", f"type=bind,source={egress.resolve()},destination=/egress,readonly"]
    else:
        args += ["--mount", f"type=bind,source={root},destination=/input,readonly"]
        args += ["--env", "IYI_MOD_MIRROR=/work/no-mirror"]
    env = [
        "HOME=/work/home", "IYI_CACHE_DIR=/work/cache", "PATH=/opt/iyi/bin:/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_TERMINAL_PROMPT=0",
        "GIT_ASKPASS=/bin/false", "SSH_ASKPASS=/bin/false", "GIT_ALLOW_PROTOCOL=https",
    ]
    proxy = "http://127.0.0.1:3128" if action == "fetch" else ""
    for variable in ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy"):
        value = proxy if variable in ("http_proxy", "https_proxy") else ""
        env.extend((f"{variable}={value}", f"{variable.upper()}={value}"))
    git_config = [
        ("credential.helper", ""), ("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"),
        ("protocol.allow", "never"), ("protocol.https.allow", "always"),
        ("http.proxy", proxy), ("http.followRedirects", "initial"),
        ("url.iyi-denied://.insteadOf", "https://"),
        ("url.https://github.com/.insteadOf", "https://github.com/"),
        ("submodule.recurse", "false"),
    ]
    env.append(f"GIT_CONFIG_COUNT={len(git_config)}")
    for index, (key, value) in enumerate(git_config):
        env.extend((f"GIT_CONFIG_KEY_{index}={key}", f"GIT_CONFIG_VALUE_{index}={value}"))
    for entry in env:
        args += ["--env", entry]
    args += [image, "/bin/sh", "-eu", "-c", script, "docs-sandbox", action]
    if action == "fetch":
        args += [module, tag, alias, expected, f"https://github.com/{owner}/{repo}.git"]
    return args


def run(image, workspace, action, module="", tag="", alias="", expected="", *, stdout_sink=None):
    captured = {"stdout": bytearray(), "stderr": bytearray()}
    sizes = {"stdout": 0, "stderr": 0}
    limits = {"stdout": 64 * 1024 * 1024 if action == "fetch" else MAX_STDOUT, "stderr": MAX_STDERR}
    docker = shutil.which("docker")
    if not docker:
        return 125, b"", b"docs sandbox: docker is required; no unsandboxed build is available\n"
    name = "iyi-docs-" + uuid.uuid4().hex
    try:
        with tempfile.TemporaryDirectory(prefix="iyi-docs-docker-") as config:
            env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": config}
            if os.environ.get("DOCKER_HOST"):
                env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
            with (EgressProxy() if action == "fetch" else nullcontext()) as proxy:
                args = command(docker, image, workspace, action, name, module, tag, alias, expected,
                               egress_dir=Path(proxy.socket_path).parent if proxy else None)
                args = [docker, "--config", config, *args[1:]]
                process = None
                selector = selectors.DefaultSelector()
                failure = None
                internal_error = None
                state = None
                try:
                    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                               stderr=subprocess.PIPE, env=env)
                    deadline = time.monotonic() + TIMEOUTS[action]
                    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
                    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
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
                            stream = key.data
                            available = max(0, limits[stream] - sizes[stream])
                            sizes[stream] += len(data)
                            bounded = data[:available]
                            if stream == "stdout" and stdout_sink is not None:
                                stdout_sink.write(bounded)
                            else:
                                captured[stream].extend(bounded)
                            if sizes[stream] > limits[stream]:
                                failure = f"sandbox {stream} exceeded its output limit"
                                break
                        if failure:
                            break
                    if failure and process.poll() is None:
                        process.kill()
                    process.wait(timeout=5)
                    if failure:
                        # stderr can already contain the start marker even when stdout
                        # is the first ready descriptor to exceed its budget.
                        os.set_blocking(process.stderr.fileno(), False)
                        while len(captured["stderr"]) < limits["stderr"]:
                            try:
                                data = os.read(process.stderr.fileno(), limits["stderr"] - len(captured["stderr"]))
                            except BlockingIOError:
                                break
                            if not data:
                                break
                            captured["stderr"].extend(data)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    internal_error = f"docs sandbox launcher: {error}"
                finally:
                    selector.close()
                    if process is not None:
                        if process.poll() is None:
                            process.kill()
                            process.wait()
                        process.stdout.close()
                        process.stderr.close()
                    try:
                        if process is not None:
                            inspected = subprocess.run(
                                [docker, "--config", config, "inspect", "--format", "{{json .State}}", name],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=10, check=False, env=env,
                            )
                            if inspected.returncode:
                                internal_error = "docs sandbox: container state unavailable"
                            else:
                                state = json.loads(inspected.stdout)
                                if (not isinstance(state, dict) or not isinstance(state.get("Running"), bool)
                                        or type(state.get("ExitCode")) is not int
                                        or not isinstance(state.get("OOMKilled"), bool)
                                        or not isinstance(state.get("Error"), str)):
                                    internal_error = "docs sandbox: invalid container state"
                                elif state["Error"]:
                                    internal_error = "docs sandbox: container runtime error"
                                elif not failure and (state["Running"] or state["ExitCode"] != process.returncode):
                                    internal_error = "docs sandbox: launcher and container state disagree"
                    except (OSError, ValueError, subprocess.SubprocessError) as error:
                        internal_error = f"docs sandbox inspect: {error}"
                    try:
                        removed = subprocess.run(
                            [docker, "--config", config, "rm", "--force", name],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10, check=False, env=env,
                        )
                        if state is not None and removed.returncode:
                            internal_error = "docs sandbox: failed to remove container"
                    except (OSError, subprocess.SubprocessError) as error:
                        internal_error = f"docs sandbox cleanup: {error}"
                stderr = bytes(captured["stderr"])
                if internal_error:
                    return 125, bytes(captured["stdout"]), stderr + (internal_error + "\n").encode()
                marker = b"IYI_DOCS_FETCH_STARTED\n" if proxy else b"IYI_DOCS_COMPILER_STARTED\n"
                if not failure and marker not in stderr:
                    return 125, bytes(captured["stdout"]), stderr + b"docs sandbox: start marker missing\n"
                if state["OOMKilled"]:
                    stderr += b"IYI_DOCS_OOM_KILLED\n"
                if proxy:
                    if not proxy.healthy or process.returncode == 121:
                        return 125, bytes(captured["stdout"]), stderr + b"docs sandbox: egress isolation failed\n"
                    kinds = {event["kind"] for event in proxy.log}
                    denied = "denied" in kinds or b"transport 'iyi-denied' not allowed" in stderr
                    if denied:
                        stderr += b"IYI_DOCS_FETCH_DENIED_ORIGIN\n"
                    if kinds & {"busy", "budget"}:
                        stderr += b"IYI_DOCS_FETCH_PROXY_BUDGET\n"
                    if ("upstream_error" in kinds or
                            (process.returncode in (43, 45) and not denied and not kinds & {"busy", "budget"})):
                        stderr += b"IYI_DOCS_FETCH_UPSTREAM_ERROR\n"
                    if b"Failed to connect to 127.0.0.1 port 3128" in stderr:
                        return 125, bytes(captured["stdout"]), stderr + b"docs sandbox: egress relay unavailable\n"
                if failure:
                    return 124, bytes(captured["stdout"]), stderr + (failure + "\n").encode()
                if process.returncode < 0:
                    return 125, bytes(captured["stdout"]), stderr + b"docs sandbox launcher terminated\n"
                return process.returncode, bytes(captured["stdout"]), stderr
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        return 125, bytes(captured["stdout"]), bytes(captured["stderr"]) + f"docs sandbox: {error}\n".encode()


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
