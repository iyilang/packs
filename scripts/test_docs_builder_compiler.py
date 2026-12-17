import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import docs_confine

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / 'spec/fixtures/docs-builder'
PINNED = Path('/Users/jwaldrip/.omp/wt/iyi-0.22.0/bin/iyi')


def compiler():
    override = os.environ.get('IYI_TEST_COMPILER')
    executable = override or (str(PINNED) if PINNED.is_file() else shutil.which('iyi'))
    if not executable:
        return None
    result = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=20)
    return executable if result.returncode == 0 and result.stdout.startswith('iyi 0.22.0 ') else None


class RealCompilerProbeTest(unittest.TestCase):
    def test_failed_probe_exposes_python_stderr_to_check_diagnostic(self):
        iyi = compiler()
        if not iyi:
            self.skipTest('iyi 0.22.0 compiler is not installed; set IYI_TEST_COMPILER')
        with tempfile.TemporaryDirectory(prefix='docs-builder-error-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            (root / 'iyi.mod').write_text('module github.com/example/probe\n')
            docs_confine.write_probe_source(root, 'doc')
            stub = root / 'failing-probe.py'
            stub.write_text('import sys\nsys.stderr.write("distinct python failure\\n")\nsys.exit(3)\n')
            helper = (FIXTURES / 'macro_probe.cr').read_text()
            helper = (helper.replace('@PROBE_PATH@', str(stub))
                      .replace('@CASE@', 'inspect')
                      .replace('@REDIRECT@', '> \\"$HOME/probe-output\\"')
                      .replace('@STATUS_PATH@', str(home / 'probe-system-status')))
            (root / 'docs-builder-helper.cr').write_text(helper)
            env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(home),
                   'TMPDIR': str(root), 'IYI_CACHE_DIR': str(root / 'cache'),
                   'IYI_MOD_MIRROR': str(root / 'no-mirror')}
            result = subprocess.run([iyi, 'check', '-f', 'json', 'probe.iyi'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=180)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('distinct python failure', result.stderr)

    def test_doc_and_check_execute_real_macro_helper(self):
        iyi = compiler()
        if not iyi:
            self.skipTest('iyi 0.22.0 compiler is not installed; set IYI_TEST_COMPILER')
        with tempfile.TemporaryDirectory(prefix='docs-builder-compiler-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(home),
                   'TMPDIR': str(root), 'IYI_CACHE_DIR': str(root / 'cache'),
                   'IYI_MOD_MIRROR': str(root / 'no-mirror')}
            stub = root / 'probe-stub.py'
            stub.write_text('import sys\nprint("pub struct StubMarker\\nend")\n')
            cases = ('inspect', 'plant', 'check', 'flood', 'spin', 'scratch',
                     'memory-aggregate', 'scratch-unlinked', 'process-pressure')
            for action, case in ((action, case) for action in ('doc', 'check') for case in cases):
                with self.subTest(action=action, case=case):
                    target = root / (action + '-' + case)
                    target.mkdir()
                    (target / 'iyi.mod').write_text('module github.com/example/probe\n')
                    docs_confine.write_probe_source(target, action)
                    output = home / 'probe-output'
                    status = home / 'probe-system-status'
                    for path in (output, status):
                        path.unlink(missing_ok=True)
                    helper = (FIXTURES / 'macro_probe.cr').read_text()
                    redirect = '' if case in ('flood', 'spin', 'scratch', 'memory-aggregate', 'scratch-unlinked', 'process-pressure') else '> \\"$HOME/probe-output\\"'
                    helper = (helper.replace('@PROBE_PATH@', str(stub))
                              .replace('@CASE@', case)
                              .replace('@REDIRECT@', redirect)
                              .replace('@STATUS_PATH@', str(status)))
                    (target / 'docs-builder-helper.cr').write_text(helper)
                    args = [iyi, 'doc', '--json', '.'] if action == 'doc' else [iyi, 'check', 'docs-check.iyi']
                    result = subprocess.run(args, cwd=target, env=env, capture_output=True, text=True, timeout=180)
                    self.assertEqual(result.returncode, 0, result.stderr[-4000:])
                    self.assertEqual(status.read_text(), '0')
                    if redirect:
                        self.assertEqual(output.read_text(), 'pub struct StubMarker\nend\n')
                    else:
                        self.assertFalse(output.exists())
                    if action == 'doc':
                        export = json.loads(result.stdout)
                        self.assertEqual(export['package'], 'github.com/example/probe')
                        self.assertTrue(export['modules'])


if __name__ == '__main__':
    unittest.main()
