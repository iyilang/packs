#!/usr/bin/env python3
"""Exercise output-budget classification through docs_build and confinement."""
import io
import json
import os
import tarfile
import tempfile
import time
from pathlib import Path

os.environ['DOCS_SANDBOX_BACKEND'] = 'confine'
import docs_build
import docs_confine

original = docs_confine.run


def sandbox(image, workspace, action, *args, stdout_sink=None, **kwargs):
    if action != 'fetch':
        return original(image, workspace, action, *args, stdout_sink=stdout_sink, _probe='flood')
    with tarfile.open(fileobj=stdout_sink, mode='w:gz') as archive:
        for name in ('source', 'cache', 'consumer'):
            entry = tarfile.TarInfo(name)
            entry.type = tarfile.DIRTYPE
            archive.addfile(entry)
        for name, content in [('source/iyi.mod', b'module github.com/iyilang/jwt\n'),
                              ('tag-date', b'2025-01-01T00:00:00Z\n')]:
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return 0, b'', b'IYI_DOCS_FETCH_STARTED\n'


started = time.monotonic()
with tempfile.TemporaryDirectory(dir='/scratch') as tmp:
    docs_build.docs_sandbox.run = sandbox
    result = Path(tmp) / 'result'
    record = docs_build.build('0' * 64, 'github.com/iyilang/jwt', 'v0.1.0', 'a' * 40,
                              'jwt', '0.22.0', '/opt/docs/bin/docs_lines', result)
    if record['docs']['status'] != 'failed' or record['docs']['kind'] not in ('budget', 'compile'):
        raise SystemExit('flood did not produce a bounded build failure: ' + json.dumps(record['docs']))
    elapsed = time.monotonic() - started
    if elapsed > docs_confine.TIMEOUTS['doc'] + 15:
        raise SystemExit(f'flood exceeded its phase deadline: {elapsed:.2f}s')
    print(f"flood: failed/{record['docs']['kind']} seconds={elapsed:.2f}")
