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
        def build(image, module, tag, commit, alias, compiler, lines, output):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({"tag": tag, "commit": commit, "docs": {"status": "failed"}}))
        with mock.patch.object(catalog.docs_build, "build", side_effect=build) as runner:
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (1, 1, 0))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper), (1, 0, 1))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.23.0", self.helper), (1, 1, 0))
            self.assertEqual(runner.call_count, 2)

    def test_incomplete_discovery_never_looks_like_empty_catalog(self):
        self.plan["modules"][0]["discovery"] = {"status": "failed"}
        with self.assertRaisesRegex(ValueError, "incomplete"):
            catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper)


if __name__ == "__main__":
    unittest.main()
