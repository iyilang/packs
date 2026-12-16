#!/usr/bin/env python3
"""Local-only builder fixture for worker integration tests."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import tarfile


class FakeBuilder(BaseHTTPRequestHandler):
    pipeline = "b" * 64
    compiler = {"version": "0.22.0", "sha256": "c" * 64}
    revision = "fixture-revision"
    unsafe = False
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return
        data = json.dumps({"ok": True, "confined": True, "unsafe": self.unsafe,
                           "revision": self.revision, "pipeline": self.pipeline,
                           "compiler": self.compiler}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/build":
            self.send_error(404)
            return
        if self.headers.get("X-Docs-Expect-Revision") != self.revision:
            self.send_error(409)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if size > 4096:
            self.send_error(400)
            return
        request = json.loads(self.rfile.read(size))
        raw = json.dumps({"package": request["module"], "compiler": self.compiler["version"],
                          "modules": [{"module": "pkg", "api": {}}]}).encode()
        record = {"tag": request["tag"], "commit": request["commit"],
                  "date": "2026-12-01T00:00:00Z",
                  "mod": {"module": request["module"], "require": []},
                  "install": {"alias": "pkg", "get": {"command": "iyi get", "ok": True}},
                  "imports": [],
                  "build": {"compiler": self.compiler["version"], "image": self.pipeline, "inputs": "e" * 64},
                  "docs": {"status": "built", "bytes": len(raw),
                           "exports": "exports/sha256/" + hashlib.sha256(raw).hexdigest() + ".json"}}
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name, data in (("record.json", json.dumps(record).encode()),
                               ("exports.json", raw), ("build.log", b"")):
                item = tarfile.TarInfo(name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        data = output.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Docs-Pipeline", self.pipeline)
        self.send_header("X-Docs-Compiler", self.compiler["version"])
        self.send_header("X-Docs-Builder-Seconds", "1")
        self.end_headers()
        self.wfile.write(data)


def start():
    return ThreadingHTTPServer(("127.0.0.1", 0), FakeBuilder)
