import http.server
import io
import json
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import proof_docs_builder as proof


class ReadinessTest(unittest.TestCase):
    def test_real_http_progress_then_ready_checks_liveness_twice(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            calls = []
            def do_GET(self):
                self.calls.append(self.path)
                if self.path == '/live':
                    code, value = 200, {'ok': True}
                elif self.calls.count('/health') < 3:
                    code, value = 503, {'ok': False, 'reason': 'startup in progress'}
                else:
                    code, value = 200, {'ok': True, 'revision': 'test'}
                data = json.dumps(value).encode()
                self.send_response(code)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            def log_message(self, *_):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = proof.wait_ready('test', server.server_port, timeout=5, interval=0)
            self.assertEqual(result, {'ok': True, 'revision': 'test'})
            self.assertEqual(Handler.calls, ['/live', '/health', '/health', '/health', '/live'])
        finally:
            server.shutdown()
            thread.join()
            server.server_close()

    def test_boot_failure_is_immediate_and_includes_body_and_logs(self):
        replies = [(200, {}, b'{"ok":true}'),
                   urllib.error.HTTPError('http://localhost/health', 503, 'bad', None,
                                          io.BytesIO(b'{"ok":false,"reason":"sandbox failed"}'))]
        with mock.patch.object(proof, 'request', side_effect=replies) as call, \
             mock.patch.object(proof, '_docker_logs', return_value='specific boot log'):
            with self.assertRaisesRegex(RuntimeError, 'sandbox failed.*specific boot log'):
                proof.wait_ready('test', 1234, timeout=5, interval=0)
            self.assertEqual(call.call_count, 2)
            self.assertTrue(all(item.kwargs['timeout'] <= 5 for item in call.call_args_list))

    def test_malformed_and_other_503_are_not_retried(self):
        for body in (b'not json', b'{"ok":false,"reason":"other"}', b'x' * 4097):
            replies = [(200, {}, b'{"ok":true}'),
                       urllib.error.HTTPError('http://localhost/health', 503, 'bad', None,
                                              io.BytesIO(body))]
            with self.subTest(body=body[:30]), mock.patch.object(proof, 'request', side_effect=replies) as call, \
                 mock.patch.object(proof, '_docker_logs', return_value='logs'):
                with self.assertRaisesRegex(RuntimeError, 'logs'):
                    proof.wait_ready('test', 1234, timeout=5, interval=0)
                self.assertEqual(call.call_count, 2)

    def test_progress_deadline_fails_with_last_state_and_logs(self):
        replies = [(200, {}, b'{"ok":true}'),
                   urllib.error.HTTPError('http://localhost/health', 503, 'wait', None,
                                          io.BytesIO(b'{"ok":false,"reason":"startup in progress"}'))]
        with mock.patch.object(proof, 'request', side_effect=replies), \
             mock.patch.object(proof.time, 'monotonic', side_effect=[0, .1, .2, 1, 1.1]), \
             mock.patch.object(proof, '_docker_logs', return_value='last boot log'):
            with self.assertRaisesRegex(RuntimeError, 'deadline exceeded.*startup in progress.*last boot log'):
                proof.wait_ready('test', 1234, timeout=1, interval=0)


if __name__ == '__main__':
    unittest.main()
