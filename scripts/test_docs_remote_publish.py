import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from docs_gcs import GCS, GcsError
from docs_remote_publish import publish, publish_filtered
from docs_store_mirror import mirror
from fake_gcs import FakeGCS
import docs_publication


class RemotePublicationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.server = FakeGCS().__enter__()
        self.client = GCS("test", endpoint=self.server.endpoint, token=lambda: "test")
        self.std = self.root / "std"
        self.std.mkdir()
        raw = b'{"package":"std","compiler":"0.22.0","modules":[{"module":"std/json","api":{}}]}'
        (self.std / "exports.json").write_bytes(raw)
        (self.std / "std.json").write_text(json.dumps({
            "compiler": {"version": "0.22.0", "sha256": "a" * 64},
            "export": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
            "modules": [{"module": "std/json", "status": "built", "summary": "JSON.", "imports": []}]}))
        self.module = "github.com/o/p"
        self.image = "c" * 64
        self.plan = {"schema": 1, "modules": [{"module": self.module, "repo": "o/p", "name": "p", "description": "", "latest": None, "discovery": {"status": "complete"}, "listed": False, "versions": []}]}
        self.plan_path = self.root / "plan.json"
        self.results = self.root / "results"
        self.results.mkdir()
        self.publisher = Path(__file__).resolve().parent.parent / "bin/docs_publish"
        self.reader = self.publisher.with_name("docs_read_current")

    def tearDown(self):
        self.server.__exit__(None, None, None)
        self.tmp.cleanup()

    def run_publish(self, **kwargs):
        self.plan_path.write_text(json.dumps(self.plan))
        return publish("test", self.std, "catalog", "darwin-arm64", self.plan_path, self.results, self.image,
                       gcs=self.client, publisher=self.publisher, **kwargs)

    def add_release(self):
        tag, commit = "v1.0.0", "b" * 40
        package = self.plan["modules"][0]
        package["latest"] = tag
        package["versions"] = [{"tag": tag, "object": commit}]
        folder = self.results / docs_publication.result_id(self.module, tag, commit, "0.22.0", self.image)
        folder.mkdir()
        raw = b'{"package":"github.com/o/p","compiler":"0.22.0","modules":[{"module":"p","api":{}}]}'
        digest = hashlib.sha256(raw).hexdigest()
        record = {"tag": tag, "commit": commit, "date": "2026-12-01T00:00:00Z",
                  "mod": {"module": self.module, "require": []},
                  "install": {"alias": "p", "get": {"command": "iyi get", "ok": True}}, "imports": [],
                  "docs": {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)}}
        (folder / "record.json").write_text(json.dumps(record))
        (folder / "exports.json").write_bytes(raw)

    def assert_mirror(self, generation):
        path = self.root / ("mirror-" + generation)
        self.assertEqual(mirror(self.client, path), generation)
        result = subprocess.run([str(self.reader)], env={**os.environ, "DOCS_DIR": str(path)},
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout.splitlines()[0])

    def test_publish_incremental_pin_and_mirror(self):
        first = self.run_publish()
        writes = [name for method, name in self.server.calls if method == "POST"]
        self.assertEqual(writes[-1], "current")
        self.assertEqual(writes[-2], "index/" + first["generation"] + ".json")
        self.assertTrue(all(name.startswith(("exports/", "builds/")) for name in writes[:-2]))
        index = self.assert_mirror(first["generation"])
        self.assertIs(index["modules"][0]["listed"], False)
        self.server.calls.clear()
        self.assertFalse(self.run_publish()["published"])
        self.assertFalse([c for c in self.server.calls if c[0] == "POST"])
        self.add_release()
        self.server.calls.clear()
        second = self.run_publish()
        writes = [name for method, name in self.server.calls if method == "POST"]
        self.assertEqual(len(writes), 4)
        self.assertEqual([name.split('/')[0] for name in writes], ["exports", "builds", "index", "current"])
        self.assert_mirror(second["generation"])
        pinned = self.run_publish(pin_generation=first["generation"])
        self.assertTrue(pinned["published"])
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())
        self.assertFalse(any(method == "DELETE" for method, _ in self.server.calls))

    def test_removal_and_filtered_pin_are_atomic(self):
        first = self.run_publish()
        old_generation = self.client.get("current")[1]
        self.server.calls.clear()
        removed = publish_filtered("test", [], gcs=self.client, expected_generation=old_generation,
                                   reader=self.reader)
        self.assertTrue(removed["published"])
        self.assertEqual(self.assert_mirror(removed["generation"])["modules"], [])
        self.assertEqual([name for method, name in self.server.calls if method == "POST" and name == "current"],
                         ["current"])
        current_generation = self.client.get("current")[1]
        self.server.calls.clear()
        pinned = publish_filtered("test", [], gcs=self.client, source_generation=first["generation"],
                                  expected_generation=current_generation, reader=self.reader)
        self.assertTrue(pinned["published"])
        self.assertEqual(self.assert_mirror(pinned["generation"])["modules"], [])
        self.assertEqual([name for method, name in self.server.calls if method == "POST" and name == "current"],
                         ["current"])
        safe_generation = self.client.get("current")[1]
        restored = publish_filtered("test", [self.module], gcs=self.client, source_generation=first["generation"],
                                    expected_generation=safe_generation, reader=self.reader)
        self.assertEqual(restored["generation"], first["generation"])
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())

    def test_filtered_snapshot_refuses_corrupt_retained_objects(self):
        first = self.run_publish()
        generation = self.client.get("current")[1]
        name = next(name for name in self.server.objects if name.startswith("exports/"))
        object_generation, data = self.server.objects[name]
        self.server.history[(name, object_generation)] = (object_generation, data + b"x")
        with self.assertRaises(ValueError):
            publish_filtered("test", [], gcs=self.client, expected_generation=generation, reader=self.reader)
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())

    def test_cas_conflict_and_ambiguous_success(self):
        first = self.run_publish()
        self.add_release()
        self.server.cas_failure = "conflict"
        with self.assertRaises(GcsError) as failure:
            self.run_publish()
        self.assertEqual(failure.exception.status, 412)
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())
        self.server.cas_failure = "timeout"
        self.assertTrue(self.run_publish()["published"])
        self.assertFalse(any(method == "DELETE" for method, _ in self.server.calls))

    def test_conflicting_immutable_object_aborts(self):
        first = self.run_publish()
        self.add_release()
        name = next(name for name in self.server.objects if name.startswith("exports/"))
        generation, data = self.server.objects[name]
        self.server.objects[name] = (generation, b"x" * len(data))
        with self.assertRaisesRegex(ValueError, "immutable object conflict"):
            self.run_publish()
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())

    def test_cas_timeout_without_commit_is_failure(self):
        first = self.run_publish()
        self.add_release()
        self.server.cas_failure = "timeout_before"
        with self.assertRaises(GcsError):
            self.run_publish()
        self.assertEqual(self.client.get("current")[0], first["pointer"].encode())

    def test_expected_generation_refuses_stale_plans_and_pins(self):
        first = b"index/first.json " + b"a" * 64 + b"\n"
        second = b"index/second.json " + b"b" * 64 + b"\n"
        self.client.create("current", first)
        old_generation = self.client.get("current")[1]
        self.client.cas("current", second, old_generation)
        self.server.calls.clear()
        for pin in (None, "first"):
            with self.subTest(pin=pin), self.assertRaises(GcsError) as failure:
                self.run_publish(pin_generation=pin, expected_generation=old_generation)
            self.assertEqual(failure.exception.status, 412)
            self.assertEqual(self.client.get("current")[0], second)
        self.assertFalse([call for call in self.server.calls if call[0] == "POST"])

    def test_retry_is_bounded_and_does_not_retry_cas(self):
        self.client.create("builds/example", b"data")
        self.server.failures = [429, 503]
        self.assertEqual(self.client.get("builds/example")[0], b"data")
        self.server.failures = [503, 503, 503]
        with self.assertRaises(GcsError):
            self.client.metadata("builds/example")
        attempts = [c for c in self.server.calls if c == ("GET", "builds/example")]
        self.assertEqual(len(attempts), 7)

    def test_rejects_invalid_listed_flag(self):
        self.plan["modules"][0]["listed"] = "false"
        with self.assertRaisesRegex(ValueError, "invalid listed flag"):
            self.run_publish()
        self.assertIsNone(self.client.get("current"))

    def test_bounded_gcs_read_refuses_oversize(self):
        self.client.create("builds/large", b"12345")
        with self.assertRaises(ValueError):
            self.client.get("builds/large", max_bytes=4)
        self.assertEqual(self.client.get("builds/large", max_bytes=5)[0], b"12345")

    def test_existing_403_and_412_are_verified(self):
        self.client.create("builds/a", b"same")
        for status in (403, 412):
            self.server.existing_status = status
            self.client.create("builds/a", b"same")
            with self.assertRaises(GcsError):
                self.client.create("builds/a", b"evil")

    def test_mirror_rejects_corruption_and_traversal(self):
        result = self.run_publish()
        name = next(name for name in self.server.objects if name.startswith("builds/"))
        generation, data = self.server.objects[name]
        self.server.history[(name, generation)] = (generation, data + b"x")
        with self.assertRaisesRegex(ValueError, "object (digest|size) mismatch"):
            mirror(self.client, self.root / "bad")
        with self.assertRaisesRegex(ValueError, "invalid current pointer"):
            mirror(self.client, self.root / "bad2", b"index/../x.json " + b"a" * 64 + b"\n")


if __name__ == "__main__":
    unittest.main()
