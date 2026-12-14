#!/usr/bin/env python3
"""Measure docs-server object opens for real requests and a legacy-pointer control."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from urllib.parse import urlsplit, urlunsplit

from docs_catalog_build import result_id
from docs_publication import make_std_publication
from proof_docs_http import (
    COMMIT, COMPILER, IMAGE, ROOT, TAG, build_fixture, check, free_port,
    prove_indexable, prove_robots, prove_route_identity, request, run_checked, stop_group, write_json,
)

# -yy annotates each returned file descriptor with its resolved path. Trace
# only open-family calls so every successful result must have an annotation.
OPEN_RESULT = re.compile(r"\)\s+=\s+(\d+)(?:<([^>]*)>)?(?:\s|$)")
FAILED_OPENAT = re.compile(
    r'\bopenat(?:2)?\((?:-?\d+<([^>]*)>|AT_FDCWD),\s*'
    r'("(?:[^"\\]|\\.)*").*\)\s+=\s+-1\b'
)


def publication_fixture(root):
    # Reuse the real HTTP proof's first package and add a second independent
    # build result before asking the real publication assembler to rebuild it.
    _, first = build_fixture(root, "http://127.0.0.1:9")
    module = "github.com/example/sidelane"
    commit = "c" * len(COMMIT)
    raw = (json.dumps({
        "package": module, "compiler": COMPILER,
        "modules": [{"module": "sidelane", "api": {
            "types": [], "functions": [{"name": "unrelated_symbol", "visibility": "pub",
                                         "rendered": "def unrelated_symbol()", "doc": "Other package."}],
            "macros": [],
        }}],
    }, separators=(",", ":")) + "\n").encode()
    digest = hashlib.sha256(raw).hexdigest()
    plan_path = root / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["modules"].append({
        "module": module, "repo": "example/sidelane", "name": "sidelane",
        "description": "A distinct package for the read proof.", "latest": TAG,
        "discovery": {"status": "complete"}, "versions": [{"tag": TAG, "object": commit}],
    })
    write_json(plan_path, plan)
    results = root / "results"
    result = results / result_id(module, TAG, commit, COMPILER, IMAGE)
    result.mkdir(parents=True)
    (result / "exports.json").write_bytes(raw)
    write_json(result / "record.json", {
        "tag": TAG, "commit": commit, "date": "2026-12-01T00:00:00Z",
        "mod": {"module": module, "require": []},
        "install": {"alias": "sidelane", "get": {"command": f"iyi get {module}@{TAG}", "ok": True}},
        "imports": [], "docs": {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)},
    })
    publication = root / "reads-publication"
    make_std_publication(root / "std", "local-fixture", "proof-target", publication,
                         plan_path, results, IMAGE)
    return publication, first


def published_objects(store):
    pointer = (store / "current").read_bytes()
    fields = pointer.decode("utf-8").split()
    check(len(fields) == 2, "publisher did not install a digest-bearing current pointer")
    index_path, digest = fields
    check(re.fullmatch(r"index/[A-Za-z0-9_-]+\.json", index_path), "invalid published index path")
    index_bytes = (store / index_path).read_bytes()
    check(hashlib.sha256(index_bytes).hexdigest() == digest, "published current digest mismatch")
    index = json.loads(index_bytes)
    packages = index["modules"]
    check(len(packages) == 2, "fixture did not publish exactly two packages")
    selected, unrelated = packages
    check(selected["module"] != unrelated["module"], "package identities are not distinct")
    selected_version, = selected["versions"]
    unrelated_version, = unrelated["versions"]
    selected_export = selected_version["docs"]["exports"]
    unrelated_export = unrelated_version["docs"]["exports"]
    selected_record = selected_version["record"]
    unrelated_record = unrelated_version["record"]
    objects = {obj["path"] for obj in index["objects"]}
    check({selected_export, unrelated_export, selected_record, unrelated_record} <= objects,
          "published index does not name all package objects")
    check(selected_export != unrelated_export and selected_record != unrelated_record,
          "package objects are not distinct")
    export = json.loads((store / selected_export).read_bytes())
    check(export["package"] == selected["module"], "selected export does not match published package")
    export_module = export["modules"][0]["module"]
    return {
        "pointer": pointer, "index": index_path,
        "selected_package": selected["module"], "selected_tag": selected_version["tag"],
        "selected_module": export_module, "selected_export": selected_export,
        "selected_record": selected_record, "unrelated_package": unrelated["module"],
        "unrelated_export": unrelated_export, "unrelated_record": unrelated_record,
    }


def wait_for_server(proc, port, log_path):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"traced server exited {proc.returncode}: {log_path.read_text(errors='replace')}")
        try:
            # Establish readiness without issuing a second HTTP request.
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"traced server did not listen: {log_path.read_text(errors='replace')}")


def stop_tracee(proc):
    # Signal the server, not strace, so the tracer can flush its files and
    # collect every completed syscall before it exits.
    children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
    check(len(children) == 1, f"expected one server child of strace, found {children}")
    os.kill(int(children[0]), signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("traced server did not stop after SIGTERM") from error


def trace_files(prefix):
    return sorted(prefix.parent.glob(prefix.name + ".*"))


def record_path(store, path, counts):
    try:
        relative = path.relative_to(store)
    except ValueError:
        return
    # Directory opens are needed for the store's openat traversal, not object
    # reads. A failed open of a missing object is still counted as an attempt.
    if relative.parts and relative.parts[0] in ("exports", "builds") and not path.is_dir():
        counts[relative.as_posix()] += 1


def parse_trace(store, trace):
    opened, attempted = Counter(), Counter()
    for line in trace.splitlines():
        result = OPEN_RESULT.search(line)
        if result:
            check(result.group(2) is not None, f"strace did not decode an opened descriptor: {line}")
            path = Path(result.group(2))
            if path.is_absolute():
                try:
                    opened[path.relative_to(store).as_posix()] += 1
                except ValueError:
                    pass
            continue
        if re.search(r"\)\s+=\s+-1\b", line) and str(store) in line:
            match = FAILED_OPENAT.search(line)
            check(match is not None, f"cannot attribute failed store open: {line}")
            name = json.loads(match.group(2))
            path = Path(name)
            if not path.is_absolute():
                check(match.group(1) is not None, f"cannot resolve store-relative open: {line}")
                path = Path(match.group(1)) / path
            record_path(store, Path(os.path.normpath(path)), attempted)
    return opened, attempted


def object_counts(store, opened, attempted):
    counts = Counter()
    for relative, count in opened.items():
        path = store / relative
        if relative.startswith(("exports/", "builds/")) and not path.is_dir():
            counts[relative] += count
    counts.update(attempted)
    return counts


def trace_request(root, server, strace, base_env, store, index_path, label, url, port_key="PORT", expect_index=True):
    port = free_port()
    env = dict(base_env)
    env[port_key] = str(port)
    trace_dir = root / ("trace-" + label)
    trace_dir.mkdir()
    prefix = trace_dir / "open"
    log_path = trace_dir / "server.log"
    proc = None
    with log_path.open("w") as log:
        try:
            proc = subprocess.Popen(
                [strace, "-ff", "-yy", "-s", "4096", "-e", "trace=open,openat,openat2,creat",
                 "-o", str(prefix), "--", str(server)],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
            wait_for_server(proc, port, log_path)
            offsets = {path: path.stat().st_size for path in trace_files(prefix)}
            status, headers, body = request(port, url)
            check(proc.poll() is None, f"traced server exited while serving {url}")
            stop_tracee(proc)
        finally:
            stop_group(proc)
    files = trace_files(prefix)
    check(files, f"{label}: strace produced no trace files")
    chunks = []
    for path in files:
        with path.open("rb") as stream:
            stream.seek(offsets.get(path, 0))
            chunks.append(stream.read())
    raw = b"\n".join(chunks)
    check(raw and len(raw) <= 16 * 1024 * 1024, f"{label}: trace is empty or exceeds the bound")
    trace = raw.decode("utf-8", errors="strict")
    opened, attempted = parse_trace(store, trace)
    check(opened["current"] > 0, f"{label}: current pointer open was not observed")
    check((opened[index_path] > 0) == expect_index, f"{label}: unexpected published index open count {opened[index_path]}")
    counts = object_counts(store, opened, attempted)
    exports = sum(n for path, n in counts.items() if path.startswith("exports/"))
    records = sum(n for path, n in counts.items() if path.startswith("builds/"))
    print(f"{label}: GET {url} status={status} current={opened['current']} index={opened[index_path]} "
          f"export_opens={exports} record_opens={records}", flush=True)
    for path, count in sorted(counts.items()):
        print(f"  {path}: {count}", flush=True)
    return status, headers, body, counts, opened, attempted


def check_page(status, headers, body, identity):
    check(status == 200, f"package page returned HTTP {status}")
    check(headers.get("content-type", "").startswith("text/html"), "package page is not HTML")
    check(identity["selected_package"].encode() in body and b"<strong>symbol bold</strong>" in body,
          "package page did not render the selected package's exported documentation")


def narrow_violations(counts, opened, attempted, identity):
    expected = {identity["selected_export"], identity["selected_record"]}
    violations = [f"missing open {path}" for path in sorted(expected) if not opened[path]]
    violations += [f"unrelated object {path}" for path in sorted(set(counts) - expected)]
    violations += [f"failed object open {path}" for path in sorted(attempted)]
    return violations


def prepare_packs_database(root, iyi, env, identity):
    """Create a disposable local PostgreSQL database, migrate it and seed the proof."""
    admin_url = env.get("PACKS_TEST_DATABASE_URL", "")
    parsed = urlsplit(admin_url)
    check(parsed.scheme in ("postgres", "postgresql") and parsed.hostname in ("127.0.0.1", "localhost", "::1"),
          "PACKS_TEST_DATABASE_URL must identify a local PostgreSQL test service")
    check(parsed.path == "/postgres", "PACKS_TEST_DATABASE_URL must use the postgres admin database")
    psql = shutil.which("psql")
    check(psql, "psql is required")
    database_url = urlunsplit(parsed._replace(path="/packs_docs_read_proof"))
    for sql in ("DROP DATABASE IF EXISTS packs_docs_read_proof WITH (FORCE)",
                "CREATE DATABASE packs_docs_read_proof TEMPLATE template0"):
        run_checked([psql, "-X", "-v", "ON_ERROR_STOP=1", "-d", admin_url, "-c", sql], env)
    env = dict(env, DATABASE_URL=database_url, PACKS_CATALOG_MAX_AGE="46800",
               DOCS_URL="https://docs.example.invalid")
    migrate = root / "packs-migrate"
    run_checked([iyi, "build", "migrate.iyi", "--no-color", "-o", str(migrate)], env)
    run_checked([str(migrate), "up"], env)
    seed = """
INSERT INTO packages (slug,name,module,repo,category,description,source,usage,distribution,manifest_module)
VALUES ('proof','Proof',:'package','example/proof','other','','https://github.com/example/proof','','GitHub',:'package');
INSERT INTO catalog_state (id,refreshed_at,modules,kept) VALUES (true,now(),1,0);
"""
    subprocess.run([psql, "-X", "-v", "ON_ERROR_STOP=1", "-v", "package=" + identity["selected_package"],
                    "-d", database_url], input=seed, text=True, cwd=ROOT, env=env, check=True)
    return env


def main():
    check(sys.platform == "linux", "this proof requires Linux strace and /proc")
    strace = shutil.which("strace")
    check(strace, "strace is required")
    iyi = os.environ.get("IYI") or shutil.which("iyi")
    check(iyi and Path(iyi).is_file(), "set IYI to the compiler executable")
    iyi = str(Path(iyi).resolve())
    with tempfile.TemporaryDirectory(prefix="docs-read-proof-") as temporary:
        root = Path(temporary).resolve()
        env = dict(os.environ, TMPDIR=str(root))
        env.pop("DOCS_CANONICAL_ORIGIN", None)
        publication, first = publication_fixture(root)
        store = root / "store"
        store.mkdir()
        env.update(DOCS_DIR=str(store), DOCS_PUBLICATION=str(publication))
        publisher, server = root / "docs-publish", root / "docs-server"
        run_checked([iyi, "build", "scripts/docs_publish.iyi", "--no-color", "-o", str(publisher)], env)
        run_checked([str(publisher)], env)
        identity = published_objects(store)
        check(identity["selected_package"] == first["export"]["package"], "fixture package order changed")
        print(f"selected package={identity['selected_package']} export={identity['selected_export']} "
              f"record={identity['selected_record']}", flush=True)
        print(f"unrelated package={identity['unrelated_package']} export={identity['unrelated_export']} "
              f"record={identity['unrelated_record']}", flush=True)
        run_checked([iyi, "build", "docs.iyi", "--no-color", "-o", str(server)], env)

        port = free_port()
        headers_log = root / "headers-server.log"
        with headers_log.open("w") as log:
            process = subprocess.Popen(
                [str(server)], cwd=ROOT, env=dict(env, PORT=str(port)),
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                wait_for_server(process, port, headers_log)
                prove_robots(port)
            finally:
                stop_group(process)
            process = subprocess.Popen(
                [str(server)], cwd=ROOT,
                env=dict(env, PORT=str(port), DOCS_CANONICAL_ORIGIN="https://docs.iyi.dev"),
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
            try:
                wait_for_server(process, port, headers_log)
                prove_indexable(port)
                prove_route_identity(port)
            finally:
                stop_group(process)

        def observe(label, url):
            return trace_request(root, server, strace, env, store, identity["index"], label, url)

        status, _, body, counts, _, _ = observe("health", "/health")
        check(status == 200 and body == b"ok", "health response was not HTTP 200 ok")
        check(not counts, f"health touched object files: {dict(counts)}")

        status, headers, body, counts, _, _ = observe("missing", "/github.com/example/not-published@v1.0.0")
        check(status == 404 and headers.get("content-type", "").startswith("text/html")
              and b"Page not found" in body, "missing docs URL did not return the expected 404 page")
        check(not counts, f"missing docs URL touched object files: {dict(counts)}")

        page = f"/{identity['selected_package']}@{identity['selected_tag']}/{identity['selected_module']}"
        status, headers, body, counts, opened, attempted = observe("package", page)
        check_page(status, headers, body, identity)
        violations = narrow_violations(counts, opened, attempted, identity)
        check(not violations, f"package narrow-read assertion failed: {violations}")

        detail = f"/{identity['selected_package']}"
        status, _, body, counts, opened, attempted = observe("docs-detail", detail)
        check(status == 200 and identity["selected_package"].encode() in body,
              "documentation package detail did not render")
        violations = narrow_violations(counts, opened, attempted, identity)
        check(not violations, f"documentation detail narrow-read assertion failed: {violations}")

        packs_server = root / "packs-server"
        run_checked([iyi, "build", "packs.iyi", "--no-color", "-o", str(packs_server)], env)
        packs_env = prepare_packs_database(root, iyi, env, identity)
        status, _, body, counts, opened, attempted = trace_request(
            root, packs_server, strace, packs_env, store, identity["index"],
            "pack-detail", "/" + identity["selected_package"], port_key="PACKS_PORT")
        check(status == 200 and b"Read the API docs" in body and
              ('href="https://docs.example.invalid/' + identity["selected_package"] + '"').encode() in body,
              "pack detail did not render the documented version")
        check(opened[identity["selected_record"]] > 0 and not attempted and
              set(counts) == {identity["selected_record"]},
              f"pack detail did not read only its own record: {dict(counts)}")
        print("PASS pack detail: selected record read, no export or unrelated objects", flush=True)
        record_file = store / identity["selected_record"]
        record_bytes = record_file.read_bytes()
        try:
            record_file.unlink()
            status, _, body, _, _, attempted = trace_request(
                root, packs_server, strace, packs_env, store, identity["index"],
                "pack-detail-missing-record", "/" + identity["selected_package"], port_key="PACKS_PORT")
            check(status == 200 and b"Documentation status is unavailable." in body and
                  attempted[identity["selected_record"]] > 0,
                  "pack detail negative control did not detect a missing record")
            print("PASS pack detail control: missing record detected in response and trace", flush=True)
        finally:
            record_file.write_bytes(record_bytes)

        status, _, body, counts, opened, attempted = observe("search", "/search?q=Widget")
        check(status == 200 and b"Widget" in body, "nonempty search did not return the expected symbol")
        check(not attempted and opened[identity["selected_export"]] and opened[identity["unrelated_export"]],
              "search did not read the expected exports cleanly")
        check(len(counts) == 6, f"search fixture object count changed: {dict(counts)}")
        for label, url, media, expected in (
            ("search-markdown", "/search/-/index.md?q=Widget", "text/markdown", b"Widget"),
            ("search-json", "/search/-/exports.json?q=Widget", "application/json", identity["selected_package"].encode()),
        ):
            code, headers, body, alternate, _, errors = observe(label, url)
            check(code == 200 and headers.get("content-type", "").startswith(media) and expected in body,
                  f"{label}: alternate format did not render")
            check(set(alternate) == set(counts) and not errors, f"{label}: selected different objects")
        print("PASS search: HTML, Markdown and JSON formats use the same bounded selection", flush=True)

        status, _, _, counts, _, _ = observe("oversized-query", "/search?q=" + "x" * 257)
        check(status == 400 and not counts, "oversized query was not rejected before object reads")

        # Inflate an index declaration beyond the real search budget. No object
        # may be opened, even though the original small search succeeded.
        index_file = store / identity["index"]
        index_bytes = index_file.read_bytes()
        index = json.loads(index_bytes)
        oversized = 16777217
        for obj in index["objects"]:
            if obj["path"] == identity["selected_export"]:
                obj["bytes"] = oversized
        index["modules"][0]["versions"][0]["docs"]["bytes"] = oversized
        mutated = (json.dumps(index, separators=(",", ":")) + "\n").encode()
        try:
            index_file.write_bytes(mutated)
            (store / "current").write_text(identity["index"] + " " + hashlib.sha256(mutated).hexdigest() + "\n")
            status, _, _, counts, _, _ = observe("oversized-search", "/search?q=Widget")
            check(status == 503 and not counts, "oversized search read objects or failed to reject")
            for label, url in (("oversized-markdown", "/search/-/index.md?q=Widget"),
                               ("oversized-json", "/search/-/exports.json?q=Widget")):
                code, _, _, alternate, _, _ = observe(label, url)
                check(code == 503 and not alternate, f"{label}: oversized selection read objects")
            print("PASS search: byte budget rejected the oversized selection before object reads", flush=True)
        finally:
            index_file.write_bytes(index_bytes)
            (store / "current").write_bytes(identity["pointer"])

        # Exactly 256 selected objects reach normal validation; 257 are refused
        # before any object read. Generated extra records deliberately have no
        # files, making the below-limit path visibly attempt an object read.
        try:
            for extra in (250, 251):
                count_index = json.loads(index_bytes)
                template = json.dumps(count_index["modules"][0])
                for number in range(extra):
                    module = f"github.com/example/count{number}"
                    package = json.loads(template.replace(identity["selected_package"], module))
                    package["repo"] = f"example/count{number}"
                    package["name"] = f"count{number}"
                    path = package["versions"][0]["record"]
                    count_index["modules"].append(package)
                    count_index["objects"].append({"path": path, "sha256": "a" * 64, "bytes": 1})
                changed = (json.dumps(count_index, separators=(",", ":")) + "\n").encode()
                index_file.write_bytes(changed)
                (store / "current").write_text(identity["index"] + " " + hashlib.sha256(changed).hexdigest() + "\n")
                health, _, _, health_counts, _, _ = observe(f"count-health-{extra}", "/health")
                check(health == 200 and not health_counts, "count fixture index was not valid metadata")
                code, _, _, selected_counts, _, _ = observe(f"search-count-{extra}", "/search?q=Widget")
                check(code == 503, f"search count control {extra} returned {code}")
                check(bool(selected_counts) == (extra == 250),
                      f"search count limit did not distinguish 256 from 257 objects: {dict(selected_counts)}")
            print("PASS search: 256 objects admitted, 257 refused before reads", flush=True)
        finally:
            index_file.write_bytes(index_bytes)
            (store / "current").write_bytes(identity["pointer"])

        # Path-only pointers cannot authenticate their index and are refused.
        try:
            (store / "current").write_text(identity["index"] + "\n", encoding="utf-8")
            status, _, _, counts, _, _ = trace_request(
                root, server, strace, env, store, identity["index"], "legacy-control", page, expect_index=False)
            check(status == 503 and not counts, "legacy pointer was not refused before object reads")
            print("PASS legacy: path-only pointer refused before object reads", flush=True)
        finally:
            (store / "current").write_bytes(identity["pointer"])
        print("docs read proof: search, docs detail, byte budget and legacy refusal passed", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError,
            ValueError, KeyError, TypeError, http.client.HTTPException) as error:
        print(f"docs read proof: {error}", file=sys.stderr)
        sys.exit(1)
