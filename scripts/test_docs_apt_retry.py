from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def apt_layers():
    layers = []
    for path in ROOT.rglob('*Dockerfile'):
        if '.git' in path.parts:
            continue
        text = path.read_text().replace('\\\n', ' ')
        for line in text.splitlines():
            if line.startswith('RUN ') and re.search(r'\bapt-get\b.*\binstall\b', line):
                layers.append((path, line[4:]))
    return layers


class AptRetryTest(unittest.TestCase):
    def test_each_install_layer_refreshes_and_fails_closed(self):
        layers = apt_layers()
        self.assertEqual(len(layers), 4, 'update this expectation when adding an apt install layer')
        for path, layer in layers:
            with self.subTest(path=path):
                self.assertIn('for attempt in 1 2 3 4 5; do', layer)
                self.assertIn('apt-get -o Acquire::Retries=5 update', layer)
                self.assertIn('apt-get -o Acquire::Retries=5 install', layer)
                self.assertIn('${fix_missing}', layer)
                self.assertIn('dpkg-query -W', layer)
                self.assertIn('fix_missing=--fix-missing; sleep 5;', layer)
                self.assertIn('if [ "$attempt" -eq 5 ]; then exit 1; fi;', layer)

    def test_actual_wrappers_retry_and_fail_after_five_attempts(self):
        for path, layer in apt_layers():
            loop = layer.split('done;', 1)[0] + 'done;'
            for failures, missing in ((1, False), (5, False), (0, True)):
                with self.subTest(path=path, failures=failures, missing=missing), tempfile.TemporaryDirectory() as tmp:
                    directory = Path(tmp)
                    apt = directory / 'apt-get'
                    apt.write_text('#!/bin/sh\necho "$*" >> "$TRACE"\n'
                                   'case "$*" in *" update") exit 0;; esac\n'
                                   'n=0; [ ! -f "$COUNT" ] || n=$(cat "$COUNT")\n'
                                   'n=$((n+1)); echo "$n" > "$COUNT"\n'
                                   '[ "$n" -gt "$FAILURES" ]\n')
                    apt.chmod(0o755)
                    sleep = directory / 'sleep'
                    sleep.write_text('#!/bin/sh\nexit 0\n')
                    sleep.chmod(0o755)
                    query = directory / 'dpkg-query'
                    query.write_text('#!/bin/sh\nif [ "$MISSING" = 1 ]; then printf not-installed; else printf installed; fi\n')
                    query.chmod(0o755)
                    env = {'PATH': str(directory) + ':/usr/bin:/bin',
                           'TRACE': str(directory / 'trace'), 'COUNT': str(directory / 'count'),
                           'FAILURES': str(failures), 'MISSING': '1' if missing else '0'}
                    result = subprocess.run(['/bin/sh', '-c', loop], env=env, capture_output=True)
                    self.assertEqual(result.returncode == 0, failures == 1 and not missing)
                    calls = (directory / 'trace').read_text().splitlines()
                    updates = [call for call in calls if call.endswith(' update')]
                    installs = [call for call in calls if ' install ' in call]
                    self.assertEqual(len(updates), 5 if missing else min(failures + 1, 5))
                    self.assertEqual(len(installs), len(updates))
                    self.assertNotIn('--fix-missing', installs[0])
                    self.assertTrue(all('--fix-missing' in call for call in installs[1:]))


if __name__ == '__main__':
    unittest.main()
