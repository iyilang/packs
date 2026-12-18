import contextlib
import http.client
import importlib
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
original_read_text = Path.read_text


def image_file(path, *args, **kwargs):
    if str(path) in ('/opt/docs/pipeline-id', '/opt/docs/compiler-sha256'):
        return 'a' * 64 + '\n'
    return original_read_text(path, *args, **kwargs)


with mock.patch.dict(os.environ), mock.patch.object(Path, 'read_text', image_file):
    builder = importlib.import_module('docs_builder')
integration = importlib.import_module('proof_docs_builder')


class BuilderContractTest(unittest.TestCase):
    def setUp(self):
        for name, value in (('BOOT_LOG_ERROR', None), ('BOOTING', False)):
            patcher = mock.patch.object(builder, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_liveness_is_available_while_selftest_is_running(self):
        ready = threading.Event()
        release = threading.Event()
        created = []
        real_server = builder.HTTPServer

        def factory(_address, handler):
            server = real_server(('127.0.0.1', 0), handler)
            created.append(server)
            ready.set()
            return server

        def blocked_startup():
            if not release.wait(5):
                raise RuntimeError('test selftest timed out')
            raise RuntimeError('sandbox mismatch')

        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap') as reap, \
             mock.patch.object(builder, 'HTTPServer', side_effect=factory), \
             mock.patch.object(builder, 'startup', side_effect=blocked_startup), \
             contextlib.redirect_stderr(output):
            thread = threading.Thread(target=builder.main, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(5))
            server = created[0]

            def request(method, path):
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request(method, path, body=b'' if method == 'POST' else None)
                response = client.getresponse()
                status = response.status
                body = json.loads(response.read())
                client.close()
                return status, body

            try:
                self.assertEqual(request('GET', '/live'), (200, {'ok': True}))
                self.assertEqual(request('GET', '/health'), (503, {'ok': False, 'reason': 'startup in progress'}))
                self.assertEqual(request('POST', '/probe'), (503, {'ok': False, 'reason': 'startup in progress'}))
                reap.assert_not_called()
                release.set()
                server.boot_thread.join(timeout=5)
                self.assertFalse(server.boot_thread.is_alive())
                self.assertEqual(request('GET', '/health'), (503, {'ok': False, 'reason': 'sandbox mismatch'}))
                self.assertEqual(request('GET', '/live'), (200, {'ok': True}))
                self.assertFalse(server.exit_after_response)
            finally:
                release.set()
                server.exit_after_response = True
                try:
                    request('GET', '/live')
                except (OSError, http.client.HTTPException):
                    pass
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())

    def test_boot_failure_log_retains_all_bounded_mismatches(self):
        class FakeServer:
            exit_after_response = False
            def __init__(self, *args):
                pass
            def handle_request(self):
                self.boot_thread.join(timeout=5)
                self.exit_after_response = True
            def server_close(self):
                pass
        message = '; '.join(f'probe{i} expected=REFUSED actual=LEAK' for i in range(60))
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder, 'HTTPServer', FakeServer), \
             mock.patch.object(builder, 'startup', side_effect=RuntimeError(message)), \
             contextlib.redirect_stderr(output):
            builder.main()
            self.assertLessEqual(len(builder.BOOT_ERROR), builder.MAX_REASON)
            self.assertIn('probe59 expected=REFUSED actual=LEAK', builder.BOOT_LOG_ERROR)
        lines = [line for line in output.getvalue().splitlines() if line.startswith('docs-builder-boot-failure: ')]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all('probe59 expected=REFUSED actual=LEAK' in line for line in lines))
        self.assertTrue(all(len(line) <= len('docs-builder-boot-failure: ') + builder.MAX_BOOT_LOG for line in lines))

    def test_boot_failure_serves_liveness_without_exiting(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', 'boot probe mismatch'), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             contextlib.redirect_stderr(output):
            thread.start()
            try:
                for method, path, expected in [('GET', '/live', 200), ('GET', '/health', 503),
                                                ('POST', '/probe', 503), ('GET', '/live', 200)]:
                    client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                    client.request(method, path, body=b'' if method == 'POST' else None)
                    response = client.getresponse()
                    self.assertEqual(response.status, expected)
                    body = json.loads(response.read())
                    self.assertEqual(body['ok'], expected == 200)
                    self.assertFalse(server.exit_after_response)
                    client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
        self.assertEqual(output.getvalue().count('docs-builder-boot-failure:'), 2)

    def test_boot_logs_sanitized_failure_at_startup_and_exit(self):
        class FakeServer:
            exit_after_response = False
            def __init__(self, *args):
                pass
            def handle_request(self):
                self.boot_thread.join(timeout=5)
                self.exit_after_response = True
            def server_close(self):
                pass
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder, 'HTTPServer', FakeServer), \
             mock.patch.object(builder, 'startup', side_effect=RuntimeError('token=secret\nfailure')), \
             contextlib.redirect_stderr(output):
            self.assertEqual(builder.main(), 1)
        log = output.getvalue()
        self.assertEqual(log.count('docs-builder-boot-failure:'), 2)
        self.assertNotIn('token=secret', log)
        self.assertIn('token=[redacted] failure', log)

    def test_optional_missing_dev_shm_and_required_paths(self):
        expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes()
        with tempfile.TemporaryDirectory() as root, \
             mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), \
             mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.os, 'geteuid', return_value=0), \
             mock.patch.object(builder.docs_confine, 'set_subreaper'), \
             mock.patch.object(builder.docs_confine, 'reap'), \
             mock.patch.object(builder, 'probe', return_value=expected):
            def chmod(path, mode):
                if path == '/dev/shm':
                    raise FileNotFoundError(path)
            with mock.patch.object(builder.os, 'chmod', side_effect=chmod):
                builder.startup()
            with mock.patch.object(builder.os, 'chmod', side_effect=PermissionError('denied')):
                with self.assertRaises(PermissionError):
                    builder.startup()
            with mock.patch.object(builder.os, 'chmod', side_effect=FileNotFoundError('/tmp')):
                with self.assertRaises(FileNotFoundError):
                    builder.startup()

    def test_each_failed_health_logs_bounded_sanitized_reason(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        output = io.StringIO()
        reason = builder.safe_reason('password=secret\n' + 'x' * 2000)
        with mock.patch.object(builder, 'BOOT_ERROR', reason), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             contextlib.redirect_stderr(output):
            thread.start()
            try:
                for _ in range(2):
                    client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                    client.request('GET', '/health')
                    response = client.getresponse()
                    self.assertEqual(response.status, 503)
                    self.assertEqual(json.loads(response.read())['reason'], reason)
                    client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertTrue(line.startswith('docs-builder-boot-failure: '))
            self.assertIn('password=[redacted]', line)
            self.assertNotIn('password=secret', line)
            self.assertLessEqual(len(line), len('docs-builder-boot-failure: ') + builder.MAX_REASON)

    def test_cleanup_failure_after_post_is_logged_and_stops_server(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap', side_effect=RuntimeError('uid survivor')), \
             mock.patch.object(builder, 'probe', return_value=b'DOCS_PROBE_OK\n'), \
             contextlib.redirect_stderr(output):
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('POST', '/probe', body=b'')
                response = client.getresponse()
                self.assertEqual(response.status, 503)
                self.assertIn('uid survivor', json.loads(response.read())['reason'])
                self.assertTrue(server.exit_after_response)
                client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
        self.assertIn('docs-builder-boot-failure: cleanup failed: uid survivor', output.getvalue())

    def test_cleanup_failure_logs_original_reason_and_returns_503(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap', side_effect=RuntimeError('pid=102 state=D')), \
             contextlib.redirect_stderr(output):
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('GET', '/health')
                response = client.getresponse()
                self.assertEqual(response.status, 503)
                self.assertIn('pid=102 state=D', json.loads(response.read())['reason'])
                client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
        self.assertGreaterEqual(output.getvalue().count('docs-builder-boot-failure:'), 2)

    def test_boot_logs_success_revision_pipeline_and_time(self):
        class FakeServer:
            exit_after_response = False
            def __init__(self, *args):
                pass
            def handle_request(self):
                self.boot_thread.join(timeout=5)
                self.exit_after_response = True
            def server_close(self):
                pass
        output = io.StringIO()
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder, 'CLEANUP_ERROR', None), \
             mock.patch.object(builder, 'HTTPServer', FakeServer), \
             mock.patch.object(builder, 'startup'), \
             contextlib.redirect_stderr(output):
            self.assertEqual(builder.main(), 1)
        self.assertIn(f'docs-builder-boot-ok revision={builder.REVISION} pipeline={builder.PIPELINE} seconds=', output.getvalue())

    def test_startup_probes_log_only_verified_cases_and_name_mismatch(self):
        expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes().splitlines(keepends=True)
        normal = [
            (0, b''.join(expected[:1]), b''),
            (124, b'', b'IYI_DOCS_BUDGET_PROBE_STARTED\nsandbox process budget exceeded\n'),
            (0, b''.join(expected[1:30]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[30:59]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[59:60]), b''),
            (0, b''.join(expected[60:61]), b''),
            (1, b'', b'IYI_DOCS_COMPILER_STARTED\nIYI_DOCS_CPU_LIMIT_KILLED\n'),
            (124, b'', b'sandbox scratch exceeded its limit'),
        ]
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=normal), contextlib.redirect_stderr(output):
            self.assertEqual(builder.probe(log_timings=True), b''.join(expected))
        for case in ('doc/cache-exec', 'doc/process-pressure', 'doc/inspect', 'check/inspect', 'doc/plant', 'check/check', 'doc/spin', 'doc/scratch'):
            self.assertIn(f'boot-probe {case} ok lines=', output.getvalue())
        wrong = list(normal)
        wrong[2] = (0, normal[2][1].replace(b'PROBE inet: REFUSED', b'PROBE inet: LEAK').replace(
            b'PROBE dns: REFUSED', b'PROBE dns: LEAK'), b'')
        wrong[3] = (0, normal[3][1].replace(b'PROBE ptrace: REFUSED', b'PROBE ptrace: LEAK'), b'')
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=wrong), contextlib.redirect_stderr(output):
            with self.assertRaisesRegex(RuntimeError, 'mismatches=3') as error:
                builder.probe(log_timings=True)
        self.assertIn('expected=PROBE inet: REFUSED actual=PROBE inet: LEAK', str(error.exception))
        self.assertIn('expected=PROBE dns: REFUSED actual=PROBE dns: LEAK', str(error.exception))
        self.assertIn('expected=PROBE ptrace: REFUSED actual=PROBE ptrace: LEAK', str(error.exception))
        self.assertNotIn('boot-probe doc/inspect ok', output.getvalue())
        self.assertIn('boot-probe doc/scratch ok lines=1', output.getvalue())

    def test_unproven_process_watcher_never_reports_refusal(self):
        expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes().splitlines(keepends=True)
        stages = [
            (0, b''.join(expected[:1]), b''),
            (0, b'', b'no process budget event'),
            (0, b''.join(expected[1:30]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[30:59]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[59:60]), b''), (0, b''.join(expected[60:61]), b''),
            (1, b'', b'IYI_DOCS_COMPILER_STARTED\nIYI_DOCS_CPU_LIMIT_KILLED\n'),
            (124, b'', b'sandbox scratch exceeded its limit'),
        ]
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=stages) as run, \
             contextlib.redirect_stderr(output):
            with self.assertRaisesRegex(RuntimeError, 'mismatches=3') as error:
                builder.probe(log_timings=True)
        self.assertEqual(run.call_count, 8)
        self.assertIn('parent process budget refusal', str(error.exception))
        self.assertEqual(output.getvalue().count('actual=PROBE process-enforcement: LEAK'), 2)
        self.assertIn('boot-probe doc/scratch ok lines=1', output.getvalue())

    def test_failed_case_reports_one_summary_and_continues(self):
        expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes().splitlines(keepends=True)
        stages = [
            (0, b''.join(expected[:1]), b''),
            (124, b'', b'IYI_DOCS_BUDGET_PROBE_STARTED\nsandbox process budget exceeded\n'),
            (1, b'', b'probe helper failed'),
            (0, b''.join(expected[30:59]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[59:60]), b''), (0, b''.join(expected[60:61]), b''),
            (1, b'', b'IYI_DOCS_COMPILER_STARTED\nIYI_DOCS_CPU_LIMIT_KILLED\n'),
            (124, b'', b'sandbox scratch exceeded its limit'),
        ]
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=stages) as run, \
             contextlib.redirect_stderr(output):
            with self.assertRaisesRegex(RuntimeError, 'mismatches=1'):
                builder.probe(log_timings=True)
        self.assertEqual(run.call_count, 8)
        self.assertIn('29 verdicts unavailable', output.getvalue())
        self.assertEqual(output.getvalue().count('docs-builder-boot-failure: probe-mismatch'), 1)
        self.assertIn('boot-probe doc/scratch ok lines=1', output.getvalue())

    def test_cpu_watcher_is_accepted_only_with_start_and_limit_evidence(self):
        expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes().splitlines(keepends=True)
        stages = [
            (0, b''.join(expected[:1]), b''),
            (124, b'', b'IYI_DOCS_BUDGET_PROBE_STARTED\nsandbox process budget exceeded\n'),
            (0, b''.join(expected[1:30]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[30:59]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
            (0, b''.join(expected[59:60]), b''), (0, b''.join(expected[60:61]), b''),
            (124, b'', b'IYI_DOCS_COMPILER_STARTED\nIYI_DOCS_CPU_TEST_STARTED\nsandbox CPU budget exceeded\n'),
            (124, b'', b'sandbox scratch exceeded its limit'),
        ]
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=stages):
            self.assertEqual(builder.probe(), b''.join(expected))
        stages[-2] = (124, b'', b'IYI_DOCS_COMPILER_STARTED\nsandbox CPU budget exceeded\n')
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'run', side_effect=stages):
            with self.assertRaisesRegex(RuntimeError, 'doc/spin expected=successful probe'):
                builder.probe()

    def test_integration_accepts_real_built_archive_shape(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            record = {'docs': {'status': 'built'}, 'build': {'image': 'a' * 64}}
            export = {'package': integration.MODULE, 'compiler': '0.22.0',
                      'modules': [{'module': 'iyi_docs_probe',
                                   'api': {'types': [{'name': 'DocsProbe'}]}}]}
            (directory / 'record.json').write_text(json.dumps(record))
            (directory / 'exports.json').write_text(json.dumps(export))
            result = integration.read_built_archive(builder._tar(directory, b'phase doc\n'),
                                                     expected_module=integration.MODULE,
                                                     expected_pipeline='a' * 64)
            self.assertEqual(result, (record, export, 'phase doc\n'))

    def test_integration_reports_actual_failed_build_record(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / 'record.json').write_text(json.dumps({
                'docs': {'status': 'failed', 'kind': 'fetch', 'reason': 'git failed'},
                'install': {'get': {'ok': False}},
            }))
            blob = builder._tar(directory, b'build log')
            with self.assertRaisesRegex(RuntimeError, "record.json.*build.log.*git failed"):
                integration.read_built_archive(blob, expected_module='github.com/example/probe',
                                               expected_pipeline='a' * 64)

    def test_integration_reports_wrong_member_type(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode='w:gz') as archive:
            for name in ('record.json', 'exports.json', 'build.log'):
                entry = tarfile.TarInfo(name)
                if name == 'exports.json':
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = 'record.json'
                archive.addfile(entry, io.BytesIO(b''))
        with self.assertRaisesRegex(RuntimeError, "exports.json.*'2'"):
            integration.read_built_archive(output.getvalue(), expected_module='github.com/example/probe',
                                           expected_pipeline='a' * 64)

    def test_duration_header_matches_worker_integer_parser(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with mock.patch.object(builder, 'REVISION', 'current'), \
             mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap'), \
             mock.patch.object(builder, 'build', return_value=(b'archive', 1.001)):
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('POST', '/build', body=b'{}', headers={'X-Docs-Expect-Revision': 'current'})
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                seconds = int(response.headers['X-Docs-Builder-Seconds'])
                self.assertTrue(0 <= seconds <= 900)
                self.assertEqual(seconds, 2)
                response.read()
                client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_http_refuses_bad_revision_and_oversized_body(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with mock.patch.object(builder, 'REVISION', 'current'), mock.patch.object(builder.docs_confine, 'reap'), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder, 'BOOT_ERROR', None), mock.patch.object(builder, 'build') as build:
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('POST', '/build', body=b'{}', headers={'X-Docs-Expect-Revision': 'old'})
                response = client.getresponse()
                self.assertEqual(response.status, 409)
                response.read()
                client.close()
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('POST', '/build', body=b'x' * 4097, headers={'X-Docs-Expect-Revision': 'current'})
                response = client.getresponse()
                self.assertEqual(response.status, 400)
                response.read()
                client.close()
                build.assert_not_called()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_probe_http_reports_sanitized_stderr_tail(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        detail = builder.probe_failure('doc', 'inspect', 1, b'noise\nError: helper failed\n')
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap'), \
             mock.patch.object(builder, 'probe', side_effect=RuntimeError(detail)):
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('POST', '/probe', body=b'')
                response = client.getresponse()
                self.assertEqual(response.status, 500)
                reason = json.loads(response.read())['reason']
                self.assertIn('status=1', reason)
                self.assertIn('Error: helper failed', reason)
                self.assertLessEqual(len(reason.encode('ascii')), 1024)
                client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_health_refuses_reuse_after_cleanup_failure(self):
        server = builder.HTTPServer(('127.0.0.1', 0), builder.Handler)
        server.exit_after_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        with mock.patch.object(builder, 'BOOT_ERROR', None), \
             mock.patch.object(builder.docs_confine, 'cleanup_failed', False), \
             mock.patch.object(builder.docs_confine, 'reap', side_effect=RuntimeError('failure')):
            thread.start()
            try:
                client = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                client.request('GET', '/health')
                response = client.getresponse()
                self.assertEqual(response.status, 503)
                self.assertFalse(json.loads(response.read())['ok'])
                self.assertTrue(server.exit_after_response)
                client.close()
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_probe_refuses_missing_cpu_or_scratch_evidence(self):
        cases = [
            (1, b'', b'IYI_DOCS_COMPILER_STARTED\n'),
            (1, b'', b'IYI_DOCS_COMPILER_STARTED\nIYI_DOCS_CPU_LIMIT_KILLED\n'),
        ]
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False):
            expected = (integration.FIXTURES / 'expect-confined.txt').read_bytes().splitlines(keepends=True)
            normal = [(0, b''.join(expected[:1]), b''),
                      (124, b'', b'IYI_DOCS_BUDGET_PROBE_STARTED\nsandbox process budget exceeded\n'),
                      (0, b''.join(expected[1:30]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
                      (0, b''.join(expected[30:59]).replace(b'process-enforcement: REFUSED', b'process-enforcement: PARENT'), b''),
                      (0, b''.join(expected[59:60]), b''), (0, b''.join(expected[60:61]), b'')]
            with mock.patch.object(builder.docs_confine, 'run', side_effect=normal + [cases[0], (124, b'', b'sandbox scratch exceeded its limit')]):
                with self.assertRaisesRegex(RuntimeError, 'probe doc/spin status=1'):
                    builder.probe()
            with mock.patch.object(builder.docs_confine, 'run', side_effect=normal + [cases[1], (124, b'', b'other reason')]):
                with self.assertRaisesRegex(RuntimeError, 'probe doc/scratch status=124'):
                    builder.probe()

    def test_probe_rejects_non_executable_cache_before_compiler(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(builder.docs_confine, 'SCRATCH', Path(root)), \
             mock.patch.object(builder, 'FIXTURES', integration.FIXTURES), mock.patch.object(builder, 'UNSAFE', False):
            with mock.patch.object(builder.docs_confine, 'run', return_value=(
                    1, b'', b'scratch cache is not executable (possibly noexec)\n')) as run:
                with self.assertRaisesRegex(RuntimeError, 'scratch cache is not executable'):
                    builder.probe()
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.kwargs['_probe'], 'cache-exec')

    def test_probe_failure_retains_head_tail_and_watcher_values(self):
        stderr = (b'no-egress: verified in-process\n' + b'x' * 5000 +
                  b'\nwatcher=rss measured_bytes=1200000000 limit_bytes=1073741824 elapsed=0.5s\n'
                  b'sandbox aggregate memory exceeded its limit\n')
        reason = builder.probe_failure('doc', 'inspect', 124, stderr)
        self.assertIn('stderr_head=no-egress: verified', reason)
        self.assertIn('stderr_tail=', reason)
        self.assertIn('watcher=rss measured_bytes=1200000000', reason)
        self.assertIn('limit_bytes=1073741824', reason)
        self.assertIn('sandbox aggregate memory exceeded its limit', reason)
        self.assertLessEqual(len(reason), builder.MAX_REASON)

    def test_probe_error_keeps_sanitized_tail_and_status(self):
        diagnostic = b'x' * 1500 + b'\n\x1b[31mError: helper failed\x1b[0m\n'
        reason = builder.probe_failure('doc', 'inspect', 125, diagnostic)
        self.assertLessEqual(len(reason.encode('ascii')), 1024)
        self.assertTrue(reason.startswith('probe doc/inspect status=125 stderr_head='))
        self.assertIn('stderr_tail=', reason)
        self.assertIn('Error: helper failed', reason)
        self.assertTrue(all(char in builder.REASON_CHARS for char in reason))
        redacted = builder.safe_reason('authorization=example-secret\nnext')
        self.assertNotIn('example-secret', redacted)
        self.assertIn('[redacted]', redacted)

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
