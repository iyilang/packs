import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("docs_catalog_build", Path(__file__).with_name("docs_catalog_build.py"))
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)
IMAGE = "sha256:" + "a" * 64
COMMIT = "b" * 40


class CatalogBuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.helper = self.root / "lines"
        self.helper.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'alias':'p'}))\n")
        self.helper.chmod(0o755)
        self.plan = {"schema": 1, "modules": [{"module": "github.com/o/p", "discovery": {"status": "complete"},
                                               "versions": [{"tag": "v1.0.0", "object": COMMIT}]}]}

    def tearDown(self):
        self.temp.cleanup()

    def test_build_then_reuse_and_separate_compilers(self):
        def build(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({"tag": tag, "commit": commit, "docs": {"status": "failed"}}))
        with mock.patch.object(catalog, "require_sandbox"), mock.patch.object(catalog.docs_build, "build", side_effect=build) as runner:
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (1, 1, 0))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (1, 0, 1))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.23.0", self.helper), (1, 1, 0))
            self.assertEqual(runner.call_count, 2)

    def test_incomplete_discovery_never_looks_like_empty_catalog(self):
        self.plan["modules"][0]["discovery"] = {"status": "failed"}
        with self.assertRaisesRegex(ValueError, "incomplete"):
            catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper)

    def test_rejected_tag_does_not_block_later_tag(self):
        self.plan["modules"][0]["versions"].append({"tag": "v1.0.1", "object": COMMIT})
        def build(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            status = "failed" if tag == "v1.0.0" else "built"
            (output / "record.json").write_text(json.dumps({"tag": tag, "commit": commit, "docs": {"status": status}}))
            if status == "built":
                (output / "exports.json").write_text("{}")
        with mock.patch.object(catalog, "require_sandbox"), mock.patch.object(catalog.docs_build, "build", side_effect=build):
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (2, 2, 0))
        records = [json.loads(path.read_text()) for path in (self.root / "results").glob("*/record.json")]
        self.assertEqual([(r["tag"], r["docs"]["status"]) for r in sorted(records, key=lambda r: r["tag"])],
                         [("v1.0.0", "failed"), ("v1.0.1", "built")])

    def test_missing_sandbox_creates_no_results(self):
        with mock.patch.object(catalog, "require_sandbox", side_effect=RuntimeError("docker missing")):
            with self.assertRaisesRegex(RuntimeError, "docker missing"):
                catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper)
        self.assertFalse((self.root / "results").exists())

    def test_budget_records_are_retried_in_a_later_attempt(self):
        self.plan["modules"][0]["versions"].append({"tag": "v1.0.1", "object": COMMIT})
        def build(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({"tag": tag, "commit": commit, "docs": {"status": "failed", "kind": "compile"}}))
        with mock.patch.object(catalog, "require_sandbox"), mock.patch.object(catalog, "MAX_ATTEMPT_BUILDS", 1), mock.patch.object(catalog.docs_build, "build", side_effect=build) as runner:
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (2, 2, 0))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (2, 1, 1))
        self.assertEqual(runner.call_count, 2)

    def test_retry_does_not_discard_budget_record_on_sandbox_failure(self):
        result_path = self.root / "results" / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
        result_path.mkdir(parents=True)
        before = json.dumps({"tag": "v1.0.0", "commit": COMMIT, "docs": {"status": "failed", "kind": "budget"}})
        (result_path / "record.json").write_text(before)
        with mock.patch.object(catalog, "require_sandbox"), mock.patch.object(catalog.docs_build, "build", side_effect=RuntimeError("sandbox lost")):
            with self.assertRaisesRegex(RuntimeError, "sandbox lost"):
                catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper)
        self.assertEqual((result_path / "record.json").read_text(), before)


if __name__ == "__main__":
    unittest.main()
