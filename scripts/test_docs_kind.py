import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_kind


class ManifestKindTest(unittest.TestCase):
    def test_kind_and_legacy_compiler_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'iyi.mod'
            for manifest, result, code in [
                ('module github.com/example/probe\n', ('package', False), 0),
                ('module github.com/example/probe\nkind package\n', ('package', True), 49),
                ('module github.com/example/probe\nkind application\n', ('application', True), 48),
            ]:
                with self.subTest(manifest=manifest):
                    path.write_text(manifest)
                    self.assertEqual(docs_kind.kind(path), result)
                    done = subprocess.run([sys.executable, docs_kind.__file__, str(path)], capture_output=True)
                    self.assertEqual(done.returncode, code)

    def test_refuses_duplicate_unknown_and_misplaced_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'iyi.mod'
            for manifest in ('kind application\nmodule x\n', 'module x\nkind mystery\n',
                             'module x\nkind package\nkind application\n',
                             'module x\nrequire x\nkind application\n'):
                path.write_text(manifest)
                with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                    docs_kind.kind(path)

    def test_refuses_symlink_and_oversized_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'iyi.mod'
            path.symlink_to('/dev/null')
            with self.assertRaises(OSError):
                docs_kind.kind(path)
            path.unlink()
            path.write_bytes(b'x' * (docs_kind.MAX_MANIFEST + 1))
            with self.assertRaises(ValueError):
                docs_kind.kind(path)


if __name__ == '__main__':
    unittest.main()
