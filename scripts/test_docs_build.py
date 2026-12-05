import importlib.util
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("docs_build", Path(__file__).with_name("docs_build.py"))
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)
MARKER = b"IYI_DOCS_COMPILER_STARTED\n"
FETCH_MARKER = b"IYI_DOCS_FETCH_STARTED\n"
IMAGE = "sha256:" + "a" * 64
COMMIT = "b" * 40


def archive(entries):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as tar:
        for name, content in entries:
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    result.seek(0)
    return result


def fixture_archive():
    return archive([("source", None), ("cache", None), ("consumer", None),
                    ("source/iyi.mod", b"module github.com/o/p\n"),
                    ("consumer/iyi.mod", b"module example.test/consumer\n"),
                    ("tag-date", b"2026-12-01T12:00:00Z\n")])


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.lines = self.root / "lines"
        self.lines.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'imports':[{'kind':'module','module':'p','line':'import p::{Thing}'}]}))\n")
        self.lines.chmod(0o755)
        self.fetched = fixture_archive().read()
        self.raw = json.dumps({"package": "github.com/o/p", "compiler": "0.22.0", "modules": [{"module": "p", "api": {"types": []}}]}).encode()

    def tearDown(self):
        self.temp.cleanup()

    def fake_run(self, image, workspace, action, *args, stdout_sink=None):
        if action == "fetch":
            stdout_sink.write(self.fetched)
            return 0, b"", FETCH_MARKER
        if action == "doc":
            return 0, self.raw, MARKER
        return 0, b"", MARKER

    def test_build_records_exact_export_and_checked_line(self):
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=self.fake_run):
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "out")
        self.assertEqual(result["docs"]["status"], "built")
        self.assertEqual(result["imports"][0]["line"], "import p::{Thing}")
        self.assertTrue(result["imports"][0]["ok"])
        self.assertEqual((self.root / "out/exports.json").read_bytes(), self.raw)
        self.assertEqual(result["build"]["image"], IMAGE)
        self.assertEqual(result["build"]["compiler"], "0.22.0")
        self.assertEqual(result["build"]["inputs"], __import__("hashlib").sha256(self.fetched).hexdigest())
        self.assertEqual(json.loads((self.root / "out/record.json").read_text())["commit"], COMMIT)

    def test_unavailable_sandbox_never_becomes_compile_failure(self):
        def run(image, workspace, action, *args, stdout_sink=None):
            if action == "fetch":
                stdout_sink.write(fixture_archive().read())
                return 0, b"", FETCH_MARKER
            return 125, b"", b"docker unavailable"
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=run):
            with self.assertRaisesRegex(RuntimeError, "sandbox failed"):
                builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "out")
        self.assertFalse((self.root / "out").exists())

    def test_compiler_failure_is_recorded(self):
        def run(image, workspace, action, *args, stdout_sink=None):
            if action == "fetch":
                stdout_sink.write(fixture_archive().read())
                return 0, b"", FETCH_MARKER
            return 1, b"", MARKER + b"Error: invalid program\n"
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=run):
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "out")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "compile", "reason": "Error: invalid program"})
        self.assertFalse((self.root / "out/exports.json").exists())

    def test_archive_rejects_traversal_links_and_duplicate_names(self):
        for name in ("../escape", "/absolute", "source/../../escape"):
            with self.assertRaisesRegex(ValueError, "unsafe"):
                builder.unpack(archive([(name, b"x")]), self.root)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            builder.unpack(archive([("source/a", b"x"), ("source/a", b"y")]), self.root / "dupes")
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as tar:
            link = tarfile.TarInfo("source/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            tar.addfile(link)
        stream.seek(0)
        with self.assertRaisesRegex(ValueError, "link or special"):
            builder.unpack(stream, self.root)

    def test_archive_rejects_hardlinks_aliases_and_collisions(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w:gz") as tar:
            link = tarfile.TarInfo("source/link")
            link.type = tarfile.LNKTYPE
            link.linkname = "source/file"
            tar.addfile(link)
        stream.seek(0)
        with self.assertRaisesRegex(ValueError, "link or special"):
            builder.unpack(stream, self.root / "hardlink")
        for index, entries in enumerate((
            [("source//a", b"x")], [("./source/a", b"x")],
            [("source/a", b"x"), ("source/a/b", b"y")],
            [("source/a", None), ("source/a", b"x")],
            [("source/a", b"x"), ("source/a", None)],
        )):
            with self.subTest(entries=entries):
                with self.assertRaises(ValueError):
                    builder.unpack(archive(entries), self.root / f"collision-{index}")

    def test_archive_byte_and_member_ceilings(self):
        with mock.patch.object(builder, "MAX_FILE", 2):
            with self.assertRaisesRegex(builder.BudgetExceeded, "size limit"):
                builder.unpack(archive([("source/a", b"abc")]), self.root / "file-limit")
        with mock.patch.object(builder, "MAX_UNPACKED", 3):
            with self.assertRaisesRegex(builder.BudgetExceeded, "size limit"):
                builder.unpack(archive([("source/a", b"ab"), ("source/b", b"cd")]), self.root / "sum-limit")
        with mock.patch.object(builder, "MAX_MEMBERS", 1):
            with self.assertRaisesRegex(builder.BudgetExceeded, "too many"):
                builder.unpack(archive([("source/a", b"x"), ("source/b", b"y")]), self.root / "member-limit")

    def test_bad_tag_and_budget_become_results_but_missing_isolation_raises(self):
        def bad_archive(image, workspace, action, *args, stdout_sink=None):
            stdout_sink.write(archive([("source/../escape", b"x")]).read())
            return 0, b"", FETCH_MARKER
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=bad_archive):
            bad = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "bad")
        self.assertEqual(bad["docs"]["kind"], "rejected")
        self.assertFalse((self.root / "escape").exists())
        with mock.patch.object(builder.docs_sandbox, "run", return_value=(124, b"", FETCH_MARKER + b"timeout")):
            limited = builder.build(IMAGE, "github.com/o/p", "v1.0.1", COMMIT, "p", "0.22.0", self.lines, self.root / "limited")
        self.assertEqual(limited["docs"]["kind"], "budget")
        with mock.patch.object(builder.docs_sandbox, "run", return_value=(125, b"", b"docker missing")):
            with self.assertRaisesRegex(RuntimeError, "isolation"):
                builder.build(IMAGE, "github.com/o/p", "v1.0.2", COMMIT, "p", "0.22.0", self.lines, self.root / "missing")
        self.assertFalse((self.root / "missing").exists())

    def test_large_candidate_set_does_not_launch_checks(self):
        self.lines.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'imports':[{'kind':'module','module':'p','line':'import p'}] * 65}))\n")
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=self.fake_run) as sandbox:
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "many")
        self.assertEqual(result["docs"]["kind"], "budget")
        self.assertEqual([call.args[2] for call in sandbox.call_args_list], ["fetch", "doc"])


class FetchFailureRecordTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def fetch_fails(self, status, text, discovered=False):
        output = self.root / f"out-{len(list(self.root.glob('out-*')))}"
        with mock.patch.object(builder.docs_sandbox, "run", return_value=(status, b"", FETCH_MARKER + text)):
            return builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", None,
                                 output, discovered=discovered)

    def test_missing_tag_is_a_per_tag_fetch_record(self):
        result = self.fetch_fails(43, b"warning: Could not find remote branch v1.0.0 to clone.\n"
                                      b"fatal: Remote branch v1.0.0 not found in upstream origin\n")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "fetch",
                                          "reason": "fatal: Remote branch v1.0.0 not found in upstream origin"})

    def test_bad_requirement_is_a_per_tag_fetch_record(self):
        result = self.fetch_fails(45, b"Note: switching to 'abc'.\n"
                                      b"Error: get: github.com/o/p has no v1.0.0; its versions are v0.1.0, v0.2.0\n")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "fetch",
                                          "reason": "Error: get: github.com/o/p has no v1.0.0; its versions are v0.1.0, v0.2.0"})

    def test_credential_prompt_is_recorded_only_for_a_discovered_module(self):
        prompt = (b"error: unable to read askpass response from '/bin/false'\n"
                  b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n")
        result = self.fetch_fails(43, prompt, discovered=True)
        self.assertEqual(result["docs"], {"status": "failed", "kind": "fetch",
                                          "reason": "repository unavailable or private"})
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(43, prompt)

    def test_other_fetch_failures_stay_fail_closed(self):
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(43, b"fatal: unable to access 'https://github.com/o/p.git/': Could not resolve host\n")
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(43, b"warning: Could not find remote branch v1.0.0 to clone.\n"
                                 b"fatal: Remote branch v1.0.0 not found in upstream origin\n"
                                 b"fatal: unrelated failure\n")
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(45, b"Error: get: github.com/o/p has no v1.0.0; its versions are v0.1.0\n"
                                 b"Error: unrelated failure\n")

    def test_missing_tag_without_the_warning_line_is_still_recorded(self):
        result = self.fetch_fails(43, b"fatal: Remote branch v1.0.0 not found in upstream origin\n")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "fetch",
                                          "reason": "fatal: Remote branch v1.0.0 not found in upstream origin"})

    def test_missing_nested_dependency_is_a_per_tag_fetch_failure(self):
        text = (
            b"Error: get: cannot fetch github.com/o/dependency v1.0.0 from https://github.com/o/dependency.git:\n"
            b"error: unable to read askpass response from '/bin/false'\n"
            b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
            b"A version is a git tag, `v1.0.0`, on the repository the path names.\n"
        )
        result = self.fetch_fails(45, text, discovered=True)
        self.assertEqual(result["docs"], {
            "status": "failed", "kind": "fetch",
            "reason": "dependency unavailable or private: github.com/o/dependency@v1.0.0",
        })

    def test_nested_dependency_infrastructure_failure_stays_fatal(self):
        text = (
            b"Error: get: cannot fetch github.com/o/dependency v1.0.0 from https://github.com/o/dependency.git:\n"
            b"fatal: unable to access 'https://github.com/o/dependency.git/': Could not resolve host: github.com\n"
            b"A version is a git tag, `v1.0.0`, on the repository the path names.\n"
        )
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(45, text, discovered=True)

    def test_missing_nested_tag_is_a_per_tag_fetch_failure(self):
        text = (
            b"Error: get: cannot fetch github.com/o/dependency v1.0.0 from https://github.com/o/dependency.git:\n"
            b"warning: Could not find remote branch v1.0.0 to clone.\n"
            b"fatal: Remote branch v1.0.0 not found in upstream origin\n"
            b"A version is a git tag, `v1.0.0`, on the repository the path names.\n"
        )
        result = self.fetch_fails(45, text, discovered=True)
        self.assertEqual(result["docs"]["reason"],
                         "dependency version unavailable: github.com/o/dependency@v1.0.0")

    def test_mismatched_nested_remote_stays_fatal(self):
        text = (
            b"Error: get: cannot fetch github.com/o/dependency v1.0.0 from https://github.com/o/other.git:\n"
            b"error: unable to read askpass response from '/bin/false'\n"
            b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
            b"A version is a git tag, `v1.0.0`, on the repository the path names.\n"
        )
        with self.assertRaisesRegex(RuntimeError, "could not be established"):
            self.fetch_fails(45, text, discovered=True)

    def test_fetch_oom_is_a_per_tag_budget_failure(self):
        result = self.fetch_fails(137, b"IYI_DOCS_OOM_KILLED\n")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "budget",
                                          "reason": "dependency fetch exceeded its memory budget"})

    def test_sandbox_failure_remains_fatal_even_with_oom_marker(self):
        with self.assertRaisesRegex(RuntimeError, "isolation was established"):
            self.fetch_fails(125, b"IYI_DOCS_OOM_KILLED\n")


if __name__ == "__main__":
    unittest.main()
