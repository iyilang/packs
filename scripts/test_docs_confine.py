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
    def test_status_uses_kernel_credential_record_not_task_name(self):
        record = b'TracerPid:\t0\nUid:\t20001\t20001\t20001\t20001\nGid:\t20001\n'
        raw = b'Name:\tbad\xff\x85Uid:\t0\nState:\tS\n' + record
        self.assertEqual(docs_confine._uid_from_status(raw), (20001,) * 4)
        with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
            docs_confine._uid_from_status(raw + record)
        with self.assertRaisesRegex(RuntimeError, 'ambiguous'):
            docs_confine._uid_from_status(b'Name:\ttask\nUid:\t20001\n')

    def test_probe_source_has_pre_expansion_export_and_macro(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root)
            docs_confine.write_probe_source(target, 'doc')
            source = (target / 'probe.iyi').read_text()
            self.assertTrue(source.startswith('module probe\n'))
            self.assertIn('{{ run("./docs-builder-helper") }}', source)
            self.assertIn('pub def probe_marker : Int32\n  1\nend\n', source)
            docs_confine.write_probe_source(target, 'check')
            self.assertEqual((target / 'docs-check.iyi').read_text(),
                             '{{ run("./docs-builder-helper") }}\n')
            with self.assertRaises(ValueError):
                docs_confine.write_probe_source(target, 'fetch')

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
        with mock.patch.object(docs_confine, '_uid_processes', side_effect=[[12345], [], []]), \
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
