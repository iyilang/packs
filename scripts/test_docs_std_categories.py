import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
CATEGORIES = HERE / "docs_std_categories.json"


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pub = load("docs_publication")
std = load("docs_std")


def compiler_std_dir():
    """The std directory of the compiler in IYI or on PATH, found the way the bake finds it."""
    compiler = os.environ.get("IYI") or shutil.which("iyi")
    if not compiler:
        return None
    search = subprocess.run([compiler, "env", "IYI_PATH"], stdout=subprocess.PIPE, text=True, check=True, timeout=120).stdout
    for entry in search.strip().split(":"):
        if entry and (Path(entry) / "std").is_dir():
            return Path(entry) / "std"
    raise AssertionError("compiler search path contains no std directory")


class CategoryCheckTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.modules = [{"module": "std/json", "summary": "JSON."},
                        {"module": "std/math", "summary": ""},
                        {"module": "std/regex", "summary": "Regular expressions."}]
        self.data = {"schema": 1,
                     "categories": [{"slug": "text", "title": "Text", "description": "Strings.", "modules": ["std/regex"]},
                                    {"slug": "data", "title": "Data", "description": "Formats.", "modules": ["std/json", "std/math"]}],
                     "summaries": {"std/math": "`Math`: the functions."}}

    def tearDown(self):
        self.temp.cleanup()

    def check(self):
        path = self.root / "categories.json"
        path.write_text(json.dumps(self.data))
        return pub.std_categories(path, self.modules)

    def refused(self, pattern):
        with self.assertRaisesRegex(ValueError, pattern):
            self.check()

    def test_groups_and_curated_summaries_pass_through_in_order(self):
        groups, summaries = self.check()
        self.assertEqual([group["slug"] for group in groups], ["text", "data"])
        self.assertEqual(groups[1]["modules"], ["std/json", "std/math"])
        self.assertEqual(summaries, {"std/math": "`Math`: the functions."})

    def test_a_module_in_no_category_is_refused(self):
        self.modules.append({"module": "std/new", "summary": "New."})
        self.refused(r"std/new is in no category")

    def test_a_module_listed_twice_is_refused(self):
        self.data["categories"][0]["modules"].append("std/json")
        self.refused(r"std/json is listed twice: in text and in data")

    def test_a_category_naming_a_module_the_compiler_lacks_is_refused(self):
        self.data["categories"][0]["modules"].append("std/gone")
        self.refused(r"category text lists std/gone, which this compiler's standard library does not have")

    def test_every_error_is_reported_at_once(self):
        self.modules.append({"module": "std/new", "summary": "New."})
        self.data["categories"][0]["modules"].append("std/gone")
        with self.assertRaises(ValueError) as caught:
            self.check()
        self.assertIn("std/new is in no category", str(caught.exception))
        self.assertIn("lists std/gone", str(caught.exception))

    def test_a_module_without_any_summary_is_refused(self):
        del self.data["summaries"]["std/math"]
        self.refused(r"std/math has no summary")

    def test_a_curated_summary_shadowing_a_doc_comment_is_refused(self):
        self.data["summaries"]["std/json"] = "Another summary."
        self.refused(r"std/json has a summary in its doc comment")

    def test_a_curated_summary_for_an_unknown_module_is_refused(self):
        self.data["summaries"]["std/gone"] = "Gone."
        self.refused(r"summaries names std/gone")

    def test_malformed_or_repeated_categories_are_refused(self):
        self.data["categories"][0]["slug"] = "Text Group"
        self.refused(r"category 1 needs a slug")
        self.data["categories"][0]["slug"] = "data"
        self.refused(r"category slug data is used twice")
        self.data["categories"][0]["slug"] = "text"
        self.data["categories"][0]["title"] = "Data"
        self.refused(r"category title 'Data' is used twice")
        self.data["categories"] = []
        self.refused(r"categories must be a non-empty list")
        self.data = {"schema": 2}
        self.refused(r"unsupported schema")

    def test_duplicate_keys_are_refused_at_every_depth(self):
        path = self.root / "duplicates.json"
        cases = [
            '{"schema":1,"schema":1,"categories":[],"summaries":{}}',
            '{"schema":1,"categories":[{"slug":"a","slug":"b"}],"summaries":{}}',
            '{"schema":1,"categories":[],"summaries":{"std/math":"first","std/math":"second"}}',
            '{"schema":1,"categories":[],"summaries":{"std/json":"conflict"},"summaries":{}}',
        ]
        for text in cases:
            with self.subTest(text=text):
                path.write_text(text)
                with self.assertRaisesRegex(ValueError, "duplicate.*key"):
                    pub.std_categories(path, self.modules)

    def test_schema_requires_an_integer_not_a_boolean_or_float(self):
        for version in (True, 1.0):
            with self.subTest(version=version):
                self.data["schema"] = version
                self.refused("unsupported schema")

    def test_malformed_metadata_does_not_skip_member_diagnostics(self):
        self.data["categories"][0] = {
            "slug": None, "title": "Text", "description": None,
            "modules": ["std/gone", "std/json", "std/json", 42],
        }
        with self.assertRaises(ValueError) as caught:
            self.check()
        message = str(caught.exception)
        self.assertIn("category 1 needs", message)
        self.assertIn("category 1 lists std/gone", message)
        self.assertIn("std/json is listed twice: in category 1 and in category 1", message)
        self.assertIn("category 1 module 4 must be a string", message)
        self.assertIn("std/regex is in no category", message)
        self.data["categories"][0]["slug"] = "text"
        with self.assertRaises(ValueError) as caught:
            self.check()
        self.assertIn("category 1 lists std/gone", str(caught.exception))

    def test_publication_carries_the_groups_and_stays_reproducible(self):
        std_dir = self.root / "std"
        std_dir.mkdir()
        raw = b'{"package":"std","compiler":"0.22.0","modules":[{"module":"std/json","api":{}}]}'
        (std_dir / "exports.json").write_bytes(raw)
        import hashlib
        manifest = {"compiler": {"version": "0.22.0", "sha256": "a" * 64},
                    "export": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)},
                    "modules": [{"module": "std/json", "status": "built", "summary": "JSON.", "imports": []},
                                {"module": "std/math", "status": "empty", "summary": "", "imports": []},
                                {"module": "std/regex", "status": "empty", "summary": "Regular expressions.", "imports": []}]}
        (std_dir / "std.json").write_text(json.dumps(manifest))
        path = self.root / "categories.json"
        path.write_text(json.dumps(self.data))
        indexes = []
        for name in ("first", "second"):
            pub.make_std_publication(std_dir, "catalog", "target", self.root / name, reproducible=True, categories=path)
            indexes.append(json.loads((self.root / name / "publication.json").read_text())["index"])
        self.assertEqual(indexes[0], indexes[1])
        self.assertEqual([group["title"] for group in indexes[0]["std"]["categories"]], ["Text", "Data"])
        self.assertEqual(indexes[0]["std"]["summaries"], {"std/math": "`Math`: the functions."})
        self.data["categories"][1]["modules"].remove("std/math")
        path.write_text(json.dumps(self.data))
        with self.assertRaisesRegex(ValueError, "std/math is in no category"):
            pub.make_std_publication(std_dir, "catalog", "target", self.root / "refused", reproducible=True, categories=path)
        self.assertFalse((self.root / "refused").exists())


class RepositoryCategoriesTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("IYI") or shutil.which("iyi"), "requires the pinned iyi compiler")
    def test_every_std_module_of_the_pinned_compiler_is_grouped_and_summarized(self):
        std_dir = compiler_std_dir()
        sources = sorted(path for path in std_dir.glob("*.iyi") if not path.name.startswith("."))
        self.assertTrue(sources, "the compiler ships no std modules")
        modules = [{"module": "std/" + path.stem, "summary": std.summary(path)} for path in sources]
        groups, summaries = pub.std_categories(CATEGORIES, modules)
        placed = [name for group in groups for name in group["modules"]]
        self.assertEqual(sorted(placed), sorted(module["module"] for module in modules))
        for module in modules:
            self.assertTrue(module["summary"].strip() or summaries.get(module["module"], "").strip(), module["module"])


if __name__ == "__main__":
    unittest.main()
