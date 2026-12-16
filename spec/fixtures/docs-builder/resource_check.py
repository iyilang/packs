#!/usr/bin/env python3
"""Exercise aggregate RSS and open-unlinked scratch limits via real macros."""
import tempfile
from pathlib import Path
import docs_confine


with tempfile.TemporaryDirectory(prefix='resource-check-', dir=docs_confine.SCRATCH) as tmp:
    workspace = Path(tmp)
    (workspace / '.docs-build-workspace').touch()
    for name in ('source', 'consumer', 'cache'):
        (workspace / name).mkdir()
    (workspace / 'source/iyi.mod').write_text('module github.com/example/probe\n')
    (workspace / 'consumer/iyi.mod').write_text('module example.test/docs-consumer\n')
    (workspace / 'consumer/docs-check.iyi').touch()
    for case, expected in [('memory-aggregate', b'sandbox aggregate memory exceeded its limit'),
                           ('scratch-unlinked', b'sandbox scratch exceeded its limit')]:
        status, _, stderr = docs_confine.run('0' * 64, workspace, 'doc', _probe=case)
        if status != 124 or expected not in stderr or b'IYI_DOCS_BUDGET_PROBE_STARTED\n' not in stderr:
            raise SystemExit(f'{case} did not hit its budget: status={status}, stderr={stderr[-1024:]!r}')
        if docs_confine._uid_processes():
            raise SystemExit(f'{case} left confined processes alive')
        print(f'{case}: stopped by watcher; confined processes reaped', flush=True)
