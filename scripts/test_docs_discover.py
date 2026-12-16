import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("docs_discover", Path(__file__).with_name("docs_discover.py"))
discover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(discover)


def row(char, tag):
    return char * 40 + "\trefs/tags/" + tag + "\n"


class DiscoveryTest(unittest.TestCase):
    def test_shared_module_and_tag_fixtures(self):
        path = Path(__file__).resolve().parent.parent / "spec/fixtures/docs/module-paths.json"
        fixtures = json.loads(path.read_text())
        for module in fixtures["valid_modules"]:
            with self.subTest(module=module):
                discover.parse_module(module)
        for module in fixtures["invalid_modules"]:
            with self.subTest(module=module), self.assertRaises(ValueError):
                discover.parse_module(module)
        for tag in fixtures["valid_tags"]:
            with self.subTest(tag=tag):
                self.assertIsNotNone(discover.parse_version(tag))
        for tag in fixtures["invalid_tags"]:
            with self.subTest(tag=tag):
                self.assertIsNone(discover.parse_version(tag))

    def test_stable_precedes_newer_prerelease_and_major_versions_are_scoped(self):
        refs = (row("a", "v1.10.0-rc.1") + row("b", "v1.9.0") + row("c", "v0.9.0") +
                row("d", "v2.1.0") + row("e", "v1.09.0") + row("f", "unrelated"))
        entries = discover.refs_from_output(refs, "github.com/owner/package")
        self.assertEqual([entry["tag"] for entry in entries], ["v1.9.0", "v0.9.0", "v1.10.0-rc.1"])
        self.assertTrue(all(entry["docs"]["status"] == "pending" for entry in entries))
        entries = discover.refs_from_output(refs, "github.com/owner/package/v2")
        self.assertEqual([entry["tag"] for entry in entries], ["v2.1.0"])

    def test_annotated_tag_uses_peeled_object(self):
        refs = row("a", "v1.0.0") + row("b", "v1.0.0^{}")
        self.assertEqual(discover.refs_from_output(refs, "github.com/o/p")[0]["object"], "b" * 40)
        with self.assertRaisesRegex(ValueError, "without its tag"):
            discover.refs_from_output(row("b", "v1.0.0^{}"), "github.com/o/p")

    def test_versions_reject_invalid_numeric_prereleases(self):
        self.assertIsNone(discover.parse_version("v1.0.0-rc.01"))
        self.assertIsNotNone(discover.parse_version("v1.0.0-rc.1+build.2"))
        self.assertIsNone(discover.parse_version("v2147483648.0.0"))

    def test_invalid_path_and_malformed_refs_are_failures(self):
        for path in ("github.com/Owner/pkg", "github.com/o/../x", "github.com/o/p/--help", "other/o/p"):
            with self.assertRaises(ValueError):
                discover.parse_module(path)
        with self.assertRaises(ValueError):
            discover.refs_from_output("invalid\trefs/tags/v1.0.0\n", "github.com/o/p")

    def test_failed_lookup_is_recorded_not_empty_success(self):
        catalog = {"packages": [{"distribution": "GitHub", "module": "github.com/o/good"},
                                {"distribution": "GitHub", "module": "github.com/o/bad"},
                                {"distribution": "Standard library", "module": "std/json"}]}
        def fetch(module):
            if module.endswith("bad"):
                raise RuntimeError("unreachable")
            return discover.refs_from_output(row("a", "v1.0.0"), module)
        plan, failed = discover.make_plan(catalog, fetch)
        self.assertTrue(failed)
        self.assertEqual(len(plan["modules"]), 2)
        self.assertEqual(plan["modules"][0]["latest"], "v1.0.0")
        self.assertEqual(plan["modules"][1]["discovery"], {"status": "failed", "reason": "unreachable"})

    def test_plan_keeps_readme_markdown(self):
        source = {"packages": [{"distribution": "GitHub", "module": "github.com/o/p",
                                "readme_markdown": "Normal **Markdown**"}]}
        plan, failed = discover.make_plan(source, lambda _: [])
        self.assertFalse(failed)
        self.assertEqual(plan["modules"][0]["readme_markdown"], "Normal **Markdown**")

    def test_global_admission_defers_versions_fairly_and_keeps_counts(self):
        source = {"packages": [
            {"distribution": "GitHub", "module": "github.com/o/first"},
            {"distribution": "GitHub", "module": "github.com/o/second"},
        ]}
        def fetch(_):
            return [{"tag": f"v1.0.{i}", "object": "a" * 40} for i in range(4)]
        with mock.patch.object(discover, "MAX_SELECTED_PER_MODULE", 2), \
             mock.patch.object(discover, "MAX_SELECTED_PER_PLAN", 3):
            plan, failed = discover.make_plan(source, fetch)
            self.assertFalse(failed)
            self.assertEqual([[v["tag"] for v in m["versions"]] for m in plan["modules"]],
                             [["v1.0.3", "v1.0.2"], ["v1.0.3"]])
            self.assertEqual([m["selection"]["deferred"] for m in plan["modules"]], [2, 3])
            discover.select_plan_versions(plan)
            self.assertEqual([m["selection"]["total"] for m in plan["modules"]], [4, 4])
        with mock.patch.object(discover, "MAX_SELECTED_PER_MODULE", 2), \
             mock.patch.object(discover, "MAX_SELECTED_PER_PLAN", 1):
            discover.select_plan_versions(plan)
            self.assertEqual(plan["modules"][1]["versions"], [])
            self.assertIsNone(plan["modules"][1]["latest"])
            self.assertEqual(plan["modules"][1]["selection"]["deferred"], 4)

    def test_repository_tag_overflow_does_not_veto_other_packages(self):
        source = {"packages": [
            {"distribution": "GitHub", "module": "github.com/o/overflow"},
            {"distribution": "GitHub", "module": "github.com/o/good"},
        ]}
        def fetch(module):
            refs = row("a", "v1.0.0")
            if module.endswith("overflow"):
                refs += row("b", "v1.0.1") + row("c", "v1.0.2")
            return discover.refs_from_output(refs, module)
        with mock.patch.object(discover, "MAX_TAGS", 2):
            plan, failed = discover.make_plan(source, fetch)
        self.assertFalse(failed)
        self.assertEqual(plan["modules"][0]["discovery"]["status"], "deferred")
        self.assertEqual(plan["modules"][1]["versions"][0]["tag"], "v1.0.0")

    def test_raw_listing_overflow_is_deferred_even_if_git_exits_nonzero(self):
        def popen(*args, **kwargs):
            kwargs["stdout"].write(b"x" * 32)
            process = mock.Mock()
            process.wait.return_value = 1
            return process
        source = {"packages": [
            {"distribution": "GitHub", "module": "github.com/o/overflow"},
            {"distribution": "GitHub", "module": "github.com/o/good"},
        ]}
        def fetch(module):
            return (discover.list_remote(module, "/tmp") if module.endswith("overflow")
                    else discover.refs_from_output(row("a", "v1.0.0"), module))
        with mock.patch.object(discover, "MAX_REF_BYTES", 32), \
             mock.patch.object(discover.subprocess, "Popen", side_effect=popen):
            plan, failed = discover.make_plan(source, fetch)
        self.assertFalse(failed)
        self.assertEqual(plan["modules"][0]["discovery"]["status"], "deferred")
        self.assertEqual(plan["modules"][1]["versions"][0]["tag"], "v1.0.0")


if __name__ == "__main__":
    unittest.main()
