import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("docs_std", Path(__file__).with_name("docs_std.py"))
std = importlib.util.module_from_spec(spec)
spec.loader.exec_module(std)


class StdExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sources = self.root / "std"
        self.sources.mkdir()
        (self.sources / "json.iyi").write_text("# JSON values. More detail.\nmodule std/json\n")
        (self.sources / "empty.iyi").write_text("# No exports.\nmodule std/empty\n")
        (self.sources / "._json.iyi").write_text("archive metadata")
        self.compiler = self.root / "iyi"
        self.compiler.write_text("#!/usr/bin/env python3\n"
            "import json,pathlib,sys\n"
            "p=pathlib.Path(sys.argv[-1]); files=list((p/'std').glob('*.iyi'))\n"
            "if len(files)==1 and files[0].stem=='empty':\n"
            " print(f'Error: doc: {p} has no exporting modules',file=sys.stderr);sys.exit(1)\n"
            "print(json.dumps({'package':'std','compiler':'0.22.0','modules':[{'module':'std/json','api':{'types':[]}}]}))\n")
        self.compiler.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def test_raw_export_and_empty_states(self):
        output = self.root / "output"
        result = std.generate(self.compiler, self.sources, "0.22.0", output)
        raw = (output / "exports.json").read_bytes()
        self.assertEqual(result["export"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["export"]["bytes"], len(raw))
        self.assertEqual([(m["module"], m["status"]) for m in result["modules"]],
                         [("std/empty", "empty"), ("std/json", "built")])
        self.assertEqual(result["modules"][1]["summary"], "JSON values.")
        self.assertEqual(result["modules"][0]["reason"], "Error: doc: <build>/single has no exporting modules")
        self.assertEqual(json.loads(raw)["package"], "std")
        with self.assertRaisesRegex(ValueError, "already exists"):
            std.generate(self.compiler, self.sources, "0.22.0", output)

    def test_version_mismatch_leaves_no_output(self):
        output = self.root / "output"
        with self.assertRaisesRegex(ValueError, "version mismatch"):
            std.generate(self.compiler, self.sources, "0.21.0", output)
        self.assertFalse(output.exists())

    def test_symlinked_source_is_refused(self):
        (self.sources / "bad.iyi").symlink_to(self.sources / "json.iyi")
        with self.assertRaisesRegex(ValueError, "invalid std source"):
            std.generate(self.compiler, self.sources, "0.22.0", self.root / "output")


if __name__ == "__main__":
    unittest.main()
