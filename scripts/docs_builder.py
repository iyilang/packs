#!/usr/bin/env python3
"""Single-request hosted documentation builder."""
import io
import json
import math
import os
import re
import resource
import signal
import string
import sys
import tarfile
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ['DOCS_SANDBOX_BACKEND'] = 'confine'
import docs_build
import docs_catalog_build
import docs_confine
from docs_discover import SHA, parse_module, parse_version

ROOT = Path('/opt/docs')
FIXTURES = ROOT / 'fixtures/docs-builder'
COMPILER = '0.22.0'
COMPILER_SHA = (ROOT / 'compiler-sha256').read_text().strip()
MAX_BODY = 4096
MAX_TAR = 24 * 1024 * 1024
LIMITS = {'record.json': 1024 * 1024, 'exports.json': 16 * 1024 * 1024, 'build.log': 64 * 1024}
PIPELINE = (ROOT / 'pipeline-id').read_text().strip()
if not re.fullmatch(r'[0-9a-f]{64}', PIPELINE) or not re.fullmatch(r'[0-9a-f]{64}', COMPILER_SHA):
    raise RuntimeError('invalid pipeline or compiler id')
REVISION = os.environ.get('K_REVISION', '')
UNSAFE = os.environ.get('DOCS_BUILDER_UNSAFE') == '1'
BOOT_ERROR = None
MAX_REASON = 1024
REASON_CHARS = frozenset(string.ascii_letters + string.digits + " .,:;_/-=+()[]'@")


class Deadline(BaseException):
    pass


def _deadline(_signum, _frame):
    raise Deadline()


def safe_reason(text):
    """Return a bounded, single-line ASCII diagnostic suitable for an HTTP response."""
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(text))
    text = re.sub(r'(?i)\b(token|password|secret|authorization)(\s*[:=]\s*)\S+', r'\1\2[redacted]', text)
    return ''.join(char if char in REASON_CHARS else ' ' for char in text)[:MAX_REASON]


def probe_failure(action, case, status, stderr):
    prefix = f'probe {action}/{case} status={status} stderr_tail='
    text = stderr[-MAX_REASON:].decode('utf-8', 'replace')
    tail = safe_reason(text)
    return prefix + tail[-(MAX_REASON - len(prefix)):]


def probe():
    with tempfile.TemporaryDirectory(prefix='probe-', dir=docs_confine.SCRATCH) as tmp:
        work = Path(tmp)
        (work / '.docs-build-workspace').touch()
        for name in ('source', 'cache', 'consumer'):
            (work / name).mkdir()
        (work / 'source/iyi.mod').write_text('module github.com/example/probe\n')
        (work / 'consumer/iyi.mod').write_text('module example.test/docs-consumer\n')
        (work / 'consumer/docs-check.iyi').touch()
        status, stdout, stderr = docs_confine.run(PIPELINE, work, 'doc', _probe='cache-exec')
        if status != 0 or stdout != b'PROBE cache-exec: OPEN\n':
            raise RuntimeError(probe_failure('doc', 'cache-exec', status, stderr))
        pieces = [stdout]
        for action, case in [('doc', 'inspect'), ('check', 'inspect'), ('doc', 'plant'), ('check', 'check')]:
            status, stdout, stderr = docs_confine.run(PIPELINE, work, action, _probe=case)
            if status != 0:
                raise RuntimeError(probe_failure(action, case, status, stderr))
            pieces.append(stdout)
        status, _, stderr = docs_confine.run(PIPELINE, work, 'doc', _probe='spin')
        if (status in (0, 124, 125) or b'IYI_DOCS_COMPILER_STARTED\n' not in stderr or
                b'IYI_DOCS_CPU_LIMIT_KILLED\n' not in stderr):
            raise RuntimeError(probe_failure('doc', 'spin', status, stderr))
        pieces.append(b'PROBE cpu-enforcement: REFUSED\n')
        status, _, stderr = docs_confine.run(PIPELINE, work, 'doc', _probe='scratch')
        if status != 124 or b'sandbox scratch exceeded its limit' not in stderr:
            raise RuntimeError(probe_failure('doc', 'scratch', status, stderr))
        pieces.append(b'PROBE scratch-enforcement: REFUSED\n')
        return b''.join(pieces) + b'DOCS_PROBE_OK\n'


def startup():
    if os.geteuid() != 0:
        raise RuntimeError('builder requires root to drop privileges')
    docs_confine.set_subreaper()
    docs_confine.SCRATCH.mkdir(mode=0o711, exist_ok=True)
    for path, mode in [('/scratch', 0o711), ('/tmp', 0o755), ('/var/tmp', 0o755), ('/dev/shm', 0o755)]:
        os.chmod(path, mode)
    docs_confine.reap()
    actual = probe()
    expected = (FIXTURES / ('expect-unconfined.txt' if UNSAFE else 'expect-confined.txt')).read_bytes()
    if actual != expected:
        raise RuntimeError('boot confinement probe did not match expected verdicts')


def _read_bounded(path, limit):
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError('result exceeds transfer limit')
    return data


def _tar(result, log):
    record = _read_bounded(result / 'record.json', LIMITS['record.json'])
    document = json.loads(record)
    entries = {'record.json': record, 'build.log': log}
    export = result / 'exports.json'
    built = document.get('docs', {}).get('status') == 'built'
    if export.exists() != built:
        raise RuntimeError('result export does not match its status')
    if built:
        entries['exports.json'] = _read_bounded(export, LIMITS['exports.json'])
    if any(len(value) > LIMITS[name] for name, value in entries.items()):
        raise RuntimeError('result exceeds transfer limit')
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as archive:
        for name, value in entries.items():
            item = tarfile.TarInfo(name)
            item.size = len(value)
            item.mode = 0o644
            item.mtime = 0
            archive.addfile(item, io.BytesIO(value))
    if out.tell() > MAX_TAR:
        raise RuntimeError('compressed result exceeds transfer limit')
    return out.getvalue()


def build(payload):
    if not isinstance(payload, dict) or set(payload) != {'module', 'tag', 'commit'}:
        raise ValueError('expected module, tag and commit')
    module, tag, commit = payload['module'], payload['tag'], payload['commit']
    if not all(isinstance(value, str) for value in (module, tag, commit)):
        raise ValueError('module, tag and commit must be strings')
    _, _, major = parse_module(module)
    version = parse_version(tag)
    if not version or (major is not None and version[0][0] != major) or (major is None and version[0][0] > 1):
        raise ValueError('tag does not belong to module')
    if not SHA.fullmatch(commit):
        raise ValueError('invalid commit')
    start = time.monotonic()
    docs_confine.phase_timings.clear()
    with tempfile.TemporaryDirectory(prefix='request-', dir=docs_confine.SCRATCH) as tmp:
        result = Path(tmp) / 'result'
        alias = docs_catalog_build.alias_for(module, tag, ROOT / 'bin/docs_lines')
        deadline = int(os.environ.get('DOCS_BUILD_DEADLINE', '900'))
        if deadline < 1 or deadline > 900:
            raise RuntimeError('invalid build deadline')
        signal.signal(signal.SIGALRM, _deadline)
        signal.setitimer(signal.ITIMER_REAL, max(.001, start + deadline - time.monotonic()))
        try:
            docs_build.build(PIPELINE, module, tag, commit, alias, COMPILER,
                             ROOT / 'bin/docs_lines', result, deadline=start + deadline)
        except Deadline:
            raise RuntimeError('build exceeded its deadline') from None
        finally:
            signal.alarm(0)
        elapsed = time.monotonic() - start
        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        lines = [f'phase {name} seconds={duration:.3f}' for name, duration in docs_confine.phase_timings]
        lines.extend((f'builder seconds={elapsed:.3f}', f'peak_rss_kib={rss}'))
        log = ('\n'.join(lines) + '\n').encode()
        return _tar(result, log), elapsed


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, fmt, *args):
        pass

    def reply(self, status, body, content_type='application/json', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def json_reply(self, status, value):
        self.reply(status, json.dumps(value, separators=(',', ':')).encode())

    def do_GET(self):
        if self.path != '/health':
            return self.json_reply(404, {'error': 'not found'})
        if not BOOT_ERROR and not docs_confine.cleanup_failed:
            try:
                docs_confine.reap()
            except (OSError, RuntimeError):
                docs_confine.cleanup_failed = True
        if BOOT_ERROR or docs_confine.cleanup_failed:
            self.server.exit_after_response = True
            return self.json_reply(503, {'ok': False, 'reason': BOOT_ERROR or 'cleanup failed'})
        self.json_reply(200, {'ok': True, 'confined': not UNSAFE, 'unsafe': UNSAFE,
                              'revision': REVISION, 'pipeline': PIPELINE,
                              'compiler': {'version': COMPILER, 'sha256': COMPILER_SHA}})

    def do_POST(self):
        if BOOT_ERROR or docs_confine.cleanup_failed:
            self.server.exit_after_response = True
            return self.json_reply(503, {'ok': False, 'reason': BOOT_ERROR or 'cleanup failed'})
        status, body, kind, headers = 500, b'', 'application/json', {}
        try:
            if self.path == '/probe':
                status, body, kind = 200, probe(), 'text/plain'
            elif self.path == '/build':
                if self.headers.get('X-Docs-Expect-Revision') != REVISION:
                    status, body = 409, b'{"error":"revision mismatch"}'
                else:
                    length = self.headers.get('Content-Length', '')
                    if not length.isascii() or not length.isdigit() or int(length) > MAX_BODY:
                        raise ValueError('invalid request size')
                    raw = self.rfile.read(int(length))
                    if len(raw) != int(length):
                        raise ValueError('incomplete request')
                    try:
                        payload = json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise ValueError('invalid JSON') from None
                    body, elapsed = build(payload)
                    status, kind = 200, 'application/gzip'
                    headers = {'X-Docs-Pipeline': PIPELINE, 'X-Docs-Compiler': COMPILER,
                               'X-Docs-Builder-Seconds': str(math.ceil(elapsed))}
            else:
                status, body = 404, b'{"error":"not found"}'
        except ValueError as error:
            status, body = 400, json.dumps({'error': str(error).splitlines()[0][:256]}).encode()
        except Exception as error:
            status, body = 500, json.dumps({'reason': safe_reason(error)}).encode()
        finally:
            try:
                docs_confine.reap()
                if docs_confine.cleanup_failed:
                    raise RuntimeError('phase cleanup failed')
            except Exception:
                status, body, kind, headers = 503, b'{"ok":false,"reason":"cleanup failed"}', 'application/json', {}
                self.server.exit_after_response = True
        self.reply(status, body, kind, headers)


def main():
    global BOOT_ERROR
    try:
        startup()
    except Exception as error:
        BOOT_ERROR = safe_reason(error)
    server = HTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8080'))), Handler)
    server.exit_after_response = False
    while not server.exit_after_response:
        server.handle_request()
    server.server_close()
    return 1


if __name__ == '__main__':
    sys.exit(main())
