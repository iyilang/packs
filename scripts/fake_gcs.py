#!/usr/bin/env python3
"""In-memory GCS JSON API subset with generation preconditions for tests."""
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import urllib.parse


class FakeGCS:
    def __init__(self):
        self.objects = {}
        self.history = {}
        self.calls = []
        self.next_generation = 1
        self.cas_failure = None
        self.existing_status = 412
        self.failures = []
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, status, data=b"", content_type="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_DELETE(self):
                with outer.lock:
                    outer.calls.append(("DELETE", self.path))
                self.respond(405)

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                parts = parsed.path.split("/o/", 1)
                name = urllib.parse.unquote(parts[1]) if len(parts) == 2 else ""
                query = urllib.parse.parse_qs(parsed.query)
                with outer.lock:
                    outer.calls.append(("GET", name))
                    if outer.failures:
                        self.respond(outer.failures.pop(0))
                        return
                    obj = outer.objects.get(name)
                    if "generation" in query:
                        obj = outer.history.get((name, int(query["generation"][0])))
                    if obj is None:
                        self.respond(404)
                    elif query.get("alt") == ["media"]:
                        self.respond(200, obj[1], "application/octet-stream")
                    else:
                        self.respond(200, json.dumps(outer.meta(obj)).encode())

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                name = query.get("name", [""])[0]
                match = int(query.get("ifGenerationMatch", ["-1"])[0])
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                with outer.lock:
                    outer.calls.append(("POST", name))
                    old = outer.objects.get(name)
                    if (old[0] if old else 0) != match:
                        self.respond(outer.existing_status if match == 0 and old else 412)
                        return
                    failure = outer.cas_failure if name == "current" else None
                    if failure == "conflict":
                        outer.cas_failure = None
                        self.respond(412)
                        return
                    if failure == "timeout_before":
                        outer.cas_failure = None
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.connection.close()
                        return
                    obj = (outer.next_generation, data)
                    outer.next_generation += 1
                    outer.objects[name] = obj
                    outer.history[(name, obj[0])] = obj
                    if failure == "timeout":
                        outer.cas_failure = None
                        self.connection.shutdown(socket.SHUT_RDWR)
                        self.connection.close()
                        return
                    self.respond(200, json.dumps(outer.meta(obj)).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @staticmethod
    def meta(obj):
        return {"generation": str(obj[0]), "size": str(len(obj[1])),
                "md5Hash": base64.b64encode(hashlib.md5(obj[1]).digest()).decode()}

    @property
    def endpoint(self):
        return "http://127.0.0.1:" + str(self.server.server_port)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
