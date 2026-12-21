import ast
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_confine


class ConfinementTest(unittest.TestCase):
    def test_child_disappearance_logging_does_not_claim_exit_status(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            docs_confine.log_phase_disappearances('inspect', 'check', 5.2, set(range(40)))
        event = json.loads(output.getvalue().split('docs-builder-phase-child: ', 1)[1])
        self.assertEqual(len(event['pids']), 32)
        self.assertEqual(event['omitted'], 8)
        self.assertIn('exit status unavailable', event['state'])
        self.assertEqual((event['case'], event['action']), ('inspect', 'check'))

    def test_phase_snapshots_are_due_once_at_each_offset(self):
        pending = [5, 20]
        self.assertEqual(docs_confine._due_snapshots(pending, 4.99), [])
        self.assertEqual(docs_confine._due_snapshots(pending, 5), [5])
        self.assertEqual(docs_confine._due_snapshots(pending, 25), [20])
        self.assertEqual(docs_confine._due_snapshots(pending, 99), [])

    def test_process_and_cache_snapshots_are_bounded(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as proc_root:
            proc = Path(proc_root)
            process = proc / '123'
            (process / 'fd').mkdir(parents=True)
            for index in range(70):
                (process / 'fd' / str(index)).symlink_to(f'pipe:[{index}]')
            (process / 'cwd').symlink_to('/work/source')
            (process / 'cmdline').write_bytes(b'iyi\0check\0docs-check.iyi\0')
            thread = process / 'task' / '124'
            thread.mkdir(parents=True)
            for name, text in [('status', 'State:\tS (sleeping)\n'), ('wchan', 'futex_wait\n'),
                               ('syscall', '202 0x1\n'), ('stat', '124 (iyi) S 1\n')]:
                (thread / name).write_text(text)
            with mock.patch.object(docs_confine, 'PROC', proc):
                detail = docs_confine._process_diagnostics(123, 128)
            self.assertEqual(len(detail['fds']), 64)
            self.assertEqual(detail['fds_omitted'], 6)
            self.assertEqual(detail['cwd'], '/work/source')
            self.assertIn('futex_wait', detail['threads'][0]['wchan'])
            self.assertIn('202 0x1', detail['threads'][0]['syscall'])
            self.assertIn('iyi check docs-check.iyi', detail['cmdline'])
            cache = Path(root) / 'work/cache'
            cache.mkdir(parents=True)
            for index in range(130):
                (cache / f'{index:03}').write_bytes(b'x')
            data = docs_confine._cache_diagnostics(Path(root))
            self.assertEqual(len(data['entries']), 128)
            self.assertTrue(data['truncated'])
            self.assertEqual(data['entries'][0]['bytes'], 1)
            self.assertIn('mtime_ns', data['entries'][0])

    def test_phase_snapshot_splits_thread_logs_into_bounded_lines(self):
        details = {'pid': 123, 'fds': [], 'threads': [
            {'tid': 124, 'wchan': 'futex', 'status': 'x' * 2048, 'stat': '', 'syscall': ''},
            {'tid': 125, 'wchan': 'wait', 'status': 'x' * 2048, 'stat': '', 'syscall': ''},
        ]}
        with tempfile.TemporaryDirectory() as root, \
             mock.patch.object(docs_confine, 'watcher_snapshot', return_value={}), \
             mock.patch.object(docs_confine, '_process_diagnostics', return_value=details), \
             mock.patch.object(docs_confine, '_cache_diagnostics', return_value={'entries': []}):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                docs_confine.log_phase_diagnostics('check', 'check', '20s', 20, [123],
                                                  Path(root), b'', None)
        lines = output.getvalue().splitlines()
        self.assertEqual(sum(line.startswith('docs-builder-phase-process: ') for line in lines), 1)
        self.assertEqual(sum(line.startswith('docs-builder-phase-thread: ') for line in lines), 2)
        self.assertTrue(all(len(line.encode()) < 256 * 1024 for line in lines))

    def test_phase_snapshot_explains_captured_stderr_scope(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(docs_confine, 'watcher_snapshot', return_value={}), \
             mock.patch.object(docs_confine, '_cache_diagnostics', return_value={'entries': []}):
            output = io.StringIO()
            with contextlib.redirect_stderr(output):
                docs_confine.log_phase_diagnostics('scratch', 'doc', '5s', 5.1, [], Path(root),
                                                  b'compiler starting\n', None)
            lines = output.getvalue().splitlines()
            event = json.loads(lines[0].split('docs-builder-phase-snapshot: ', 1)[1])
            self.assertEqual(event['stage'], '5s')
            self.assertIn('compiler starting', event['stderr_tail'])
            self.assertIn('child stderr unavailable', event['stderr_scope'])
            self.assertTrue(lines[1].startswith('docs-builder-phase-cache: '))

    def test_snapshot_contains_bounded_process_and_filesystem_measurements(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as proc_root:
            proc = Path(proc_root)
            (proc / '123').mkdir()
            (proc / '123/status').write_bytes(
                b'Name:\tcompiler\xff\nState:\tS (sleeping)\nThreads:\t3\n'
                b'VmRSS:\t245000 kB\nVmSize:\t800000 kB\nRssAnon:\t1000 kB\n')
            (proc / '123/statm').write_text('200000 61250 1000 0 0 0 0\n')
            with mock.patch.object(docs_confine, 'PROC', proc):
                data = docs_confine.watcher_snapshot([123], Path(root))
                self.assertEqual(data['pid_count'], 1)
                self.assertEqual(data['tasks'][0]['Name'], 'compiler?')
                self.assertEqual(data['tasks'][0]['Threads'], '3')
                self.assertEqual(data['tasks'][0]['VmRSS'], '245000 kB')
                self.assertTrue(data['tasks'][0]['statm'].startswith('200000 61250'))
                self.assertIn('block_size', data['scratch_statvfs'])
                output = io.StringIO()
                with contextlib.redirect_stderr(output):
                    docs_confine.log_watcher_snapshot('inspect', 'rss', 1234, 1000, .25, [123], Path(root))
                line = output.getvalue().strip()
                self.assertTrue(line.startswith('docs-builder-boot-failure: watcher-snapshot '))
                event = json.loads(line.split('watcher-snapshot ', 1)[1])
                self.assertEqual((event['watcher'], event['measured'], event['limit']), ('rss', 1234, 1000))
                self.assertEqual(event['case'], 'inspect')
                self.assertLess(len(line.encode()), 256 * 1024)

    def test_snapshot_failure_does_not_hide_budget_verdict(self):
        output = io.StringIO()
        with mock.patch.object(docs_confine, 'watcher_snapshot', side_effect=RuntimeError('cannot inspect')), \
             contextlib.redirect_stderr(output):
            docs_confine.log_watcher_snapshot('inspect', 'cpu', 301, 300, 1.0, [1], Path('/scratch'))
        event = json.loads(output.getvalue().split('watcher-snapshot ', 1)[1])
        self.assertEqual(event['snapshot_error'], 'RuntimeError')
        self.assertEqual((event['watcher'], event['measured'], event['limit']), ('cpu', 301, 300))

    def test_runtime_diagnostics_exclude_unrelated_environment(self):
        with mock.patch.dict(os.environ, {'K_SERVICE': 'builder-c', 'K_REVISION': 'rev-1',
                                          'SECRET_TOKEN': 'do-not-log'}, clear=True):
            data = docs_confine.runtime_diagnostics()
        self.assertEqual((data['K_SERVICE'], data['K_REVISION']), ('builder-c', 'rev-1'))
        self.assertNotIn('do-not-log', json.dumps(data))
        self.assertGreater(data['clock_ticks_per_second'], 0)
        self.assertGreater(data['page_bytes'], 0)

    def test_scratch_usage_reports_measured_bytes_and_entries(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / 'a').write_bytes(b'x' * 10)
            (path / 'b').write_bytes(b'x' * 20)
            self.assertEqual(docs_confine._scratch_usage(path), (30, 2))

    def test_task_budget_counts_threads_and_refuses_bad_status(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            for pid, threads in ((10, 4), (11, 61)):
                (proc / str(pid)).mkdir()
                (proc / str(pid) / 'status').write_bytes(f'Threads:\t{threads}\n'.encode())
            with mock.patch.object(docs_confine, 'PROC', proc):
                self.assertEqual(docs_confine._phase_tasks([10, 11]), 65)
                self.assertGreater(docs_confine._phase_tasks([10, 11]), docs_confine.MAX_PHASE_TASKS)
                (proc / '11/status').write_bytes(b'Threads:\t0\n')
                with self.assertRaisesRegex(RuntimeError, 'ambiguous process thread count'):
                    docs_confine._phase_tasks([10, 11])

    @staticmethod
    def _write_task(proc, pid, state=b'S', threads=1):
        entry = proc / str(pid)
        entry.mkdir()
        (entry / 'status').write_bytes(
            b'Name:\ttask\nState:\t' + state + b' (state)\nTgid:\t' + str(pid).encode() +
            b'\nTracerPid:\t0\nUid:\t20001\t20001\t20001\t20001\nGid:\t0\nThreads:\t' +
            str(threads).encode() + b'\n')
        fields = [b'0'] * 20
        fields[0], fields[11], fields[12], fields[19] = b'S', b'7', b'3', b'50'
        (entry / 'stat').write_bytes(b'%d (task) ' % pid + b' '.join(fields))
        (entry / 'statm').write_bytes(b'10 5 0 0 0 0 0\n')

    def test_scans_skip_processes_that_exit_mid_scan(self):
        # Linux reports a task that exited after readdir as ENOENT; reads of
        # its status, stat and statm can instead fail with ESRCH, and gVisor
        # also does so from open(). Neither may fail a build or probe phase.
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            self._write_task(proc, 101)
            self._write_task(proc, 102)
            real = Path.read_bytes
            def read_bytes(path):
                if path.parent.name == '102':
                    raise ProcessLookupError(3, 'No such process')
                return real(path)
            with mock.patch.object(docs_confine, 'PROC', proc), mock.patch.object(Path, 'read_bytes', read_bytes):
                self.assertEqual(docs_confine._uid_processes(), [101])
                self.assertEqual(docs_confine._phase_tasks([101, 102]), 1)
                self.assertEqual(docs_confine._phase_cpu([101, 102], {}, 0), 10)
                self.assertEqual(docs_confine._phase_rss([101, 102]), 5 * os.sysconf('SC_PAGE_SIZE'))
                self.assertEqual(docs_confine._survivor_details([102]), '102:vanished')

    def test_exited_thread_group_is_not_an_ambiguous_thread_count(self):
        # gVisor reports `Threads: 0` for a task that exited after the census.
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            self._write_task(proc, 10, threads=4)
            self._write_task(proc, 11, state=b'Z', threads=0)
            with mock.patch.object(docs_confine, 'PROC', proc), mock.patch.object(docs_confine.time, 'sleep'):
                self.assertEqual(docs_confine._phase_tasks([10, 11]), 4)
                # A process that is still live with no thread count is not an exit.
                (proc / '11/status').write_bytes((proc / '11/status').read_bytes().replace(b'Z (state)', b'S (state)'))
                with self.assertRaisesRegex(RuntimeError, 'ambiguous process thread count'):
                    docs_confine._phase_tasks([10, 11])
                # Mid-exit: still running with no threads, gone on the fresh read.
                (proc / '11/status').write_bytes((proc / '11/status').read_bytes().replace(b'S (state)', b'R (state)'))
                with mock.patch.object(docs_confine.time, 'sleep', side_effect=lambda _: (proc / '11/status').unlink()):
                    self.assertEqual(docs_confine._phase_tasks([10, 11]), 4)

    def test_cpu_samples_charge_deltas_and_distinguish_reused_pids(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            (proc / '10').mkdir()
            status = proc / '10/stat'
            def sample(user, system, start):
                fields = [b'0'] * 20
                fields[0] = b'S'
                fields[11] = str(user).encode()
                fields[12] = str(system).encode()
                fields[19] = str(start).encode()
                status.write_bytes(b'10 (name with ) parentheses) ' + b' '.join(fields))
            with mock.patch.object(docs_confine, 'PROC', proc):
                previous = {}
                sample(10, 3, 50)
                total = docs_confine._phase_cpu([10], previous, 0)
                self.assertEqual(total, 13)
                sample(15, 5, 50)
                total = docs_confine._phase_cpu([10], previous, total)
                self.assertEqual(total, 20)
                sample(2, 1, 60)
                self.assertEqual(docs_confine._phase_cpu([10], previous, total), 23)
                status.write_bytes(b'corrupt')
                with self.assertRaisesRegex(RuntimeError, 'ambiguous process CPU'):
                    docs_confine._phase_cpu([10], previous, 0)

    def test_subreaper_setup_fails_closed(self):
        libc = mock.Mock()
        libc.prctl.return_value = 0
        with mock.patch.object(docs_confine.ctypes, 'CDLL', return_value=libc):
            docs_confine.set_subreaper()
            libc.prctl.assert_called_once_with(36, 1, 0, 0, 0)
            libc.prctl.return_value = -1
            with self.assertRaisesRegex(OSError, 'cannot enable child subreaper'):
                docs_confine.set_subreaper()

    def test_reaper_scan_ignores_only_zombies_and_reports_survivors(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            def status(pid, state, name, uid=20001):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / 'status').write_bytes(
                    b'Name:\t' + name + b'\nState:\t' + state + b' (state)\nTgid:\t' +
                    str(pid).encode() + b'\nTracerPid:\t0\nUid:\t' +
                    f'{uid}\t{uid}\t{uid}\t{uid}'.encode() + b'\nGid:\t0\n')
            status(101, b'Z', b'finished')
            status(102, b'D', b'busy\xff')
            status(103, b'S', b'other', uid=0)
            with mock.patch.object(docs_confine, 'PROC', proc):
                self.assertEqual(docs_confine._uid_processes(), [102])
                self.assertEqual(docs_confine._survivor_details([102]), '102:D:busy?')
                (proc / '102/status').write_bytes(b'Name:\tbroken\nTracerPid:\t0\n'
                                                   b'Uid:\t20001\t20001\t20001\t20001\nGid:\t0\n')
                with self.assertRaisesRegex(RuntimeError, 'ambiguous process state'):
                    docs_confine._uid_processes()

    def test_ci_scratch_mount_exec_with_safety_flags(self):
        path = Path(__file__).with_name('proof_docs_builder.py')
        tree = ast.parse(path.read_text())
        mounts = [node.value for node in ast.walk(tree)
                  if isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and node.value.startswith('/scratch:')]
        self.assertEqual(len(mounts), 1)
        self.assertTrue({'rw', 'exec', 'nosuid', 'nodev', 'size=1536m', 'mode=0711'}
                        <= set(mounts[0].split(':', 1)[1].split(',')))
        self.assertNotIn('noexec', mounts[0].split(':', 1)[1].split(','))

    def test_cache_exec_probe_runs_a_file_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as root:
            env = {'PATH': '/bin:/usr/bin', 'IYI_CACHE_DIR': root}
            done = subprocess.run(['/bin/sh', '-c', docs_confine.cache_exec_command()],
                                  env=env, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout, 'PROBE cache-exec: OPEN\n')
            self.assertTrue((Path(root) / '.docs-exec-test').is_file())
            env['IYI_CACHE_DIR'] = '/dev/null'
            done = subprocess.run(['/bin/sh', '-c', docs_confine.cache_exec_command()],
                                  env=env, capture_output=True, text=True)
            self.assertNotEqual(done.returncode, 0)
            self.assertIn('scratch cache is not executable', done.stderr)

    def test_failed_doc_probe_rechecks_compiler_and_preserves_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'probe-output').write_text('verdict\n')
            compiler = root / 'iyi'
            compiler.write_text('#!/bin/sh\nprintf "nested compiler diagnostic\\n" >&2\nexit 1\n')
            compiler.chmod(0o755)
            script = docs_confine.probe_finish_script('doc', 'inspect')
            env = {'HOME': str(root), 'PATH': str(root) + ':/bin:/usr/bin'}
            failed = subprocess.run(['/bin/sh', '-c', 'status=7; ' + script],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(failed.returncode, 7)
            self.assertIn('IYI_DOCS_PROBE_CHECK_DIAGNOSTIC', failed.stderr)
            self.assertIn('nested compiler diagnostic', failed.stderr)
            passed = subprocess.run(['/bin/sh', '-c', 'status=0; ' + script],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(passed.returncode, 0)
            self.assertEqual(passed.stdout, 'verdict\n')
            self.assertEqual(passed.stderr, '')

    def test_inaccessible_descriptors_still_use_allocated_tmpfs_bytes(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as proc_root:
            scratch = Path(root)
            fd_dir = Path(proc_root) / '123/fd'
            fd_dir.mkdir(parents=True)
            descriptor = fd_dir / '3'
            descriptor.touch()
            real_iterdir = Path.iterdir
            real_stat = Path.stat

            for denied in ('directory', 'descriptor'):
                def iterdir(path):
                    if path == fd_dir and denied == 'directory':
                        raise PermissionError('ptrace denied')
                    return real_iterdir(path)

                def stat(path, *args, **kwargs):
                    if path == descriptor and denied == 'descriptor':
                        raise PermissionError('ptrace denied')
                    return real_stat(path, *args, **kwargs)

                with self.subTest(denied=denied), \
                     mock.patch.object(docs_confine, 'PROC', Path(proc_root)), \
                     mock.patch.object(Path, 'iterdir', iterdir), \
                     mock.patch.object(Path, 'stat', stat):
                    self.assertFalse(docs_confine._size_exceeded(scratch, [123]))
                    with mock.patch.object(os, 'statvfs', return_value=types.SimpleNamespace(
                            f_blocks=100 + docs_confine.MAX_SCRATCH + 1, f_bfree=0, f_frsize=1)):
                        self.assertTrue(docs_confine._scratch_exceeded(scratch, [123], 100))
                    with mock.patch.object(os, 'statvfs', return_value=types.SimpleNamespace(
                            f_blocks=100 + docs_confine.MAX_SCRATCH, f_bfree=0, f_frsize=1)):
                        self.assertFalse(docs_confine._scratch_exceeded(scratch, [123], 100))

    def test_aggregate_rss_counts_all_processes(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root)
            for pid, pages in [(10, 100), (11, 200)]:
                (proc / str(pid)).mkdir()
                (proc / str(pid) / 'statm').write_bytes(f'500 {pages} 0\n'.encode())
            with mock.patch.object(docs_confine, 'PROC', proc), mock.patch.object(os, 'sysconf', return_value=4096):
                self.assertEqual(docs_confine._phase_rss([10, 11]), 300 * 4096)
                (proc / '11/statm').write_bytes(b'invalid\n')
                with self.assertRaisesRegex(RuntimeError, 'memory record'):
                    docs_confine._phase_rss([10, 11])
                (proc / '11/statm').write_bytes(b'500 -1 0\n')
                with self.assertRaisesRegex(RuntimeError, 'memory record'):
                    docs_confine._phase_rss([10, 11])

    def test_open_unlinked_scratch_file_is_counted_once(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as proc_root:
            scratch = Path(root)
            fd_dir = Path(proc_root) / '123/fd'
            fd_dir.mkdir(parents=True)
            file = scratch / 'held'
            with file.open('wb') as held:
                held.write(b'x' * 20)
                held.flush()
                file.unlink()
                (fd_dir / '3').touch()
                (fd_dir / '4').touch()
                actual_stat = Path.stat
                def fd_stat(path, *args, **kwargs):
                    if path.parent == fd_dir:
                        return os.fstat(held.fileno())
                    return actual_stat(path, *args, **kwargs)
                with mock.patch.object(docs_confine, 'PROC', Path(proc_root)), \
                     mock.patch.object(Path, 'stat', fd_stat):
                    with mock.patch.object(docs_confine, 'MAX_SCRATCH', 19):
                        self.assertTrue(docs_confine._size_exceeded(scratch, [123]))
                    with mock.patch.object(docs_confine, 'MAX_SCRATCH', 20):
                        self.assertFalse(docs_confine._size_exceeded(scratch, [123]))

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
             mock.patch.object(docs_confine, '_survivor_details', return_value='12345:D:blocked'), \
             mock.patch.object(os, 'kill'), mock.patch.object(os, 'waitpid', side_effect=ChildProcessError), \
             mock.patch.object(docs_confine.time, 'monotonic', side_effect=[0, 6]):
            with self.assertRaisesRegex(RuntimeError, 'survived cleanup: 12345:D:blocked'):
                docs_confine.reap()

    def test_import_helper_gets_enough_address_space_for_the_iyi_runtime(self):
        # The iyi runtime reserves address space up front: compiler 0.22.0 aborts
        # with "iyi: out of memory" under 768 MiB and runs under 1 GiB, whatever
        # the export size. A 512 MiB cap failed every package with exports.
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as source:
            export = Path(source) / 'export.json'
            export.write_text('{}')
            env = {'DOCS_EXPORT': str(export), 'DOCS_PACKAGE': 'github.com/iyilang/db',
                   'DOCS_VERSION': 'v0.6.0', 'DOCS_ALIAS': 'db'}
            process = mock.Mock()
            process.wait.return_value = 0
            process.poll.return_value = 0
            with mock.patch.object(docs_confine, 'SCRATCH', Path(scratch)), \
                 mock.patch.object(docs_confine, 'set_subreaper'), \
                 mock.patch.object(docs_confine, '_own_tree'), \
                 mock.patch.object(docs_confine, 'reap'), \
                 mock.patch.object(docs_confine.subprocess, 'Popen', return_value=process) as popen:
                docs_confine.run_helper('/opt/docs/bin/docs_lines', env, 1024 * 1024)
        limit = next(arg for arg in popen.call_args.args[0] if arg.startswith('--as='))
        self.assertGreaterEqual(int(limit.removeprefix('--as=')), 1024 * 1024 * 1024)


if __name__ == '__main__':
    unittest.main()
