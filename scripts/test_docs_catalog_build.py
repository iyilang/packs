import importlib.util
import json
from pathlib import Path
import os
import signal
import subprocess
import sys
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

    def test_unavailable_repository_is_retried_and_recovers_with_same_identity(self):
        result_path = self.root / "results" / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
        result_path.mkdir(parents=True)
        (result_path / "record.json").write_text(json.dumps({
            "tag": "v1.0.0", "commit": COMMIT,
            "docs": {"status": "failed", "kind": "fetch", "reason": "repository unavailable or private"},
        }))

        def recovered(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({
                "tag": tag, "commit": commit, "docs": {"status": "built"},
            }))
            (output / "exports.json").write_text("{}")

        with mock.patch.object(catalog, "require_sandbox"), \
             mock.patch.object(catalog, "alias_for", return_value="p"), \
             mock.patch.object(catalog.docs_build, "build", side_effect=recovered) as runner:
            with mock.patch.object(catalog, "MAX_ATTEMPT_BUILDS", 0):
                self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper),
                                 (1, 0, 1))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper),
                             (1, 1, 0))
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper),
                             (1, 0, 1))
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(json.loads((result_path / "record.json").read_text())["docs"]["status"], "built")

    def test_unavailable_dependency_is_retried(self):
        output = self.root / "results" / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
        output.mkdir(parents=True)
        (output / "record.json").write_text(json.dumps({
            "tag": "v1.0.0", "commit": COMMIT,
            "docs": {"status": "failed", "kind": "fetch",
                     "reason": "dependency unavailable or private: github.com/o/dependency@v1.0.0"},
        }))

        def recovered(image, module, tag, commit, alias, compiler, lines, replacement, *, deadline=None, discovered=False):
            replacement.mkdir()
            (replacement / "record.json").write_text(json.dumps({
                "tag": tag, "commit": commit, "docs": {"status": "built"},
            }))
            (replacement / "exports.json").write_text("{}")

        with mock.patch.object(catalog, "require_sandbox"), \
             mock.patch.object(catalog, "alias_for", return_value="p"), \
             mock.patch.object(catalog.docs_build, "build", side_effect=recovered):
            self.assertEqual(catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper),
                             (1, 1, 0))
        self.assertEqual(json.loads((output / "record.json").read_text())["docs"]["status"], "built")

    def test_killed_retry_recovers_before_or_after_replacement(self):
        child = r'''
import json, os, signal, sys
from pathlib import Path
sys.path.insert(0, "scripts")
import docs_catalog_build as catalog
root, phase = Path(sys.argv[1]), sys.argv[2]
commit, image = "b" * 40, "sha256:" + "a" * 64
plan = {"schema": 1, "modules": [{"module": "github.com/o/p", "discovery": {"status": "complete"},
        "versions": [{"tag": "v1.0.0", "object": commit}]}]}
def built(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
    output.mkdir()
    (output / "record.json").write_text(json.dumps({"tag": tag, "commit": commit, "docs": {"status": "built"}}))
    (output / "exports.json").write_text("{}")
catalog.require_sandbox = lambda image: None
catalog.alias_for = lambda module, tag, lines: "p"
catalog.docs_build.build = built
rename = os.rename
def kill_after_rename(src, dst):
    rename(src, dst)
    if (phase == "backup" and str(dst).endswith(".previous")) or \
       (phase == "replacement" and str(src).endswith(".retry")):
        os.kill(os.getpid(), signal.SIGKILL)
os.rename = kill_after_rename
catalog.build_plan(plan, root, image, "0.22.0", None)
'''
        for phase in ("backup", "replacement"):
            with self.subTest(phase=phase):
                results = self.root / phase
                result_path = results / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
                result_path.mkdir(parents=True)
                (result_path / "record.json").write_text(json.dumps({
                    "tag": "v1.0.0", "commit": COMMIT, "docs": {"status": "failed", "kind": "budget"},
                }))
                killed = subprocess.run([sys.executable, "-c", child, str(results), phase],
                                        cwd=Path(__file__).resolve().parent.parent, capture_output=True, timeout=20)
                self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stderr.decode())

                def built(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
                    output.mkdir()
                    (output / "record.json").write_text(json.dumps({
                        "tag": tag, "commit": commit, "docs": {"status": "built"},
                    }))
                    (output / "exports.json").write_text("{}")

                with mock.patch.object(catalog, "require_sandbox"), \
                     mock.patch.object(catalog, "alias_for", return_value="p"), \
                     mock.patch.object(catalog.docs_build, "build", side_effect=built):
                    catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
                self.assertEqual(json.loads((result_path / "record.json").read_text())["docs"]["status"], "built")
                self.assertEqual(sorted(path.name for path in results.iterdir()), [result_path.name])

    def test_retry_recovery_preserves_backup_when_current_is_invalid(self):
        results = self.root / "results"
        output = results / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
        backup = output.with_name(output.name + ".previous")
        output.mkdir(parents=True)
        backup.mkdir()
        (output / "record.json").write_text(json.dumps({"tag": "wrong", "commit": COMMIT}))
        saved = json.dumps({"tag": "v1.0.0", "commit": COMMIT, "docs": {"status": "failed", "kind": "budget"}})
        (backup / "record.json").write_text(saved)
        with mock.patch.object(catalog, "require_sandbox"), self.assertRaisesRegex(ValueError, "identity mismatch"):
            catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
        self.assertEqual((backup / "record.json").read_text(), saved)

    def test_large_repository_is_bounded_without_excluding_another_package(self):
        oversized = [{"tag": f"v0.0.{i}", "object": COMMIT} for i in range(10001)]
        self.plan["modules"][0]["versions"] = oversized
        self.plan["modules"].append({
            "module": "github.com/o/other", "discovery": {"status": "complete"},
            "versions": [{"tag": "v1.0.0", "object": COMMIT}],
        })

        def build(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({
                "tag": tag, "commit": commit, "module": module, "docs": {"status": "failed", "kind": "compile"},
            }))

        with mock.patch.object(catalog, "require_sandbox"), \
             mock.patch.object(catalog, "alias_for", return_value="p"), \
             mock.patch.object(catalog.docs_build, "build", side_effect=build):
            total, built, reused = catalog.build_plan(self.plan, self.root / "results", IMAGE, "0.22.0", self.helper)

        package, other = self.plan["modules"]
        self.assertEqual((total, built, reused), (9, 9, 0))
        self.assertEqual([v["tag"] for v in package["versions"]], [f"v0.0.{i}" for i in range(10000, 9992, -1)])
        self.assertEqual(package["selection"]["deferred"], 9993)
        self.assertEqual(package["selection"]["total"], 10001)
        self.assertEqual([v["tag"] for v in other["versions"]], ["v1.0.0"])
        self.assertTrue((self.root / "results" / catalog.result_id(
            "github.com/o/other", "v1.0.0", COMMIT, "0.22.0", IMAGE) / "record.json").is_file())


    def test_retry_backoff_and_reserve_leave_capacity_for_fresh_work(self):
        self.plan["modules"] = [
            {"module": f"github.com/o/{name}", "discovery": {"status": "complete"},
             "versions": [{"tag": "v1.0.0", "object": COMMIT}]}
            for name in ("old1", "old2", "fresh")
        ]
        results = self.root / "results"
        for name in ("old1", "old2"):
            output = results / catalog.result_id(f"github.com/o/{name}", "v1.0.0", COMMIT, "0.22.0", IMAGE)
            output.mkdir(parents=True)
            (output / "record.json").write_text(json.dumps({
                "tag": "v1.0.0", "commit": COMMIT, "docs": {
                    "status": "failed", "kind": "fetch", "phase": "fetch", "reason": "unknown failure",
                    "retryable": True, "retry_after": 200, "retry_attempts": 1,
                },
            }))
        def build(image, module, tag, commit, alias, compiler, lines, output, *, deadline=None, discovered=False):
            output.mkdir()
            (output / "record.json").write_text(json.dumps({
                "tag": tag, "commit": commit, "docs": {
                    "status": "failed", "kind": "fetch", "phase": "fetch", "reason": "still unavailable",
                    "retryable": True, "retry_after": 0, "retry_attempts": 1,
                },
            }))
        with mock.patch.object(catalog, "require_sandbox"), \
             mock.patch.object(catalog, "alias_for", return_value="p"), \
             mock.patch.object(catalog, "MAX_ATTEMPT_BUILDS", 2), \
             mock.patch.object(catalog.time, "time", return_value=100), \
             mock.patch.object(catalog.docs_build, "build", side_effect=build) as runner:
            catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
            self.assertEqual([call.args[1] for call in runner.call_args_list], ["github.com/o/fresh"])
            runner.reset_mock()
            self.plan["modules"].append({
                "module": "github.com/o/fresh2", "discovery": {"status": "complete"},
                "versions": [{"tag": "v1.0.0", "object": COMMIT}],
            })
            with mock.patch.object(catalog.time, "time", return_value=201):
                catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
            called = [call.args[1] for call in runner.call_args_list]
            retried = [name for name in called if name in ("github.com/o/old1", "github.com/o/old2")]
            self.assertEqual(len(retried), 1)
            self.assertIn("github.com/o/fresh2", called)
            output = results / catalog.result_id(retried[0], "v1.0.0", COMMIT, "0.22.0", IMAGE)
            docs = json.loads((output / "record.json").read_text())["docs"]
            self.assertGreater(docs["retry_after"], 201)
            self.assertEqual(docs["retry_attempts"], 2)

    def test_missing_top_level_tag_recovers_after_cooldown_with_same_identity(self):
        results = self.root / "results"
        output = results / catalog.result_id("github.com/o/p", "v1.0.0", COMMIT, "0.22.0", IMAGE)
        output.mkdir(parents=True)
        (output / "record.json").write_text(json.dumps({
            "tag": "v1.0.0", "commit": COMMIT,
            "docs": {"status": "failed", "kind": "fetch", "phase": "fetch",
                     "reason": "fatal: Remote branch v1.0.0 not found in upstream origin",
                     "retryable": True, "retry_after": 200, "retry_attempts": 1},
        }))
        def recovered(image, module, tag, commit, alias, compiler, lines, replacement, *, deadline=None, discovered=False):
            replacement.mkdir()
            (replacement / "record.json").write_text(json.dumps({
                "tag": tag, "commit": commit, "docs": {"status": "built"},
            }))
            (replacement / "exports.json").write_text("{}")
        with mock.patch.object(catalog, "require_sandbox"), \
             mock.patch.object(catalog, "alias_for", return_value="p"), \
             mock.patch.object(catalog.docs_build, "build", side_effect=recovered) as runner:
            with mock.patch.object(catalog.time, "time", return_value=100):
                catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
            self.assertEqual(runner.call_count, 0)
            with mock.patch.object(catalog.time, "time", return_value=201):
                catalog.build_plan(self.plan, results, IMAGE, "0.22.0", self.helper)
            self.assertEqual(runner.call_count, 1)
        self.assertEqual(json.loads((output / "record.json").read_text())["docs"]["status"], "built")

if __name__ == "__main__":
    unittest.main()
