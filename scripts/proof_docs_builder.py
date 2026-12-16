#!/usr/bin/env python3
"""Exercise the pipeline image and its confinement controls on Linux."""
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'spec/fixtures/docs-builder'
IMAGE = 'iyi-docs-builder-test:' + os.environ.get('GITHUB_RUN_ID', str(os.getpid())) + '-' + os.environ.get('GITHUB_RUN_ATTEMPT', '1')
NAMES = [IMAGE.replace(':', '-') + '-safe', IMAGE.replace(':', '-') + '-unsafe']
MODULE = 'github.com/jwaldrip/iyi-docs-probe'
TAG = 'v0.1.0'


def command(*args, capture=False):
    return subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None).stdout


def request(port, path, method='GET', data=None, headers=None):
    req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=950) as response:
        return response.status, dict(response.headers), response.read()


def start(name, unsafe=False):
    args = ['docker', 'run', '-d', '--rm', '--network', 'bridge', '--security-opt', 'seccomp=unconfined',
            '--memory', '4g', '--cpus', '2', '--tmpfs', '/scratch:rw,exec,nosuid,nodev,size=1536m,mode=0711',
            '--name', name, '-p', '127.0.0.1::8080', '-e', 'K_REVISION=test-revision']
    if unsafe:
        args += ['-e', 'DOCS_BUILDER_UNSAFE=1']
    command(*args, IMAGE, 'builder', capture=True)
    mapped = command('docker', 'port', name, '8080/tcp', capture=True).strip()
    port = int(mapped.rsplit(':', 1)[1])
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            status, _, body = request(port, '/health')
            health = json.loads(body)
            if status == 200:
                return port, health
        except urllib.error.HTTPError as error:
            if error.code == 503:
                logs = command('docker', 'logs', name, capture=True)
                raise RuntimeError(f'{name}: boot self-test failed: {error.read().decode()} {logs}') from error
            raise
        except (OSError, urllib.error.URLError):
            time.sleep(.25)
    raise RuntimeError(f'{name}: health did not become ready')


def inspect_probe(port, fixture):
    status, headers, body = request(port, '/probe', 'POST', b'')
    if status != 200 or not headers.get('Content-Type', '').startswith('text/plain'):
        raise RuntimeError('probe response invalid')
    expected = (FIXTURES / fixture).read_bytes()
    if body != expected:
        raise RuntimeError(f'probe differs from {fixture}:\n{body.decode("utf-8", "replace")}')
    print(body.decode(), end='')


def read_built_archive(raw, *, expected_module, expected_pipeline):
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
        members = archive.getmembers()
        details = [(entry.name[:120], entry.type.decode('ascii', 'replace'), entry.size)
                   for entry in members[:8]]
        names = [entry.name for entry in members]
        expected = {'record.json', 'exports.json', 'build.log'}
        if (len(members) != len(expected) or set(names) != expected or
                any(not entry.isfile() for entry in members)):
            record = None
            records = [entry for entry in members if entry.name == 'record.json' and entry.isfile()
                       and entry.size <= 1024 * 1024]
            if len(records) == 1:
                try:
                    record = json.load(archive.extractfile(records[0]))
                except (ValueError, OSError, UnicodeError):
                    record = '<invalid JSON>'
            if isinstance(record, dict):
                record = {'docs': record.get('docs'), 'install': record.get('install')}
            description = json.dumps(record, ensure_ascii=True, default=str)[:2048]
            raise RuntimeError(f'build archive members invalid: members={details!r}; record={description}')
        record = json.load(archive.extractfile('record.json'))
        export = json.load(archive.extractfile('exports.json'))
        log = archive.extractfile('build.log').read().decode()
    if (record['docs']['status'] != 'built' or record['build']['image'] != expected_pipeline or
            export['package'] != expected_module or export['compiler'] != '0.22.0'):
        summary = json.dumps({'docs': record.get('docs'), 'build': record.get('build'),
                              'package': export.get('package'), 'compiler': export.get('compiler')},
                             ensure_ascii=True, default=str)[:2048]
        raise RuntimeError(f'build result invalid: {summary}')
    return record, export, log


def memory_metrics(name):
    output = command('docker', 'exec', name, 'sh', '-c',
                     'cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.events',
                     capture=True).splitlines()
    peak, maximum = int(output[0]), int(output[1])
    events = dict(line.split() for line in output[2:])
    return peak, maximum, int(events['oom_kill'])


def main():
    try:
        command('docker', 'build', '--file', str(ROOT / 'docker/docs-pipeline.Dockerfile'), '--tag', IMAGE, str(ROOT))
        port, health = start(NAMES[0])
        if not health.get('ok') or not health.get('confined') or health.get('unsafe'):
            raise RuntimeError(f'confined health is invalid: {health}')
        print('confined health:', json.dumps(health, sort_keys=True))
        inspect_probe(port, 'expect-confined.txt')
        unsafe_port, unsafe_health = start(NAMES[1], True)
        if not unsafe_health.get('ok') or not unsafe_health.get('unsafe') or unsafe_health.get('confined'):
            raise RuntimeError(f'unsafe health is invalid: {unsafe_health}')
        inspect_probe(unsafe_port, 'expect-unconfined.txt')
        refs = command('git', 'ls-remote', f'https://{MODULE}.git',
                       f'refs/tags/{TAG}', f'refs/tags/{TAG}^{{}}', capture=True).splitlines()
        parsed = [line.split() for line in refs]
        if not parsed:
            raise RuntimeError('probe release tag not found')
        commit = next((sha for sha, ref in parsed if ref.endswith('^{}')), parsed[0][0])
        body = json.dumps({'module': MODULE, 'tag': TAG, 'commit': commit}).encode()
        status, headers, result = request(port, '/build', 'POST', body,
                                          {'Content-Type': 'application/json', 'X-Docs-Expect-Revision': 'test-revision'})
        if status != 200 or headers.get('X-Docs-Pipeline') != health['pipeline'] or headers.get('X-Docs-Compiler') != '0.22.0':
            raise RuntimeError('build response headers invalid')
        record, export, log = read_built_archive(result, expected_module=MODULE,
                                                expected_pipeline=health['pipeline'])
        types = {entry.get('name') for module in export['modules']
                 for entry in module.get('api', {}).get('types', [])}
        if 'DocsProbe' not in types:
            raise RuntimeError('probe export is missing DocsProbe')
        print(f"probe: {record['docs']['status']} package={export['package']} compiler={export['compiler']} pipeline={record['build']['image']}")
        print(log, end='')
        _, _, oom_before = memory_metrics(NAMES[0])
        command('docker', 'exec', '-e', 'PYTHONPATH=/opt/docs/scripts', NAMES[0],
                'python3', '/opt/docs/fixtures/docs-builder/resource_check.py')
        command('docker', 'exec', '-e', 'PYTHONPATH=/opt/docs/scripts', NAMES[0],
                'python3', '/opt/docs/fixtures/docs-builder/flood_check.py')
        peak, maximum, oom_after = memory_metrics(NAMES[0])
        if maximum != 4 * 1024 ** 3 or peak > maximum or oom_after != oom_before:
            raise RuntimeError(f'flood exceeded memory budget: peak={peak} max={maximum} oom_kill={oom_after - oom_before}')
        print(f'flood: memory_peak_bytes={peak} memory_limit_bytes={maximum} oom_kill_delta={oom_after - oom_before}')
        command('docker', 'exec', NAMES[0], 'python3', '-c',
                'import os; assert not os.listdir("/scratch"), "scratch not wiped after flood"')
        status, _, health_after = request(port, '/health')
        if status != 200 or not json.loads(health_after).get('confined'):
            raise RuntimeError('builder did not survive the flood')
        status, headers, result = request(port, '/build', 'POST', body,
                                          {'Content-Type': 'application/json', 'X-Docs-Expect-Revision': 'test-revision'})
        if (status != 200 or headers.get('X-Docs-Pipeline') != health['pipeline'] or
                headers.get('X-Docs-Compiler') != '0.22.0'):
            raise RuntimeError('build after flood response headers invalid')
        read_built_archive(result, expected_module=MODULE,
                           expected_pipeline=health['pipeline'])
        print('post-flood: scratch empty, supervisor healthy, next probe build succeeded')
    finally:
        for name in NAMES:
            subprocess.run(['docker', 'rm', '-f', name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(['docker', 'image', 'rm', IMAGE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    main()
