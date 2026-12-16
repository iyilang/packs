import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_confine


class ConfinementTest(unittest.TestCase):
    def test_scratch_limits_count_entries_and_bytes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / 'one').write_bytes(b'abc')
            (path / 'two').write_bytes(b'def')
            with mock.patch.object(docs_confine, 'MAX_SCRATCH', 5):
                self.assertTrue(docs_confine._size_exceeded(path))
            with mock.patch.object(docs_confine, 'MAX_ENTRIES', 1):
                self.assertTrue(docs_confine._size_exceeded(path))
            with mock.patch.object(docs_confine, 'MAX_SCRATCH', 6), mock.patch.object(docs_confine, 'MAX_ENTRIES', 2):
                self.assertFalse(docs_confine._size_exceeded(path))

    def test_reaper_kills_then_verifies(self):
        with mock.patch.object(docs_confine, '_uid_processes', side_effect=[[12345], []]), \
             mock.patch.object(os, 'kill') as kill, mock.patch.object(os, 'waitpid', side_effect=ChildProcessError), \
             mock.patch.object(docs_confine.time, 'sleep'):
            docs_confine.reap()
        kill.assert_called_once_with(12345, signal.SIGKILL)

    def test_reaper_refuses_surviving_process(self):
        with mock.patch.object(docs_confine, '_uid_processes', return_value=[12345]), \
             mock.patch.object(os, 'kill'), mock.patch.object(os, 'waitpid', side_effect=ChildProcessError), \
             mock.patch.object(docs_confine.time, 'monotonic', side_effect=[0, 6]):
            with self.assertRaisesRegex(RuntimeError, 'survived'):
                docs_confine.reap()


if __name__ == '__main__':
    unittest.main()
