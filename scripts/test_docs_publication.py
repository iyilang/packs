import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("docs_publication", Path(__file__).with_name("docs_publication.py"))
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)


class PublicationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.std = self.root / "std"
        self.std.mkdir()
        raw = b'{"package":"std","compiler":"0.22.0","modules":[{"module":"std/json","api":{}}]}'
        (self.std / "exports.json").write_bytes(raw)
        self.manifest = {"compiler": {"version": "0.22.0", "sha256": "a" * 64},
                         "export": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
                         "modules": [{"module": "std/json", "status": "built", "summary": "JSON.", "imports": []},
                                     {"module": "std/empty", "status": "empty", "summary": "", "imports": []}]}
        (self.std / "std.json").write_text(json.dumps(self.manifest))

    def tearDown(self):
        self.temp.cleanup()

    def test_assembled_index_and_raw_export(self):
        output = self.root / "publication"
        self.assertEqual(pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output), (2, 2))
        bundle = json.loads((output / "publication.json").read_text())
        self.assertEqual(bundle["index"]["std"]["modules"][1]["status"], "empty")
        self.assertEqual(bundle["records"][0]["path"], "builds/std/@v/0.22.0/std/json.json")
        self.assertEqual((output / "exports/std.json").read_bytes(), (self.std / "exports.json").read_bytes())
        with self.assertRaisesRegex(ValueError, "already exists"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output)

    def test_community_tag_is_required_and_content_addressed(self):
        image, commit, module, tag = "sha256:" + "a" * 64, "b" * 40, "github.com/o/p", "v1.0.0"
        plan = {"schema": 1, "modules": [{"module": module, "repo": "o/p", "name": "p", "description": "",
                                          "latest": tag, "discovery": {"status": "complete"},
                                          "versions": [{"tag": tag, "object": commit}]}]}
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan))
        results = self.root / "results"
        results.mkdir()
        output = self.root / "publication"
        with self.assertRaisesRegex(ValueError, "missing build result"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output, plan_path, results, image)
        result = results / pub.result_id(module, tag, commit, "0.22.0", image)
        result.mkdir()
        raw = b'{"package":"github.com/o/p","compiler":"0.22.0","modules":[{"module":"p","api":{}}]}'
        digest = hashlib.sha256(raw).hexdigest()
        (result / "exports.json").write_bytes(raw)
        record = {"tag": tag, "commit": commit, "date": "2026-12-01T00:00:00Z",
                  "mod": {"module": module, "require": []}, "install": {"alias": "p", "get": {"command": "iyi get", "ok": True}},
                  "imports": [], "docs": {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)}}
        (result / "record.json").write_text(json.dumps(record))
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output, plan_path, results, image)
        publication = json.loads((output / "publication.json").read_text())
        self.assertEqual(publication["index"]["modules"][0]["versions"][0]["tag"], tag)
        self.assertEqual((output / f"exports/{digest}.json").read_bytes(), raw)

    def test_corrupt_export_refused_without_publication(self):
        (self.std / "exports.json").write_bytes(b"{}")
        output = self.root / "publication"
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
