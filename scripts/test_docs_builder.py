import importlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
original_read_text = Path.read_text


def image_file(path, *args, **kwargs):
    if str(path) in ('/opt/docs/pipeline-id', '/opt/docs/compiler-sha256'):
        return 'a' * 64 + '\n'
    return original_read_text(path, *args, **kwargs)


with mock.patch.object(Path, 'read_text', image_file):
    builder = importlib.import_module('docs_builder')


class BuilderContractTest(unittest.TestCase):
    def test_rejects_bad_module_tag_and_sha_before_execution(self):
        for payload in (
            {'module': 'https://example.com/a', 'tag': 'v0.1.0', 'commit': 'a' * 40},
            {'module': 'github.com/iyilang/jwt', 'tag': 'main', 'commit': 'a' * 40},
            {'module': 'github.com/iyilang/jwt', 'tag': 'v0.1.0', 'commit': 'bad'},
            {'module': 'github.com/iyilang/jwt', 'tag': 'v2.0.0', 'commit': 'a' * 40},
            {'module': 'github.com/iyilang/jwt', 'tag': 'v0.1.0', 'commit': 'a' * 40, 'extra': 1},
        ):
            with self.subTest(payload=payload), mock.patch.object(builder.docs_catalog_build, 'alias_for') as alias:
                with self.assertRaises(ValueError):
                    builder.build(payload)
                alias.assert_not_called()

    def test_transfer_contains_only_expected_regular_files(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / 'record.json').write_text(json.dumps({'docs': {'status': 'built'}}))
            (directory / 'exports.json').write_bytes(b'{"package":"example"}')
            blob = builder._tar(directory, b'log\n')
            with tarfile.open(fileobj=io.BytesIO(blob), mode='r:gz') as archive:
                self.assertEqual(set(archive.getnames()), {'record.json', 'exports.json', 'build.log'})
                self.assertTrue(all(item.isfile() for item in archive))
                self.assertEqual(archive.extractfile('build.log').read(), b'log\n')

    def test_refuses_mismatched_or_oversized_results(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            record = directory / 'record.json'
            record.write_text(json.dumps({'docs': {'status': 'built'}}))
            with self.assertRaisesRegex(RuntimeError, 'export'):
                builder._tar(directory, b'')
            (directory / 'exports.json').write_bytes(b'x')
            record.write_text(json.dumps({'docs': {'status': 'failed'}}))
            with self.assertRaisesRegex(RuntimeError, 'export'):
                builder._tar(directory, b'')
            record.write_bytes(b'x' * (builder.LIMITS['record.json'] + 1))
            with self.assertRaisesRegex(RuntimeError, 'limit'):
                builder._tar(directory, b'')
            (directory / 'exports.json').unlink()
            record.write_text(json.dumps({'docs': {'status': 'failed'}}))
            with self.assertRaisesRegex(RuntimeError, 'limit'):
                builder._tar(directory, b'x' * (builder.LIMITS['build.log'] + 1))


if __name__ == '__main__':
    unittest.main()
