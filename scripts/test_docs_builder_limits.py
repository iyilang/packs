import resource
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'spec/fixtures/docs-builder'))
import limit_checks


class LimitChecksTest(unittest.TestCase):
    def test_real_file_and_fd_limits_are_exercised(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertTrue(limit_checks.file_limit_enforced(home))
            self.assertTrue(limit_checks.fd_limit_enforced())
            self.assertEqual(list(Path(home).iterdir()), [])

    def test_missing_kernel_enforcement_cannot_pass(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.object(resource, 'setrlimit'):
            self.assertFalse(limit_checks.file_limit_enforced(home))
            self.assertFalse(limit_checks.fd_limit_enforced())


if __name__ == '__main__':
    unittest.main()
