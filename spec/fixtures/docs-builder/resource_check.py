#!/usr/bin/env python3
"""Exercise aggregate RSS and open-unlinked scratch limits via real macros."""
import os
import signal
import tempfile
from pathlib import Path
import docs_confine


def check_orphan_reaping():
    docs_confine.set_subreaper()
    read_fd, write_fd = os.pipe()
    intermediate = os.fork()
    if intermediate == 0:
        os.close(read_fd)
        child = os.fork()
        if child == 0:
            os.setgid(20001)
            os.setuid(20001)
            os._exit(0)
        os.write(write_fd, str(child).encode())
        os._exit(0)
    os.close(write_fd)
    child = int(os.read(read_fd, 32))
    os.close(read_fd)
    os.waitpid(intermediate, 0)
    signal.alarm(10)
    try:
        os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT)
    finally:
        signal.alarm(0)
    path = Path('/proc') / str(child) / 'status'
    status = path.read_bytes()
    if 20001 not in docs_confine._uid_from_status(status) or docs_confine._state_from_status(status) != 'Z':
        raise RuntimeError('orphan did not become a confined zombie')
    if child in docs_confine._uid_processes():
        raise RuntimeError('zombie counted as a live confined process')
    docs_confine.reap()
    if path.exists():
        raise RuntimeError('orphan zombie was not reaped')
    print('orphan zombie: detected, excluded from live count and reaped', flush=True)


check_orphan_reaping()

with tempfile.TemporaryDirectory(prefix='resource-check-', dir=docs_confine.SCRATCH) as tmp:
    workspace = Path(tmp)
    (workspace / '.docs-build-workspace').touch()
    for name in ('source', 'consumer', 'cache'):
        (workspace / name).mkdir()
    (workspace / 'source/iyi.mod').write_text('module github.com/example/probe\n')
    (workspace / 'consumer/iyi.mod').write_text('module example.test/docs-consumer\n')
    (workspace / 'consumer/docs-check.iyi').touch()
    for case, expected in [('process-pressure', b'sandbox process budget exceeded'),
                           ('memory-aggregate', b'sandbox aggregate memory exceeded its limit'),
                           ('scratch-unlinked', b'sandbox scratch exceeded its limit')]:
        status, _, stderr = docs_confine.run('0' * 64, workspace, 'doc', _probe=case)
        if status != 124 or expected not in stderr or b'IYI_DOCS_BUDGET_PROBE_STARTED\n' not in stderr:
            raise SystemExit(f'{case} did not hit its budget: status={status}, stderr={stderr[-1024:]!r}')
        if docs_confine._uid_processes():
            raise SystemExit(f'{case} left confined processes alive')
        print(f'{case}: stopped by watcher; confined processes reaped', flush=True)
