import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
        self.assertRegex(bundle["records"][0]["path"], r"^builds/std/@v/0\.22\.0/std/json/[0-9a-f]{64}\.json$")
        self.assertEqual((output / "exports/std.json").read_bytes(), (self.std / "exports.json").read_bytes())
        with self.assertRaisesRegex(ValueError, "already exists"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output)

    def test_package_listing_flag_is_preserved(self):
        plan = {"schema": 1, "modules": [{
            "module": "github.com/o/p", "repo": "o/p", "name": "p", "description": "",
            "latest": None, "discovery": {"status": "complete"}, "listed": False, "versions": []
        }]}
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan))
        results = self.root / "results"
        results.mkdir()
        output = self.root / "publication"
        pub.make_std_publication(self.std, "catalog", "darwin-arm64", output,
                                 plan_path, results, "c" * 64)
        package = json.loads((output / "publication.json").read_text())["index"]["modules"][0]
        self.assertIs(package["listed"], False)

    def test_reproducible_std_generation_tracks_its_inputs(self):
        first, second, changed = (self.root / name for name in ("first", "second", "changed"))
        with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "0"}):
            pub.make_std_publication(self.std, "catalog.json", "x86_64-linux-gnu", first, reproducible=True)
            pub.make_std_publication(self.std, "catalog.json", "x86_64-linux-gnu", second, reproducible=True)
            one = json.loads((first / "publication.json").read_text())["index"]
            two = json.loads((second / "publication.json").read_text())["index"]
            self.assertEqual(one, two)
            self.assertRegex(one["generation"], r"^std-[0-9a-f]{64}$")
            self.assertEqual(one["generated_at"], "1970-01-01T00:00:00Z")
            self.manifest["modules"][0]["summary"] = "Changed."
            (self.std / "std.json").write_text(json.dumps(self.manifest))
            pub.make_std_publication(self.std, "catalog.json", "x86_64-linux-gnu", changed, reproducible=True)
            three = json.loads((changed / "publication.json").read_text())["index"]
            self.assertNotEqual(one["generation"], three["generation"])

    def test_community_tag_is_required_and_content_addressed(self):
        image, commit, module, tag = "sha256:" + "a" * 64, "b" * 40, "github.com/o/p", "v1.0.0"
        plan = {"schema": 1, "modules": [{"module": module, "repo": "o/p", "name": "p", "description": "",
                                          "latest": tag, "discovery": {"status": "complete"},
                                          "versions": [{"tag": tag, "object": commit}]}]}
        plan["modules"][0]["readme_markdown"] = "## Usage\n\n<script>alert(1)</script>"
        plan["modules"].append({
            "module": "github.com/o/overflow", "repo": "o/overflow", "name": "overflow",
            "description": "", "latest": None, "discovery": {"status": "deferred", "reason": "listing limit"},
            "versions": [],
        })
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
        record["build"] = {"image": image, "compiler": "0.22.0", "inputs": "e" * 64}
        (result / "record.json").write_text(json.dumps(record))
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output, plan_path, results, image)
        publication = json.loads((output / "publication.json").read_text())
        self.assertEqual(publication["index"]["modules"][0]["versions"][0]["tag"], tag)
        self.assertEqual(publication["index"]["modules"][0]["readme_markdown"], plan["modules"][0]["readme_markdown"])
        self.assertEqual(publication["index"]["modules"][1]["discovery"]["status"], "deferred")
        self.assertEqual(publication["index"]["modules"][1]["versions"], [])
        self.assertEqual(publication["index"]["modules"][0]["selection"],
                         {"total": 1, "deferred": 0, "per_module_limit": 8})
        self.assertEqual((output / f"exports/{digest}.json").read_bytes(), raw)
        first = publication["index"]["modules"][0]["versions"][0]
        self.assertRegex(first["record"], rf"^builds/github\.com/o/p/@v/v1\.0\.0/0\.22\.0/{commit}/[0-9a-f]{{64}}\.json$")
        corrected = dict(record)
        corrected["imports"] = [{"kind": "root", "module": "p", "line": "import p", "ok": False}]
        new_image = "sha256:" + "c" * 64
        corrected["build"] = {"image": new_image, "compiler": "0.22.0", "inputs": "f" * 64}
        corrected_result = results / pub.result_id(module, tag, commit, "0.22.0", new_image)
        corrected_result.mkdir()
        (corrected_result / "record.json").write_text(json.dumps(corrected))
        (corrected_result / "exports.json").write_bytes(raw)
        corrected_output = self.root / "corrected"
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", corrected_output, plan_path, results, new_image)
        second = json.loads((corrected_output / "publication.json").read_text())["index"]["modules"][0]["versions"][0]
        self.assertEqual(second["build"], corrected["build"])
        self.assertNotEqual(first["record"], second["record"])
        self.assertEqual(json.loads((output / "publication.json").read_text())["index"]["modules"][0]["versions"][0], first)

    def test_standard_corrected_rebuild_has_distinct_record(self):
        first_output = self.root / "first"
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", first_output)
        first = json.loads((first_output / "publication.json").read_text())["index"]["std"]["modules"][0]
        self.manifest["modules"][0]["summary"] = "Corrected summary."
        (self.std / "std.json").write_text(json.dumps(self.manifest))
        second_output = self.root / "second"
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", second_output)
        second = json.loads((second_output / "publication.json").read_text())["index"]["std"]["modules"][0]
        self.assertNotEqual(first["record"], second["record"])
        self.assertEqual(json.loads((first_output / "publication.json").read_text())["index"]["std"]["modules"][0], first)

    @unittest.skipUnless(os.environ.get("IYI") or shutil.which("iyi"), "requires iyi compiler")
    def test_publisher_preserves_previous_generation_after_corrected_rebuild(self):
        module, tag, commit = "github.com/o/p", "v1.0.0", "b" * 40
        image = "sha256:" + "a" * 64
        plan = {"schema": 1, "modules": [{"module": module, "repo": "o/p", "name": "p", "description": "",
                                          "latest": tag, "discovery": {"status": "complete"},
                                          "versions": [{"tag": tag, "object": commit}]}]}
        plan["modules"].append({
            "module": "github.com/o/overflow", "repo": "o/overflow", "name": "overflow",
            "description": "", "latest": None, "discovery": {"status": "deferred", "reason": "listing limit"},
            "versions": [],
        })
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(plan))
        results = self.root / "results"
        results.mkdir()
        result = results / pub.result_id(module, tag, commit, "0.22.0", image)
        result.mkdir()
        raw = b'{"package":"github.com/o/p","compiler":"0.22.0","modules":[{"module":"p","api":{}}]}'
        digest = hashlib.sha256(raw).hexdigest()
        record = {"tag": tag, "commit": commit, "date": "2026-12-01T00:00:00Z",
                  "mod": {"module": module, "require": []},
                  "install": {"alias": "p", "get": {"command": "iyi get", "ok": True}}, "imports": [],
                  "docs": {"status": "built", "exports": f"exports/sha256/{digest}.json", "bytes": len(raw)}}
        (result / "record.json").write_text(json.dumps(record))
        (result / "exports.json").write_bytes(raw)
        first = self.root / "first-publication"
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", first, plan_path, results, image)
        store = self.root / "store"
        store.mkdir()
        env = os.environ.copy()
        env["DOCS_DIR"] = str(store)
        env["DOCS_PUBLICATION"] = str(first)
        command = [env.get("IYI") or shutil.which("iyi"), "run", "scripts/docs_publish.iyi", "--no-color"]
        subprocess.run(command, cwd=Path(__file__).resolve().parent.parent, env=env, check=True, capture_output=True, text=True, timeout=60)
        previous_index_path = (store / "current").read_text().split()[0]
        previous_index = (store / previous_index_path).read_bytes()
        self.assertEqual(json.loads(previous_index)["modules"][1]["discovery"]["status"], "deferred")
        previous_record = json.loads(previous_index)["modules"][0]["versions"][0]["record"]
        previous_record_bytes = (store / previous_record).read_bytes()
        next_image = "sha256:" + "c" * 64
        result = results / pub.result_id(module, tag, commit, "0.22.0", next_image)
        result.mkdir()
        record["date"] = None
        record["mod"] = None
        record["docs"] = {"status": "failed", "reason": "budget"}
        (result / "record.json").write_text(json.dumps(record))
        corrected = self.root / "corrected-publication"
        pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", corrected, plan_path, results, next_image)
        env["DOCS_PUBLICATION"] = str(corrected)
        subprocess.run(command, cwd=Path(__file__).resolve().parent.parent, env=env, check=True, capture_output=True, text=True, timeout=60)
        current_path = (store / "current").read_text().split()[0]
        self.assertNotEqual(current_path, previous_index_path)
        current_index = json.loads((store / current_path).read_text())
        self.assertIsNone(current_index["modules"][0]["versions"][0]["date"])
        self.assertNotEqual(current_index["modules"][0]["versions"][0]["record"], previous_record)
        self.assertEqual((store / previous_index_path).read_bytes(), previous_index)
        self.assertEqual((store / previous_record).read_bytes(), previous_record_bytes)
        plan["modules"][0]["versions"].append({"tag": "v2.0.0", "object": "d" * 40})
        plan_path.write_text(json.dumps(plan))
        incomplete = self.root / "incomplete-publication"
        with self.assertRaisesRegex(ValueError, "missing build result"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", incomplete, plan_path, results, next_image)
        self.assertFalse(incomplete.exists())
        self.assertEqual((store / "current").read_text().split()[0], current_path)

    def test_corrupt_export_refused_without_publication(self):
        (self.std / "exports.json").write_bytes(b"{}")
        output = self.root / "publication"
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            pub.make_std_publication(self.std, "catalog.json", "darwin-arm64", output)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
