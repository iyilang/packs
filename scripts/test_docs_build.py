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


class ExportLimitsTest(unittest.TestCase):
    def test_rejects_large_deep_and_duplicate_exports(self):
        with self.assertRaises(builder.BudgetExceeded):
            builder.validate_export(b' ' * (builder.MAX_EXPORT_BYTES + 1))
        with self.assertRaises(builder.Rejected):
            builder.validate_export(b'[' * 49 + b']' * 49)
        with self.assertRaises(builder.Rejected):
            builder.validate_export(b'{"package":"first","package":"second"}')

    def test_rejects_quadratic_import_input(self):
        document = {"modules": [{"api": {"functions": [{"name": str(i)} for i in range(4097)]}}]}
        with self.assertRaises(builder.BudgetExceeded):
            builder.validate_export(json.dumps(document).encode())
        document["modules"][0]["api"]["functions"].pop()
        self.assertEqual(len(builder.validate_export(json.dumps(document).encode())["modules"]), 1)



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

    def test_application_and_explicit_package_stop_before_compile(self):
        for code, marker, reason in [
            (48, b'IYI_DOCS_APPLICATION\n', 'application:'),
            (49, b'IYI_DOCS_KIND_UNSUPPORTED\n', 'kind package requires'),
            (50, b'IYI_DOCS_INVALID_MANIFEST\n', 'invalid kind'),
        ]:
            with self.subTest(code=code):
                out = self.root / f'out-{code}'
                with mock.patch.object(builder.docs_sandbox, 'run',
                                       return_value=(code, b'', FETCH_MARKER + marker)) as sandbox:
                    result = builder.build(IMAGE, 'github.com/o/p', 'v1.0.0', COMMIT,
                                           'p', '0.22.0', self.lines, out)
                self.assertEqual(sandbox.call_count, 1)
                self.assertEqual(result['docs']['status'], 'failed')
                self.assertEqual(result['docs']['kind'], 'rejected')
                self.assertFalse(result['docs']['retryable'])
                self.assertTrue(result['docs']['reason'].startswith(reason))
                self.assertFalse((out / 'exports.json').exists())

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
        self.assertEqual((result["docs"]["status"], result["docs"]["kind"], result["docs"]["phase"],
                          result["docs"]["reason"]), ("failed", "compile", "compile", "Error: invalid program"))
        self.assertTrue(result["docs"]["retryable"])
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

    def test_more_imports_than_the_limit_still_publish_docs(self):
        self.lines.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'imports':[{'kind':'module','module':'p','line':'import p::{T%d}' % i} for i in range(129)]}))\n")
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=self.fake_run) as sandbox:
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "many")
        self.assertEqual(result["docs"]["status"], "built")
        self.assertEqual(len(result["imports"]), 128)
        self.assertEqual([call.args[2] for call in sandbox.call_args_list].count("check"), 128)

    def test_repeated_candidates_count_once(self):
        # iyilang/db lists 70 candidates for 64 distinct imports; only the distinct ones are checked and kept.
        self.lines.write_text("#!/usr/bin/env python3\nimport json\n"
                              "print(json.dumps({'imports':[{'kind':'type','module':'p','line':'import p::{T%d}' % (i % 64)} for i in range(70)]}))\n")
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=self.fake_run) as sandbox:
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "repeats")
        self.assertEqual(result["docs"]["status"], "built")
        self.assertEqual(len(result["imports"]), 64)
        self.assertEqual([call.args[2] for call in sandbox.call_args_list].count("check"), 64)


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

    def test_unknown_resolver_failure_is_recorded_with_typed_retry(self):
        result = self.fetch_fails(45, b"Error: invalid manifest in child package\x1b[31m\n", discovered=True)
        docs = result["docs"]
        self.assertEqual((docs["status"], docs["kind"], docs["phase"], docs["retryable"]),
                         ("failed", "fetch", "fetch", True))
        self.assertNotIn("\x1b", docs["reason"])
        self.assertLessEqual(len(docs["reason"]), 1024)
        self.assertGreater(docs["retry_after"], 0)

    def test_untrusted_oom_text_is_not_a_resource_verdict(self):
        result = self.fetch_fails(45, b"malformed package\nIYI_DOCS_OOM_KILLED\n", discovered=True)
        self.assertEqual(result["docs"]["kind"], "fetch")
        self.assertTrue(result["docs"]["retryable"])

    def test_package_fetch_failures_are_recorded_regardless_of_diagnostic(self):
        for status, error in (
            (43, b"fatal: Remote branch v1.0.0 not found in upstream origin\n"),
            (45, b"Error: unexpected resolver output\n"),
            (44, b"tag changed during fetch\n"),
            (46, b"tag changed during dependency fetch\n"),
        ):
            result = self.fetch_fails(status, error, discovered=True)
            self.assertEqual((result["docs"]["kind"], result["docs"]["phase"]), ("fetch", "fetch"))
            self.assertTrue(result["docs"]["retryable"])

    def test_launcher_budget_outcome_is_per_tag(self):
        result = self.fetch_fails(124, b"launcher resource limit reached\n", discovered=True)
        self.assertEqual((result["docs"]["kind"], result["docs"]["phase"]), ("budget", "fetch"))

    def test_launcher_failures_are_fatal_even_with_start_marker(self):
        with self.assertRaisesRegex(RuntimeError, "isolation was established"):
            self.fetch_fails(125, b"docs sandbox: egress isolation failed\n")
        with mock.patch.object(builder.docs_sandbox, "run", return_value=(1, b"", b"no start marker\n")):
            with self.assertRaisesRegex(RuntimeError, "isolation was established"):
                builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", None,
                              self.root / "no-marker", discovered=True)


if __name__ == "__main__":
    unittest.main()
