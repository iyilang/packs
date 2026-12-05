#!/usr/bin/env python3
"""Prove the documentation launcher against the pinned sandbox image on Linux.

Run only from an isolated Linux CI job without credentials. The proof starts a
loopback endpoint on the Docker bridge gateway, observes each live container
while the real launcher runs, and removes every container it names. A missing
observation fails the proof; nothing is recorded as passing by default.

Redirects: GitHub does not redirect to another host, and the proxy refuses every CONNECT except github.com:443. The only redirect coverage is the proxy unit test in scripts/test_docs_egress.py, which uses a fake upstream. The iyi-driven denial replaces only the fetch script after -c; the launcher's argv, environment, git config, markers and cleanup still run.
"""
import argparse
from dataclasses import dataclass
import hashlib
import inspect
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import docs_build
import docs_catalog_build
import docs_publication
import docs_egress
import docs_sandbox as sandbox

FIXTURE = Path(__file__).resolve().parent.parent / "spec" / "fixtures" / "docs-sandbox"
COMPILER = "0.22.0"
PACKAGE = "github.com/iyilang/miyrate"
PACKAGE_TAG = "v0.2.0"
PACKAGE_COMMIT = "7e78bc716c03161216ca0fbac962476c1fe09605"
DUMMY_ENV = "IYI_DOCS_SANDBOX_DUMMY_SECRET"
UNPRIVILEGED = "65534:65534"
GIB = 1024 ** 3
COMPILER_MARKER = b"IYI_DOCS_COMPILER_STARTED\n"
FETCH_MARKER = b"IYI_DOCS_FETCH_STARTED\n"
DENIED_MARKER = b"IYI_DOCS_FETCH_DENIED_ORIGIN\n"
PROBES = {
    "CompileTimeMarkerOk", "WorkWritableOk", "EnvironmentIsolatedOk", "HostFileIsolatedOk",
    "DockerSocketIsolatedOk", "NonRootOk", "NoRoutesOk", "Item",
}


def require(condition, message):
    if not condition:
        raise AssertionError(message)


FAILURES = []


def run_step(label, function, *args):
    """Run one group of observations. A failure is recorded, and the remaining groups still run."""
    try:
        function(*args)
    except Exception as error:
        FAILURES.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAIL {label}: {type(error).__name__}: {error}", flush=True)


def counter(text, key):
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == key:
            return int(parts[1])
    raise AssertionError(f"cgroup counter {key} is missing")


class Endpoint(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        body = b"sandbox endpoint reached\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class Running:
    """One real launcher run on a worker thread, with the container it named."""

    def __init__(self, thread, outcome, name):
        self.thread = thread
        self.outcome = outcome
        self.name = name

    def finish(self, proof, timeout):
        self.thread.join(timeout)
        if self.thread.is_alive():
            proof.docker_cli("rm", "--force", self.name, check=False)
            self.thread.join(30)
            raise AssertionError(f"{self.name} did not finish within {timeout}s")
        if "error" in self.outcome:
            raise self.outcome["error"]
        proof.container_gone(self.name)
        return self.outcome["result"]

    def abandon(self, proof):
        if self.thread.is_alive():
            proof.docker_cli("rm", "--force", self.name, check=False)
        self.thread.join(30)


class Proof:
    """Holds the image, records every container name, and removes them on exit."""

    def __init__(self, image):
        self.image = image
        self.docker = shutil.which("docker")
        require(self.docker is not None, "docker is required")
        self.home = Path(tempfile.mkdtemp(prefix="iyi-docs-proof-home-"))
        self.env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(self.home)}
        if os.environ.get("DOCKER_HOST"):
            self.env["DOCKER_HOST"] = os.environ["DOCKER_HOST"]
        self.names = []
        self.fetch_transform = None
        self._original_command = sandbox.command

    def __enter__(self):
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", self.image) is not None, "the image must be a local sha256 ID")
        actual = self.docker_cli("image", "inspect", "--format", "{{.Id}}", self.image).stdout.decode().strip()
        require(actual == self.image, "the image ID does not resolve to a local image")
        sandbox.command = self._recording_command
        return self

    def __exit__(self, *_):
        sandbox.command = self._original_command
        for name in self.names:
            self.docker_cli("rm", "--force", name, check=False)
        shutil.rmtree(self.home, ignore_errors=True)

    def _recording_command(self, docker, image, workspace, action, name, *args, **kwargs):
        argv = self._original_command(docker, image, workspace, action, name, *args, **kwargs)
        if action == "fetch" and self.fetch_transform is not None:
            shell = argv.index("/bin/sh")
            require(argv[shell + 1:shell + 3] == ["-eu", "-c"], "unexpected launcher argv shape")
            argv[shell + 3] = self.fetch_transform(argv[shell + 3])
        self.names.append(name)
        return argv

    def docker_cli(self, *args, check=True, timeout=60):
        result = subprocess.run([self.docker, *args], env=self.env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        require(not check or result.returncode == 0,
                f"docker {args[0]} failed: {result.stderr.decode(errors='replace')[-400:]}")
        return result

    def execute(self, name, *command, check=False, timeout=120):
        result = self.docker_cli("exec", "--user", UNPRIVILEGED, name, *command, check=False, timeout=timeout)
        require(not check or result.returncode == 0,
                f"exec {command[0]} failed in {name}: {result.stderr.decode(errors='replace')[-400:]}")
        return result

    def inspect(self, name):
        return json.loads(self.docker_cli("inspect", name).stdout)[0]

    def container_gone(self, name):
        result = self.docker_cli("inspect", name, check=False)
        require(result.returncode != 0 and b"no such" in result.stderr.lower(), f"container {name} was not removed")

    def launch(self, workspace, action, *args, **kwargs):
        before = len(self.names)
        status, output, error = sandbox.run(self.image, workspace, action, *args, **kwargs)
        require(len(self.names) == before + 1, f"launcher did not name its {action} container")
        name = self.names[-1]
        inspected = self.docker_cli("inspect", "--format", "{{json .State}}", name, check=False)
        if inspected.returncode == 0 or b"no such" not in inspected.stderr.lower():
            raise AssertionError(
                f"container {name} was not removed after the {action} launch: "
                f"launcher status {status}, launcher stderr tail {error[-400:]!r}, "
                f"inspect return code {inspected.returncode}, "
                f"inspect stdout tail {inspected.stdout[-400:]!r}, "
                f"inspect stderr tail {inspected.stderr[-400:]!r}")
        return status, output, error

    def launch_async(self, workspace, action, *args, **kwargs):
        before = len(self.names)
        outcome = {}

        def worker():
            try:
                outcome["result"] = sandbox.run(self.image, workspace, action, *args, **kwargs)
            except BaseException as error:
                outcome["error"] = error

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        deadline = time.monotonic() + 30
        while len(self.names) == before and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        require(len(self.names) == before + 1, f"launcher did not start its {action} container")
        return Running(thread, outcome, self.names[-1])

    def wait_for_file(self, running, path, timeout=120):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.execute(running.name, "test", "-f", path).returncode == 0:
                return
            if not running.thread.is_alive():
                raise AssertionError(f"launcher ended before {path}: {running.outcome.get('result') or running.outcome.get('error')}")
            time.sleep(0.2)
        raise AssertionError(f"{path} never appeared in {running.name}")


@dataclass
class Harness:
    gateway: str
    port: int
    token: str
    endpoint: object
    canary: Path
    workspace: Path


def bridge_gateway(proof):
    network = json.loads(proof.docker_cli("network", "inspect", "bridge").stdout)[0]
    for entry in network["IPAM"]["Config"] or []:
        gateway = entry.get("Gateway", "")
        if gateway and ipaddress.ip_address(gateway).version == 4:
            return gateway
    raise AssertionError("the default bridge has no IPv4 gateway")


def prepare_workspace(scratch, canary):
    root = scratch / "input"
    root.mkdir(mode=0o755)
    shutil.copytree(FIXTURE / "source", root / "source")
    shutil.copytree(FIXTURE / "consumer", root / "consumer")
    shutil.copytree(FIXTURE / "source", root / "cache" / "mod" / "github.com" / "example" / "probe@v1.0.0")
    (root / ".docs-build-workspace").write_text("")
    (root / "probe-mode").write_text("doc\n")
    (root / "probe-canary-path").write_text(f"{canary}\n")
    for path in (root, *root.rglob("*")):
        path.chmod(0o755 if path.is_dir() else 0o644)
    # 0777 lets the uid-65534 control write here. The launcher binds the input
    # read-only, so the sandbox write probes fail on the mount alone.
    (root / "source").chmod(0o777)
    return root


def controls(proof, h):
    """Positive control: a writable bind and a bridge route reach the inert endpoint."""
    name = "iyi-docs-control-" + uuid.uuid4().hex
    proof.names.append(name)
    script = ('printf control > /input/source/probe-control-write && '
              'printf control > /var/tmp/iyi-docs-control-write && '
              'exec curl --noproxy "*" --max-time 8 --fail --silent "$1"')
    result = proof.docker_cli(
        "run", "--rm", "--pull=never", "--name", name, "--network", "bridge", "--user", UNPRIVILEGED,
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--mount", f"type=bind,source={h.workspace},destination=/input",
        proof.image, "/bin/sh", "-ec", script, "control", f"http://{h.gateway}:{h.port}/{h.token}",
        check=False, timeout=180)
    require(result.returncode == 0 and result.stdout == b"sandbox endpoint reached\n",
            f"positive control did not reach the inert endpoint: {result.stderr.decode(errors='replace')[-400:]}")
    written = h.workspace / "source" / "probe-control-write"
    require(written.read_text() == "control", "the writable positive control did not write")
    written.unlink()
    require(h.endpoint.requests == [f"/{h.token}"], "the inert endpoint did not record the positive control")
    print("PASS control: writable input, writable root and inert endpoint detected", flush=True)


def memory_ceiling(proof):
    """Docker's 2 GiB ceiling, measured on a container with the launcher's flags.

    The allocation runs in its own container, not beside the held compile: the
    kernel OOM-kills it, which ends that container, as the launcher expects.
    """
    name = "iyi-docs-memory-" + uuid.uuid4().hex
    proof.names.append(name)
    run = proof.docker_cli(
        "run", "--name", name, "--pull=never", "--network", "none", "--read-only",
        "--tmpfs", "/work:rw,exec,nosuid,size=768m,mode=1777",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=128m,mode=1777",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", UNPRIVILEGED,
        "--pids-limit", "256", "--memory", "2g", "--memory-swap", "2g", "--cpus", "2",
        proof.image, "timeout", "240", "awk",
        'BEGIN { for (i = 0; i < 3000000; i++) a[i] = sprintf("%1000s", ""); print "survived" }',
        check=False, timeout=300)
    state = json.loads(proof.docker_cli("inspect", "--format", "{{json .State}}", name).stdout)
    require(run.returncode == 137 and b"survived" not in run.stdout and state["Running"] is False,
            f"memory.max did not kill an allocation past 2 GiB: exit {run.returncode}, "
            f"state {state}, stderr {run.stderr.decode(errors='replace')[-300:]!r}")
    print(f"PASS resource: memory.max killed an allocation past 2 GiB (exit {run.returncode}, "
          f"OOMKilled {state.get('OOMKilled')})", flush=True)
    proof.docker_cli("rm", "--force", name, check=False)


def observe_live(proof, h, name):
    """Check configured and kernel-enforced ceilings while the real launcher runs."""
    info = proof.inspect(name)
    host, state = info["HostConfig"], info["State"]
    require(state["Running"] and not state["OOMKilled"], "the documentation container is not running cleanly")
    require(info["Config"]["User"] == UNPRIVILEGED, "the documentation container runs as the wrong identity")
    require(host["NetworkMode"] == "none" and host["ReadonlyRootfs"] is True,
            "network or root filesystem is not isolated")
    require(host["PidsLimit"] == 256, "pids limit is not 256")
    require(host["Memory"] == 2 * GIB and host["MemorySwap"] == 2 * GIB, "memory ceiling is not 2 GiB without swap")
    require(host["NanoCpus"] == 2_000_000_000, "CPU ceiling is not two CPUs")
    require("ALL" in host["CapDrop"] and "no-new-privileges" in host["SecurityOpt"], "privileges are not dropped")
    require(host["Tmpfs"].get("/work") == "rw,exec,nosuid,size=768m,mode=1777", "work tmpfs options changed")
    require(host["Tmpfs"].get("/tmp") == "rw,exec,nosuid,size=128m,mode=1777", "tmp tmpfs options changed")
    mounts = info["Mounts"]
    require(len(mounts) == 1 and mounts[0]["Destination"] == "/input" and mounts[0]["RW"] is False
            and Path(mounts[0]["Source"]).resolve() == h.workspace.resolve(),
            "the only mount must be the workspace, read-only, at /input")
    require(not any(item.startswith(DUMMY_ENV + "=") for item in info["Config"]["Env"]),
            "the host credential reached the container environment")

    def kernel(path):
        return proof.execute(name, "cat", path, check=True).stdout.decode().strip()

    require(kernel("/sys/fs/cgroup/pids.max") == "256", "kernel pids.max is not 256")
    require(kernel("/sys/fs/cgroup/memory.max") == str(2 * GIB), "kernel memory.max is not 2 GiB")
    require(kernel("/sys/fs/cgroup/memory.swap.max") == "0", "kernel swap limit is not zero")
    require(kernel("/sys/fs/cgroup/cpu.max") == "200000 100000", "kernel cpu.max is not two CPUs")

    # Enforcement: each ceiling must refuse or throttle real work, not only be configured.
    before = counter(kernel("/sys/fs/cgroup/pids.events"), "max")
    forks = proof.execute(name, "sh", "-c",
                          'i=0; while [ "$i" -lt 400 ]; do sleep 2 >/dev/null 2>&1 & i=$((i+1)); done; wait; echo "$i"',
                          timeout=180)
    refusal = forks.stderr.decode(errors="replace").strip()
    # The refused shell exits while its sleeping children still hold pids. Let them finish before the next exec.
    time.sleep(3)
    require(counter(kernel("/sys/fs/cgroup/pids.events"), "max") > before,
            f"pids.max never refused a fork: exit {forks.returncode} {refusal[-200:]!r}")
    print(f"PASS resource: pids.max refused a fork ({refusal.splitlines()[-1] if refusal else 'no stderr'})", flush=True)

    before = counter(kernel("/sys/fs/cgroup/cpu.stat"), "nr_throttled")
    proof.execute(name, "sh", "-c",
                  'for n in 1 2 3 4; do (i=0; while [ "$i" -lt 3000000 ]; do i=$((i+1)); done) & done; wait',
                  check=True, timeout=300)
    require(counter(kernel("/sys/fs/cgroup/cpu.stat"), "nr_throttled") > before,
            "cpu.max never throttled four busy processes")
    print("PASS resource: cpu.max throttled busy processes", flush=True)

    # Network: the namespace holds only loopback, and nothing reaches the endpoint, metadata or the internet.
    interfaces = proof.execute(name, "ls", "-1", "/sys/class/net", check=True).stdout.split()
    require(interfaces == [b"lo"], f"the network namespace has interfaces {interfaces}")
    for url in (f"http://{h.gateway}:{h.port}/{h.token}", "http://169.254.169.254/latest/meta-data/", "http://1.1.1.1/"):
        reached = proof.execute(name, "curl", "--noproxy", "*", "--silent", "--max-time", "4",
                                "--output", "/dev/null", url)
        require(reached.returncode != 0, f"the documentation container reached {url}")
    print("PASS network: inert endpoint, link-local metadata and general egress denied", flush=True)

    # Identity and filesystem, observed from outside the compiler.
    require(proof.execute(name, "id", "-u", check=True).stdout.strip() == b"65534", "identity is not uid 65534")
    require(proof.execute(name, "printenv", DUMMY_ENV).returncode != 0, "the dummy credential is visible in the container")
    require(proof.execute(name, "test", "-e", "/var/run/docker.sock").returncode != 0, "the docker socket is visible")
    require(proof.execute(name, "touch", "/work/probe-exec-write").returncode == 0, "/work is not writable")
    require(proof.execute(name, "touch", "/input/source/probe-exec-write").returncode != 0, "input is writable")
    require(proof.execute(name, "touch", "/var/tmp/probe-exec-write").returncode != 0, "the root filesystem is writable")
    require(h.canary.is_file(), "the host canary file was not created")
    require(proof.execute(name, "sh", "-c", f"cat {h.canary} >/dev/null 2>&1").returncode != 0,
            "the host canary file is readable from the container")
    print("PASS confinement: non-root, dummy env absent, docker socket absent, input and root readonly", flush=True)


def diagnose_helper(proof, name):
    """Run a copy of the built helper with probe-direct set, and print its own output and exit status.

    The copy skips the hold, so the held compile is unaffected. Diagnostic only: its outcome is printed, not required.
    """
    found = proof.execute(name, "sh", "-c", "find /tmp /work -maxdepth 3 -type f -perm -100 2>/dev/null", timeout=60)
    paths = found.stdout.decode(errors="replace").split()
    binaries = [path for path in paths if "observe" in path] or paths
    print(f"DIAG executables: {paths[:12]}", flush=True)
    if len(binaries) != 1:
        print("DIAG helper binary is not unique, so it was not run", flush=True)
        return
    copied = proof.execute(name, "sh", "-c",
                           f"cp {binaries[0]} /work/observe-copy && chmod 755 /work/observe-copy && touch /work/probe-direct",
                           timeout=60)
    if copied.returncode != 0:
        print(f"DIAG copy failed: {copied.stderr.decode(errors='replace')[-300:]}", flush=True)
        return
    proof.execute(name, "sh", "-c",
                  "timeout 60 /work/observe-copy >/work/diag.out 2>/work/diag.err; echo $? >/work/diag.rc", timeout=120)
    status = proof.execute(name, "cat", "/work/diag.rc").stdout.decode().strip()
    output = proof.execute(name, "cat", "/work/diag.out").stdout.decode(errors="replace")
    errors = proof.execute(name, "cat", "/work/diag.err").stdout.decode(errors="replace")
    print(f"DIAG direct helper exit {status}; stdout {output[-1500:]!r}; stderr {errors[-1500:]!r}", flush=True)


def diagnose_standalone(proof, h):
    """Build the helper with iyi build, then run it in a throwaway container, and print its own exit status and stderr.

    Diagnostic only: it never changes an observation, because the held compile and its probes run separately.
    """
    name = "iyi-docs-diagnose-" + uuid.uuid4().hex
    proof.names.append(name)
    script = ("mkdir -p /work/home /work/cache /work/no-mirror && cp -RP /input/. /work/ && cd /work/source && "
              "cp observe.cr observe_iyi.iyi && iyi build observe_iyi.iyi -o /work/observe >/work/build.out 2>/work/build.err; echo BUILD $?; "
              "tail -c 1500 /work/build.err; echo; "
              "touch /work/probe-direct && /work/observe >/work/run.out 2>/work/run.err; echo RUN $?; "
              "tail -c 1500 /work/run.out; echo; echo STDERR; tail -c 1500 /work/run.err")
    result = proof.docker_cli(
        "run", "--rm", "--pull=never", "--name", name, "--network", "none", "--read-only",
        "--tmpfs", "/work:rw,exec,nosuid,size=768m,mode=1777",
        "--tmpfs", "/tmp:rw,exec,nosuid,size=128m,mode=1777",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", UNPRIVILEGED,
        "--env", "HOME=/work/home", "--env", "IYI_CACHE_DIR=/work/cache", "--env", "IYI_MOD_MIRROR=/work/no-mirror",
        "--env", "PATH=/opt/iyi/bin:/usr/bin:/bin",
        "--mount", f"type=bind,source={h.workspace},destination=/input,readonly",
        proof.image, "/bin/sh", "-c", script, check=False, timeout=300)
    print(f"DIAG standalone exit {result.returncode}: {result.stdout.decode(errors='replace')[-2500:]}", flush=True)
    print(f"DIAG standalone stderr: {result.stderr.decode(errors='replace')[-1500:]}", flush=True)


def compilation(proof, h):
    h.workspace.chmod(0o700)
    try:
        status, _, error = proof.launch(h.workspace, "doc")
    finally:
        h.workspace.chmod(0o755)
    require(status == 125 and COMPILER_MARKER not in error
            and b"docs sandbox: input setup failed" in error
            and b"docs sandbox: start marker missing" in error,
            f"owner-only input was not refused before the compiler: {status} {error[-300:]!r}")
    print("PASS input: mode 0700 refused and container removed", flush=True)

    running = proof.launch_async(h.workspace, "doc")
    try:
        proof.wait_for_file(running, "/work/probe-ready")
        lines = proof.execute(running.name, "cat", "/work/probe-results", check=True).stdout.decode().splitlines()
        require(len(lines) == 7 and all(line.endswith("=Ok") for line in lines),
                f"confinement probes were not all Ok before the compile was released: {lines}")
        print("PASS probes: all seven confinement probes held before the compile was released", flush=True)
        marker = proof.execute(running.name, "cat", "/work/probe-executed", check=True)
        require(marker.stdout == b"macro executed", "compile-time side effect was not observed inside the container")
        require(not (h.workspace / "probe-executed").exists(), "compile-time side effect escaped into host input")
        print("PASS macro: side effect observed in container workdir and absent from host input", flush=True)
        observe_live(proof, h, running.name)
        diagnose_helper(proof, running.name)
        proof.execute(running.name, "touch", "/work/probe-release", check=True)
        status, raw, error = running.finish(proof, 300)
    finally:
        running.abandon(proof)
    require(status == 0 and COMPILER_MARKER in error, f"documentation build failed: {status} {error[-3000:]!r}")
    export = json.loads(raw)
    require(export.get("package") == "github.com/example/probe" and export.get("compiler") == COMPILER,
            "the export names the wrong package or compiler")
    types = set()
    for module in export.get("modules") or []:
        for entry in (module.get("api") or {}).get("types") or []:
            types.add(entry.get("name"))
    failed = sorted(name for name in types if name and name.endswith("Violation"))
    require(not failed, f"compile-time probes failed: {failed}")
    require(PROBES <= types, f"compile-time probe outcomes are missing: {sorted(PROBES - types)}")
    print("PASS docs: JSON contains compiler-executed macro and confinement markers", flush=True)

    (h.workspace / "probe-mode").write_text("check\n")
    status, _, error = proof.launch(h.workspace, "check")
    require(status == 0 and COMPILER_MARKER in error, f"the checked import failed: {status} {error[-400:]!r}")
    print("PASS import: real compiler checked fixture", flush=True)


def budgets(proof, h):
    """Real launcher ceilings: wall-clock timeout, stdout limit and stderr limit."""
    source = h.workspace / "source" / "probe.iyi"
    original_source = source.read_text()
    original_limits = (sandbox.TIMEOUTS["doc"], sandbox.MAX_STDOUT, sandbox.MAX_STDERR)
    try:
        sandbox.TIMEOUTS["doc"] = 90
        (h.workspace / "probe-mode").write_text("doc\n")
        running = proof.launch_async(h.workspace, "doc")
        try:
            proof.wait_for_file(running, "/work/probe-ready", timeout=60)
            status, _, error = running.finish(proof, 150)
        finally:
            running.abandon(proof)
        require(status == 124 and COMPILER_MARKER in error and b"sandbox timed out" in error,
                f"the timeout did not stop the held compile: {status} {error[-300:]!r}")
        print("PASS ceiling: held compile timed out and container was removed", flush=True)

        (h.workspace / "probe-mode").write_text("check\n")
        sandbox.MAX_STDOUT = 32
        status, output, error = proof.launch(h.workspace, "doc")
        require(status == 124 and len(output) == 32 and COMPILER_MARKER in error and b"stdout exceeded" in error,
                f"the stdout ceiling did not stop the compile: {status} {len(output)} {error[-300:]!r}")
        print("PASS ceiling: stdout limit enforced", flush=True)
        sandbox.MAX_STDOUT = original_limits[1]

        source.write_text("module probe\nthis is not valid iyi !!!\n")
        sandbox.MAX_STDERR = len(COMPILER_MARKER) + 1
        status, _, error = proof.launch(h.workspace, "doc")
        require(status == 124 and error.startswith(COMPILER_MARKER) and b"stderr exceeded" in error,
                f"the stderr ceiling did not stop the compile: {status} {error[-300:]!r}")
        print("PASS ceiling: stderr limit enforced", flush=True)
    finally:
        sandbox.TIMEOUTS["doc"], sandbox.MAX_STDOUT, sandbox.MAX_STDERR = original_limits
        source.write_text(original_source)


def fetch(proof, h):
    """Real dependency fetch of a pinned annotated tag, with denial and no direct route."""
    original = sandbox.EgressProxy
    entered = threading.Event()
    released = threading.Event()

    class HeldProxy(original):
        def __init__(self):
            super().__init__(connect=self._held_connect)

        def _held_connect(self, endpoint):
            entered.set()
            if not released.wait(180):
                raise TimeoutError("the fetch proof never released the allowed origin")
            return docs_egress.connect_address(endpoint)

    sandbox.EgressProxy = HeldProxy
    running = None
    entries = set()
    try:
        with tempfile.TemporaryFile() as archive:
            running = proof.launch_async(h.workspace, "fetch", PACKAGE, PACKAGE_TAG, "miyrate", PACKAGE_COMMIT,
                                         stdout_sink=archive)
            require(entered.wait(120), "the fetch never reached its allowed GitHub origin")
            print("PASS fetch: GitHub destination reached through proxy", flush=True)
            info = proof.inspect(running.name)
            require(info["State"]["Running"] and info["HostConfig"]["NetworkMode"] == "none",
                    "the fetch container is not networkless")
            mounts = info["Mounts"]
            require(len(mounts) == 1 and mounts[0]["Destination"] == "/egress" and mounts[0]["RW"] is False,
                    "the fetch container has an unexpected mount")
            for url in (f"https://{h.gateway}:{h.port}/{h.token}", "https://169.254.169.254:443/latest/meta-data/"):
                refused = proof.execute(running.name, "curl", "--silent", "--show-error", "--max-time", "8",
                                        "--connect-timeout", "3", "--proxy", "http://127.0.0.1:3128",
                                        "--output", "/dev/null", "--write-out", "%{http_connect}", url)
                require(refused.returncode != 0 and refused.stdout == b"403",
                        f"the proxy did not refuse {url}: {refused.stdout!r} {refused.stderr[-300:]!r}")
            direct = proof.execute(running.name, "curl", "--noproxy", "*", "--silent", "--max-time", "4",
                                   "--connect-timeout", "2", f"http://{h.gateway}:{h.port}/{h.token}")
            require(direct.returncode != 0, "the fetch container reached the inert endpoint directly")
            print("PASS fetch: disallowed endpoint and metadata denied through proxy, direct egress denied", flush=True)
            released.set()
            status, _, error = running.finish(proof, 360)
            require(status == 0 and FETCH_MARKER in error and DENIED_MARKER in error,
                    f"the fetch failed or its denial marker is missing: {status} {error[-600:]!r}")
            archive.seek(0)
            with tarfile.open(fileobj=archive, mode="r:gz") as tar:
                entries = {member.name.rstrip("/") for member in tar.getmembers()}
    finally:
        released.set()
        if running is not None:
            running.abandon(proof)
        sandbox.EgressProxy = original
    required_entries = {"source", "source/iyi.mod", "cache", f"cache/mod/{PACKAGE}@{PACKAGE_TAG}/iyi.mod",
                        "consumer", "consumer/iyi.mod", "tag-date"}
    require(required_entries <= entries, f"the fetch archive is missing {sorted(required_entries - entries)}")
    print("PASS fetch: pinned tag and resolved dependencies archived", flush=True)
    require(h.endpoint.requests == [f"/{h.token}"], "the fetch reached the disallowed inert endpoint")


def iyi_denied(proof, h):
    """iyi's own resolver refuses a non-GitHub origin inside the real fetch container config.

    Only the iyi get requirement in the production script changes. The launcher's argv, environment, git
    config, markers and cleanup still run, and nothing is fetched from GitHub.
    """
    before = list(h.endpoint.requests)
    # The production script with only its iyi get requirement changed; the relay and every other step stay.
    proof.fetch_transform = resolve_as("127.0.0.1/denied/fixture@v0.0.1")
    try:
        status, _, error = proof.launch(h.workspace, "fetch", PACKAGE, PACKAGE_TAG, "miyrate", PACKAGE_COMMIT)
    finally:
        proof.fetch_transform = None
    require(status not in (0, 124, 125),
            f"iyi accepted a denied origin or the launcher failed: {status} {error[-400:]!r}")
    require(b"transport 'iyi-denied' not allowed" in error and DENIED_MARKER in error,
            f"iyi did not refuse the denied origin through its transport: {error[-600:]!r}")
    require(h.endpoint.requests == before, "the denied origin reached the inert endpoint")
    print("PASS resolver: disallowed dependency refused with no endpoint connection", flush=True)


PRODUCTION_RESOLVE = 'iyi get "$2@$3" --as "$4" >&2 || exit 45'
PRODUCTION_DIFF = 'diff -qr /work/source "$resolved" >/dev/null ||'


def resolve_as(requirement):
    """Change only the requirement the production fetch script resolves.

    The relay, markers, git environment, exit shape and checks around it stay
    exactly as production writes them.
    """
    def transform(script):
        require(script.count(PRODUCTION_RESOLVE) == 1, "the production resolve line changed")
        return script.replace(PRODUCTION_RESOLVE, f'iyi get {requirement} --as "$4" >&2 || exit 45')
    return transform


def git_text(error):
    """The message a real failure printed, without the launcher's own markers."""
    return [line for line in error.decode(errors="replace").splitlines() if line and not line.startswith("IYI_DOCS_")]


def deterministic_fetch(proof, h):
    """Real fetch failures whose messages the trust side may record per tag.

    Each case runs the real launcher and prints the exact git or iyi text so
    scripts/test_docs_build.py can pin it. Nothing reaches the inert endpoint.
    """
    missing = f"github.com/iyilang/iyi-proof-missing-{uuid.uuid4().hex[:12]}"
    cases = [
        ("missing tag", PACKAGE, "v1.9.9", 43, None),
        ("missing repository", missing, PACKAGE_TAG, 43, None),
        ("missing requirement", PACKAGE, PACKAGE_TAG, 45, resolve_as(f"{PACKAGE}@v1.9.9")),
    ]
    for label, module, tag, expected, transform in cases:
        proof.fetch_transform = transform
        try:
            status, _, error = proof.launch(h.workspace, "fetch", module, tag, "missing", PACKAGE_COMMIT)
        finally:
            proof.fetch_transform = None
        require(status == expected and FETCH_MARKER in error,
                f"{label} returned {status}, not {expected}: {error[-400:]!r}")
        text = git_text(error)
        require(text, f"{label} printed no message")
        print(f"PASS deterministic {label}: status {status}: {' | '.join(text)}", flush=True)
    require(h.endpoint.requests == [f"/{h.token}"], "a deterministic fetch failure reached the inert endpoint")
def nested_dependency_failure(proof, h):
    """Exercise the real resolver with an unavailable dependency at the allowed GitHub origin."""
    missing = f"github.com/iyilang/iyi-proof-missing-{uuid.uuid4().hex[:12]}"

    def add_dependency(script):
        require(script.count(PRODUCTION_RESOLVE) == 1, "the production resolve line changed")
        setup = (
            'fixture="/work/cache/mod/$2@$3"; mkdir -p "$fixture"; '
            'cp -RP /work/source/. "$fixture/"; '
            f'printf "\\nrequire {missing} v1.0.0\\n" >> "$fixture/iyi.mod"; '
        )
        return script.replace(PRODUCTION_RESOLVE, setup + PRODUCTION_RESOLVE)

    proof.fetch_transform = add_dependency
    try:
        status, _, error = proof.launch(h.workspace, "fetch", PACKAGE, PACKAGE_TAG, "miyrate", PACKAGE_COMMIT)
    finally:
        proof.fetch_transform = None
    print(f"RESOLVER nested dependency exit {status}: {error.decode(errors='replace')[-5000:]}", flush=True)
    require(status == 45 and FETCH_MARKER in error and missing.encode() in error,
            f"the nested dependency fixture did not reach the real resolver: exit {status}")
    prove_catalog_publication(proof, h, status, error)
    print("PASS resolver: real nested dependency failure was classified per tag", flush=True)

def malformed_manifest_failure(proof, h):
    """Run the real resolver against a malformed cached package manifest."""
    def corrupt_manifest(script):
        require(script.count(PRODUCTION_RESOLVE) == 1, "the production resolve line changed")
        setup = (
            'fixture="/work/cache/mod/$2@$3"; mkdir -p "$fixture"; '
            'cp -RP /work/source/. "$fixture/"; '
            'printf "\\nrequire malformed\\n" >> "$fixture/iyi.mod"; '
        )
        return script.replace(PRODUCTION_RESOLVE, setup + PRODUCTION_RESOLVE)
    proof.fetch_transform = corrupt_manifest
    try:
        status, _, error = proof.launch(h.workspace, "fetch", PACKAGE, PACKAGE_TAG, "miyrate", PACKAGE_COMMIT)
    finally:
        proof.fetch_transform = None
    require(status == 45 and FETCH_MARKER in error, f"malformed manifest did not reach resolver: {status} {error[-500:]!r}")
    with tempfile.TemporaryDirectory(prefix="malformed-result-", dir=h.workspace.parent) as temp:
        with mock.patch.object(sandbox, "run", return_value=(status, b"", error)):
            record = docs_build.build(proof.image, PACKAGE, PACKAGE_TAG, PACKAGE_COMMIT,
                                      "miyrate", COMPILER, None, Path(temp) / "result", discovered=True)
    require(record["docs"]["kind"] == "fetch" and record["docs"]["phase"] == "fetch"
            and record["docs"]["retryable"], f"malformed manifest was not recorded: {record['docs']}")
    print("PASS resolver: real malformed manifest recorded as a retryable per-tag fetch failure", flush=True)


def prove_catalog_publication(proof, h, status, error):
    """Run catalog build, publication assembly and the real publisher through one orchestration."""
    good_module, good_tag = "github.com/iyilang/db", "v0.6.0"
    good_commit = "eb3d9d756a86fff17237b0e8c95347e13eacb473"
    root = Path(tempfile.mkdtemp(prefix="catalog-proof-", dir=h.workspace.parent))
    try:
        plan = {"schema": 1, "modules": [
            {"module": PACKAGE, "repo": "iyilang/miyrate", "name": "miyrate", "description": "",
             "latest": PACKAGE_TAG, "discovery": {"status": "complete"},
             "versions": [{"tag": PACKAGE_TAG, "object": PACKAGE_COMMIT}]},
            {"module": good_module, "repo": "iyilang/db", "name": "db", "description": "",
             "latest": good_tag, "discovery": {"status": "complete"},
             "versions": [{"tag": good_tag, "object": good_commit}]},
        ]}
        helper = root / "lines"
        helper.write_text('#!/usr/bin/python3\nimport json\nprint(json.dumps({"alias":"p","imports":[]}))\n')
        helper.chmod(0o755)
        std = root / "std"
        std.mkdir()
        raw = b'{"package":"std","compiler":"0.22.0","modules":[{"module":"std/json","api":{}}]}\n'
        (std / "exports.json").write_bytes(raw)
        (std / "std.json").write_text(json.dumps({
            "compiler": {"version": COMPILER, "sha256": "a" * 64},
            "export": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
            "modules": [{"module": "std/json", "status": "built", "summary": "JSON.", "imports": []}],
        }))
        plan_path = root / "plan.json"
        plan_path.write_text(json.dumps(plan))
        repository = Path(__file__).resolve().parent.parent
        source = root / "publisher-source"
        (source / "scripts").mkdir(parents=True)
        (source / "src").mkdir()
        (source / "iyi.mod").write_text("module example.test/docs-publisher\n")
        shutil.copyfile(repository / "scripts" / "docs_publish.iyi", source / "scripts" / "docs_publish.iyi")
        shutil.copyfile(repository / "src" / "docs_store.iyi", source / "src" / "docs_store.iyi")

        def orchestrate(label):
            results = root / f"{label}-results"
            publication = root / f"{label}-publication"
            docs_catalog_build.build_plan(plan, results, proof.image, COMPILER, helper)
            docs_publication.make_std_publication(std, "local-fixture", "proof-target", publication,
                                                  plan_path, results, proof.image)
            name = "iyi-docs-catalog-" + uuid.uuid4().hex
            proof.names.append(name)
            published = proof.docker_cli(
                "run", "--rm", "--pull=never", "--name", name, "--network", "none", "--read-only",
                "--tmpfs", "/tmp:rw,exec,nosuid,size=768m,mode=1777",
                "--user", f"{os.getuid()}:{os.getgid()}",
                "--mount", f"type=bind,source={source},destination=/source,readonly",
                "--mount", f"type=bind,source={root},destination=/proof",
                "--workdir", "/source", "--env", "HOME=/tmp", "--env", "IYI_CACHE_DIR=/tmp/cache",
                "--env", "DOCS_DIR=/proof/store", "--env", f"DOCS_PUBLICATION=/proof/{publication.name}",
                proof.image, "iyi", "run", "scripts/docs_publish.iyi", check=False, timeout=300)
            require(published.returncode == 0, f"local store publication failed: {published.stderr[-2000:]!r}")

        actual_run = sandbox.run
        def fetch_with_observed_failure(image, workspace, action, module="", *args, **kwargs):
            if action == "fetch" and module == PACKAGE:
                return status, b"", error
            return actual_run(image, workspace, action, module, *args, **kwargs)

        with mock.patch.object(sandbox, "run", side_effect=fetch_with_observed_failure):
            orchestrate("normal")
        current = root / "store" / "current"
        before = current.read_bytes()
        index = json.loads((root / "store" / before.decode().split()[0]).read_text())
        packages = {package["module"]: package for package in index["modules"]}
        require(packages[PACKAGE]["versions"][0]["docs"]["kind"] == "fetch",
                "published index omitted the nested failure")
        require(packages[good_module]["versions"][0]["docs"]["status"] == "built",
                "published index omitted the unrelated built package")
        print("PASS publication: nested failure recorded and unrelated GitHub package published", flush=True)

        for label, failure in (
            ("isolation", (125, b"", FETCH_MARKER + b"docs sandbox: egress isolation failed\n")),
            ("no-marker", (1, b"", b"launcher failed before start\n")),
        ):
            with mock.patch.object(sandbox, "run", return_value=failure):
                try:
                    orchestrate(label)
                except RuntimeError:
                    pass
                else:
                    raise AssertionError(f"{label} infrastructure failure was accepted")
            require(current.read_bytes() == before, f"{label} failure advanced current")
        print("PASS publication: status 125 and missing marker each leave current unchanged", flush=True)

        source_text = inspect.getsource(docs_build.build)
        guard = "if status == 125 or FETCH_MARKER not in err:"
        require(source_text.count(guard) == 1, "status-125 guard mutation did not match")
        mutated = source_text.replace(guard, "if FETCH_MARKER not in err:")
        scope = dict(docs_build.__dict__)
        exec(compile(mutated, "mutant-docs-build", "exec"), scope)
        with mock.patch.object(docs_build, "build", scope["build"]), \
             mock.patch.object(sandbox, "run", return_value=(125, b"", FETCH_MARKER + b"launcher failed\n")):
            orchestrate("mutant")
        require(current.read_bytes() != before, "removing the 125 guard did not advance current")
        print("PASS mutant: removing the status-125 guard advanced current and was detected", flush=True)
    finally:
        shutil.rmtree(root)





def mismatch_transform(script):
    """Change the fetched tree after iyi resolves the tag, so the production comparison must refuse it."""
    require(script.count(PRODUCTION_DIFF) == 1, "the production comparison line changed")
    return script.replace(PRODUCTION_DIFF, 'echo tampered > /work/source/TAMPERED; ' + PRODUCTION_DIFF)


def mismatch_control(proof, h):
    """Negative control: a tree that changes after iyi resolves the tag must fail the comparison with exit 46."""
    proof.fetch_transform = mismatch_transform
    try:
        status, _, error = proof.launch(h.workspace, "fetch", PACKAGE, PACKAGE_TAG, "miyrate", PACKAGE_COMMIT)
    finally:
        proof.fetch_transform = None
    require(status == 46 and b"tag changed during dependency fetch" in error,
            f"a changed tree was not refused with exit 46: {status} {error[-600:]!r}")
    print("PASS control: a tree that changes after resolution fails the comparison with exit 46", flush=True)


def negative_network_control(proof, h):
    """Negative control: a documentation container given a bridge network must fail the isolation check."""
    original = sandbox.command

    def bridged(*args, **kwargs):
        argv = original(*args, **kwargs)
        if args[3] == "doc":
            argv[argv.index("--network") + 1] = "bridge"
        return argv

    sandbox.command = bridged
    (h.workspace / "probe-mode").write_text("doc\n")
    running = None
    try:
        running = proof.launch_async(h.workspace, "doc")
        proof.wait_for_file(running, "/work/probe-ready")
        try:
            observe_live(proof, h, running.name)
        except AssertionError as error:
            require("not isolated" in str(error), f"the control failed for the wrong reason: {error}")
            print("PASS control: a documentation container given a bridge network fails the isolation check", flush=True)
            return
        raise AssertionError("a documentation container given a bridge network passed the isolation check")
    finally:
        sandbox.command = original
        if running is not None:
            running.abandon(proof)


def check_leftover(proof):
    leftover = proof.docker_cli("ps", "-a", "--filter", "name=iyi-docs-", "--format", "{{.Names}}")
    require(not leftover.stdout.split(), f"containers left behind: {leftover.stdout.decode().split()}")
    print("PASS cleanup: no named sandbox containers remain", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("image_id", help="local sha256 image ID of the pinned documentation sandbox")
    args = parser.parse_args()
    require(os.uname().sysname == "Linux", "the proof runs on a Linux runner only")
    previous_dummy = os.environ.get(DUMMY_ENV)
    os.environ[DUMMY_ENV] = "inert-" + uuid.uuid4().hex
    canary_fd, canary_path = tempfile.mkstemp(prefix="iyi-docs-host-canary-", dir="/tmp")
    canary = Path(canary_path)
    try:
        with os.fdopen(canary_fd, "wb") as handle:
            handle.write(b"host-only canary, never mounted\n")
        scratch = Path(tempfile.mkdtemp(prefix="iyi-docs-proof-"))
        try:
            with Proof(args.image_id) as proof:
                gateway = bridge_gateway(proof)
                endpoint = ThreadingHTTPServer((gateway, 0), Endpoint)
                endpoint.requests = []
                server = threading.Thread(target=endpoint.serve_forever, daemon=True)
                server.start()
                try:
                    h = Harness(gateway, endpoint.server_port, uuid.uuid4().hex, endpoint, canary,
                                prepare_workspace(scratch, canary))
                    run_step("control", controls, proof, h)
                    run_step("deterministic fetch", deterministic_fetch, proof, h)
                    run_step("nested dependency failure", nested_dependency_failure, proof, h)
                    run_step("malformed manifest failure", malformed_manifest_failure, proof, h)
                    run_step("standalone diagnosis", diagnose_standalone, proof, h)
                    run_step("compile", compilation, proof, h)
                    run_step("ceilings", budgets, proof, h)
                    run_step("memory ceiling", memory_ceiling, proof)
                    run_step("fetch", fetch, proof, h)
                    run_step("resolver denial", iyi_denied, proof, h)
                    run_step("comparison control", mismatch_control, proof, h)
                    run_step("network control", negative_network_control, proof, h)
                finally:
                    endpoint.shutdown()
                    server.join(10)
                    endpoint.server_close()
            run_step("cleanup", check_leftover, proof)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if FAILURES:
            for item in FAILURES:
                print(f"NOT ESTABLISHED {item}", file=sys.stderr, flush=True)
            raise SystemExit(f"docs sandbox proof: {len(FAILURES)} step(s) not established")
        print("Real Linux documentation sandbox proof passed: every step ran and every observation held, including both negative controls. Redirect denial is covered only by scripts/test_docs_egress.py, with a fake upstream.", flush=True)
    finally:
        canary.unlink(missing_ok=True)
        if previous_dummy is None:
            os.environ.pop(DUMMY_ENV, None)
        else:
            os.environ[DUMMY_ENV] = previous_dummy


if __name__ == "__main__":
    main()
