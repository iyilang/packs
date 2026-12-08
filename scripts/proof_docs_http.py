#!/usr/bin/env python3
"""Exercise a hostile publication through the real store and HTTP server."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from docs_catalog_build import result_id
from docs_publication import make_std_publication

ROOT = Path(__file__).resolve().parent.parent
MODULE = "github.com/example/proof"
TAG = "v1.0.0"
COMPILER = "0.22.0"
COMMIT = "b" * 40
IMAGE = "sha256:" + "a" * 64


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def build_fixture(root, canary):
    script = f'window.__docsAttack=true;fetch("{canary}/canary?from=script");alert("docs-attack")'
    image = f'<img src="{canary}/canary?from=image" onerror=\'window.__docsAttack=true;alert("docs-attack")\'>'
    injection = f'</title><script>{script}</script>{image}'
    readme = (
        "# Fixture Guide\n\nOrdinary **rendered bold** and [safe guide](https://example.invalid/guide).\n\n"
        f"Escaped inline code: `{image}`.\n\n<script>{script}</script>\n\n{image}\n\n"
        "[unsafe link](javascript:alert('docs-attack'))\n"
    )
    signature = f'def proof(value : </p><svg onload=\'{script}\'></svg>)'
    doc = f"Ordinary **symbol bold**.\n\n`{image}`\n\n<script>{script}</script>"
    export = {
        "package": MODULE, "compiler": COMPILER,
        "modules": [{"module": "proof", "api": {
            "types": [{"name": "Widget", "kind": "class", "visibility": "pub", "doc": doc,
                       "methods": [], "types": []}],
            "functions": [{"name": "proof", "visibility": "pub", "rendered": signature, "doc": doc}],
            "macros": []}}],
    }
    raw = (json.dumps(export, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
    digest = hashlib.sha256(raw).hexdigest()
    std = root / "std"
    std.mkdir()
    std_raw = b'{"package":"std","compiler":"0.22.0","modules":[{"module":"std/json","api":{}}]}\n'
    (std / "exports.json").write_bytes(std_raw)
    write_json(std / "std.json", {
        "compiler": {"version": COMPILER, "sha256": "a" * 64},
        "export": {"sha256": hashlib.sha256(std_raw).hexdigest(), "bytes": len(std_raw)},
        "modules": [{"module": "std/json", "status": "built", "summary": "JSON.", "imports": []}],
    })
    plan = {"schema": 1, "modules": [{
        "module": MODULE, "repo": "example/proof", "name": "proof", "description": "DESC " + injection,
        "readme_markdown": readme, "latest": TAG, "discovery": {"status": "complete"},
        "versions": [{"tag": TAG, "object": COMMIT}],
    }]}
    plan_path = root / "plan.json"
    write_json(plan_path, plan)
    results = root / "results"
    result = results / result_id(MODULE, TAG, COMMIT, COMPILER, IMAGE)
    result.mkdir(parents=True)
    (result / "exports.json").write_bytes(raw)
    write_json(result / "record.json", {
        "tag": TAG, "commit": COMMIT, "date": "2026-12-01T00:00:00Z",
        "mod": {"module": MODULE, "require": []},
        "install": {"alias": "proof", "get": {"command": f"iyi get {MODULE}@{TAG}", "ok": True}},
        "imports": [], "docs": {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)},
    })
    publication = root / "publication"
    make_std_publication(std, "local-fixture", "proof-target", publication, plan_path, results, IMAGE)
    return publication, {"description": "DESC " + injection, "readme": readme, "signature": signature,
                         "export": export, "raw": raw, "digest": digest}


class CanaryHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests.append(self.path)
        body = b"canary control"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port, path):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, dict((k.lower(), v) for k, v in response.getheaders()), response.read()
    finally:
        connection.close()

def check_robots(headers, path):
    value = headers.get("x-robots-tag", "")
    directives = {part.strip().lower() for part in value.split(",")}
    check({"noindex", "nofollow"} <= directives,
          f"{path}: missing unscoped X-Robots-Tag noindex, nofollow: {value!r}")


def prove_robots(port):
    missing = "/docs-proof-" + secrets.token_hex(12)
    cases = (
        (missing, 404, {"text/html"}),
        ("/health", 200, {"text/plain"}),
        ("/", 200, {"text/html"}),
        ("/docs-assets/docs.js", 200, {"text/javascript", "application/javascript"}),
        ("/docs-assets/docs.css", 200, {"text/css"}),
    )
    for path, expected_status, content_types in cases:
        status, response_headers, body = request(port, path)
        check(status == expected_status, f"{path}: HTTP {status}, expected {expected_status}")
        actual = response_headers.get("content-type", "").split(";", 1)[0].strip().lower()
        check(actual in content_types, f"{path}: unexpected Content-Type {actual!r}")
        if path == missing:
            check(b"<title>Page not found | iyi docs</title>" in body and
                  missing[1:].encode() in body, f"{path}: expected renderer 404 title and path")
        elif path == "/health":
            check(body == b"ok", "/health: unexpected response body")
        elif path == "/":
            check(b"<html" in body, "/: expected rendered HTML")
        check_robots(response_headers, path)
        if path == missing:
            without_header = dict(response_headers)
            without_header.pop("x-robots-tag")
            try:
                check_robots(without_header, path)
            except AssertionError:
                pass
            else:
                raise AssertionError(f"{path}: missing-header control was accepted")
    print("docs HTTP proof: noindex and nofollow on renderer, health and static responses; removal rejected")


def headers(headers, content_type, path):
    actual = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    check(actual in content_type, f"{path}: unexpected Content-Type {actual!r}")
    check(headers.get("x-content-type-options", "").lower() == "nosniff", f"{path}: missing nosniff")
    directives = {}
    for directive in headers.get("content-security-policy", "").split(";"):
        words = directive.split()
        if words:
            directives[words[0].lower()] = set(words[1:])
    for key, expected in (("default-src", {"'self'"}), ("script-src", {"'self'"}),
                          ("object-src", {"'none'"}), ("base-uri", {"'none'"}),
                          ("frame-ancestors", {"'none'"})):
        check(directives.get(key) == expected, f"{path}: unsafe or missing CSP {key}")
    check("'unsafe-inline'" not in directives.get("script-src", set()) and
          "'unsafe-eval'" not in directives.get("script-src", set()), f"{path}: unsafe script CSP")


def stop_group(proc):
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


def run_checked(command, env, timeout=180):
    subprocess.run(command, cwd=ROOT, env=env, check=True, timeout=timeout)


def main(headers_only=False):
    iyi = os.environ.get("IYI") or shutil.which("iyi")
    check(iyi and Path(iyi).is_file(), "set IYI to the compiler executable")
    if not headers_only:
        check(shutil.which("node"), "node with WebSocket support is required")
    server = browser = None
    with tempfile.TemporaryDirectory(prefix="docs-http-proof-") as temporary:
        root = Path(temporary)
        env = os.environ.copy()
        env["TMPDIR"] = temporary
        canary = ThreadingHTTPServer(("127.0.0.1", 0), CanaryHandler)
        canary.requests = []
        thread = threading.Thread(target=canary.serve_forever, daemon=True)
        thread.start()
        try:
            canary_url = f"http://127.0.0.1:{canary.server_port}"
            publication, fixture = build_fixture(root, canary_url)
            store = root / "store"
            store.mkdir()
            env.update(DOCS_DIR=str(store), DOCS_PUBLICATION=str(publication))
            publisher = root / "docs-publish"
            docs = root / "docs-server"
            run_checked([iyi, "build", "scripts/docs_publish.iyi", "--no-color", "-o", str(publisher)], env)
            run_checked([str(publisher)], env)
            current = (store / "current").read_text(encoding="utf-8").split()[0]
            index_bytes = (store / current).read_bytes()
            index = json.loads(index_bytes)
            package = index["modules"][0]
            check(package["description"] == fixture["description"], "description did not survive publication")
            check(package.get("readme_markdown") == fixture["readme"], "README markdown did not survive publication")
            export_path = package["versions"][0]["docs"]["exports"]
            check((store / export_path).read_bytes() == fixture["raw"], "compiler export changed in store")
            build_path = package["versions"][0]["record"]
            build_bytes = (store / build_path).read_bytes()
            run_checked([iyi, "build", "docs.iyi", "--no-color", "-o", str(docs)], env)
            port = free_port()
            env["PORT"] = str(port)
            with (root / "server.log").open("w+") as log:
                server = subprocess.Popen([str(docs)], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                          start_new_session=True)
                for _ in range(200):
                    if server.poll() is not None:
                        log.flush()
                        log.seek(0)
                        raise RuntimeError(f"docs server exited {server.returncode}: {log.read()}")
                    try:
                        status, _headers, body = request(port, "/health")
                        if status == 200 and body == b"ok":
                            break
                    except (OSError, http.client.HTTPException):
                        pass
                    time.sleep(0.1)
                else:
                    raise RuntimeError("docs server did not become ready")
                prove_robots(port)
                if headers_only:
                    return

                base = f"/{MODULE}@{TAG}"
                pages = ["/", base, base + "/proof", base + "/proof/Widget"]
                for path in pages:
                    status, h, raw = request(port, path)
                    check(status == 200, f"{path}: HTTP {status}")
                    headers(h, {"text/html"}, path)
                    text = raw.decode("utf-8")
                    check('<script>window.__docsAttack' not in text and '<svg onload=' not in text,
                          f"{path}: executable markup reached HTML")
                    if path == base:
                        check("DESC &lt;/title&gt;&lt;script&gt;" in text, "description script was not escaped")
                        check("&lt;img src=&quot;" in text, "event-bearing image was not escaped")
                        check("<h2>Fixture Guide</h2>" in text and "<strong>rendered bold</strong>" in text,
                              "ordinary README markdown did not render")
                    if path == base + "/proof":
                        check("&lt;svg onload=" in text, "compiler signature was not escaped")
                        check("<strong>symbol bold</strong>" in text, "ordinary symbol markdown did not render")
                for suffix, kind in (("/-/index.md", "text/markdown"), ("/-/exports.json", "application/json")):
                    path = base + suffix
                    status, h, raw = request(port, path)
                    check(status == 200, f"{path}: HTTP {status}")
                    headers(h, {kind}, path)
                    if kind == "application/json":
                        check(json.loads(raw) == fixture["export"], "JSON export differs from stored compiler export")
                    else:
                        check(fixture["readme"] in raw.decode("utf-8"), "markdown endpoint lost original README")
                for path in ("/current", "/" + current, "/" + export_path, "/" + build_path,
                             "/../current", "/%2e%2e/current", "/%2e%2e%2fcurrent", "/x/%2e%2e/current"):
                    status, h, raw = request(port, path)
                    check(status in (400, 403, 404), f"{path}: store or traversal path returned HTTP {status}")
                    check(all(contents not in raw for contents in (fixture["raw"], index_bytes, build_bytes))
                          and b"DESC " not in raw,
                          f"{path}: exposed raw store contents")
                    headers(h, {"text/html", "text/plain"}, path)
                for path, content_types in (("/docs-assets/docs.js", {"text/javascript", "application/javascript"}),
                                            ("/docs-assets/docs.css", {"text/css"})):
                    status, h, _raw = request(port, path)
                    check(status == 200, f"{path}: HTTP {status}; the real docs assets must be served")
                    actual = h.get("content-type", "").split(";", 1)[0].strip().lower()
                    check(actual in content_types, f"{path}: unexpected Content-Type {actual!r}")

                command = ["node", str(ROOT / "scripts/proof_docs_browser.mjs"),
                           f"http://127.0.0.1:{port}", canary_url, base, temporary]
                browser = subprocess.Popen(command, cwd=ROOT, env=env, start_new_session=True)
                try:
                    result = browser.wait(timeout=90)
                    check(result == 0, f"browser proof exited {result}")
                finally:
                    stop_group(browser)
                    browser = None
                check("/control" in canary.requests and "/control-script" in canary.requests,
                      "browser canary positive control was not received")
                check(not any(path.startswith("/canary") for path in canary.requests),
                      f"hostile content reached canary: {canary.requests}")
            print("docs HTTP proof: stored hostile markup, markdown, headers, traversal and browser checks passed")
        finally:
            stop_group(browser)
            stop_group(server)
            canary.shutdown()
            thread.join(timeout=5)
            canary.server_close()


if __name__ == "__main__":
    try:
        check(sys.argv[1:] in ([], ["--headers-only"]), "usage: proof_docs_http.py [--headers-only]")
        main(headers_only=bool(sys.argv[1:]))
    except (AssertionError, OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        print(f"docs HTTP proof: {error}", file=sys.stderr)
        sys.exit(1)
