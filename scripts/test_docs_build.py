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
        self.raw = json.dumps({"package": "github.com/o/p", "compiler": "0.22.0", "modules": [{"module": "p", "api": {"types": []}}]}).encode()

    def tearDown(self):
        self.temp.cleanup()

    def fake_run(self, image, workspace, action, *args, stdout_sink=None):
        if action == "fetch":
            stdout_sink.write(fixture_archive().read())
            return 0, b"", b""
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
        self.assertEqual(json.loads((self.root / "out/record.json").read_text())["commit"], COMMIT)

    def test_unavailable_sandbox_never_becomes_compile_failure(self):
        def run(image, workspace, action, *args, stdout_sink=None):
            if action == "fetch":
                stdout_sink.write(fixture_archive().read())
                return 0, b"", b""
            return 125, b"", b"docker unavailable"
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=run):
            with self.assertRaisesRegex(RuntimeError, "sandbox failed"):
                builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "out")
        self.assertFalse((self.root / "out").exists())

    def test_compiler_failure_is_recorded(self):
        def run(image, workspace, action, *args, stdout_sink=None):
            if action == "fetch":
                stdout_sink.write(fixture_archive().read())
                return 0, b"", b""
            return 1, b"", MARKER + b"Error: invalid program\n"
        with mock.patch.object(builder.docs_sandbox, "run", side_effect=run):
            result = builder.build(IMAGE, "github.com/o/p", "v1.0.0", COMMIT, "p", "0.22.0", self.lines, self.root / "out")
        self.assertEqual(result["docs"], {"status": "failed", "kind": "compile", "reason": "Error: invalid program"})
        self.assertFalse((self.root / "out/exports.json").exists())

    def test_archive_rejects_traversal_links_and_duplicate_names(self):
        for name in ("../escape", "/absolute", "source/../../escape"):
            with self.assertRaisesRegex(ValueError, "unsafe path"):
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


if __name__ == "__main__":
    unittest.main()
