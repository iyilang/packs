#!/usr/bin/env python3
"""Exercise a baked std store and measure the renderer on loopback."""
from collections import Counter
import concurrent.futures
import http.client
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
CSP = "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def request(port, path):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=120)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()
    finally:
        connection.close()


def checked(port, path, kind=None):
    status, headers, body = request(port, path)
    require(status == 200, f'{path}: HTTP {status}, expected 200')
    if kind:
        actual = headers.get('content-type', '').split(';', 1)[0].strip().lower()
        require(actual == kind, f'{path}: Content-Type {actual!r}, expected {kind!r}')
    return headers, body


def simultaneous(port, path):
    barrier = threading.Barrier(20)

    def one(_):
        barrier.wait(timeout=30)
        start = time.perf_counter()
        checked(port, path)
        return (time.perf_counter() - start) * 1000

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        samples = sorted(executor.map(one, range(20)))
    return samples[math.ceil(0.95 * len(samples)) - 1]


def negative_controls(store, export_path, temporary):
    def rejected(name, compiler, directory, extra, expected):
        env = os.environ.copy()
        env.update(IYI=str(compiler), DOCS_DIR=str(directory), DOCS_CATALOG_SOURCE='std-proof', **extra)
        result = subprocess.run([str(ROOT / 'scripts/docs_std_store.sh')], cwd=ROOT, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        require(result.returncode != 0 and all(text in result.stdout for text in expected),
                f'{name}: expected refusal, got exit {result.returncode}: {result.stdout[-2000:]}')
        print(f'PASS negative {name}: entry point exited {result.returncode}', flush=True)

    rejected('missing compiler', temporary / 'missing-iyi', temporary / 'missing-store', {},
             ['compiler unavailable'])
    empty = temporary / 'empty-source'
    (empty / 'std').mkdir(parents=True)
    rejected('empty std directory', os.environ['IYI'], temporary / 'empty-store',
             {'IYI_PATH': str(empty)}, ['std directory contains no modules'])
    bad = temporary / 'corrupt-iyi'
    bad.write_text('#!/bin/sh\nif [ "$1" = doc ]; then printf "invalid-json\\n"; exit 0; fi\n'
                   f'exec {shlex.quote(os.environ["IYI"])} "$@"\n')
    bad.chmod(0o755)
    rejected('corrupted compiler export', bad, temporary / 'bad-store', {},
             ['std docs:', 'Expecting value'])
    corrupt = temporary / 'corrupt-store'
    shutil.copytree(store, corrupt)
    object_path = corrupt / export_path
    raw = bytearray(object_path.read_bytes())
    raw[0] ^= 1
    object_path.write_bytes(raw)
    env = os.environ.copy()
    env['DOCS_DIR'] = str(corrupt)
    result = subprocess.run([str(ROOT / 'bin/docs_read_current')], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
    require(result.returncode != 0 and 'object digest mismatch' in result.stdout,
            f'corrupt stored export was not refused: {result.stdout[-2000:]}')
    print('PASS negative corrupted stored export: docs_read_current refused the digest', flush=True)


def main():
    store = Path(os.environ['DOCS_DIR']).resolve(strict=True)
    current = (store / 'current').read_bytes()
    index_path = current.decode().split()[0]
    index_bytes = (store / index_path).read_bytes()
    index = json.loads(index_bytes)
    modules = index['std']['modules']
    require(index['compiler']['version'] == '0.22.0', 'wrong compiler in index')
    built = [module for module in modules if module['status'] == 'built']
    empty = [module for module in modules if module['status'] == 'empty']
    export_path = index['std']['exports']['std/json']
    generator_env = os.environ.copy()
    generator_env.update(DOCS_EXPORT=str(store / export_path), DOCS_PACKAGE='std')
    generated = subprocess.run([str(ROOT / 'bin/docs_lines')], cwd=ROOT, env=generator_env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True, timeout=120)
    generated = json.loads(generated.stdout)
    require(not generated['truncated'], 'std import-line generation was truncated')
    candidates = [item for module in modules for item in module['imports']]
    identity = lambda item: (item['kind'], item['module'], item['line'])
    require(Counter(map(identity, candidates)) == Counter(map(identity, generated['imports'])),
            'the store is missing or duplicating generated import candidates')
    imports = {item['line']: item['ok'] for item in candidates}
    expected = {item['line'] for item in generated['imports']}
    require((len(built), len(empty)) == (109, 12), 'unexpected std module counts')
    require(expected and set(imports) == expected, 'generated imports do not match checked lines')
    require(all(item['ok'] is True for item in candidates), 'one or more std imports failed their compiler check')
    print(f"PASS U1 compiler=0.22.0 built={len(built)} empty={len(empty)} import_checks={len(imports)} "
          f"import_candidates={len(candidates)} passed={sum(imports.values())} "
          f"failed={len(imports) - sum(imports.values())}", flush=True)
    print('U1_IMPORT_LINES ' + json.dumps(sorted(imports), separators=(',', ':')), flush=True)
    export_bytes = (store / export_path).read_bytes()
    record_bytes = (store / built[0]['record']).read_bytes()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    env.update(DOCS_DIR=str(store), PORT=str(port), IYI_WEB_ENV='production')
    with tempfile.TemporaryDirectory(prefix='docs-std-http-') as temporary:
        temporary = Path(temporary)
        metrics = temporary / 'time.txt'
        log = temporary / 'server.log'
        with log.open('wb') as server_log:
            timer = subprocess.Popen(['/usr/bin/time', '-v', '-o', str(metrics), str(ROOT / 'bin/docs')],
                                     cwd=ROOT, env=env, stdout=server_log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 60
                while True:
                    if timer.poll() is not None:
                        raise RuntimeError(f'docs server exited: {log.read_text(errors="replace")}')
                    try:
                        checked(port, '/health')
                        break
                    except (OSError, http.client.HTTPException):
                        if time.monotonic() >= deadline:
                            raise RuntimeError(f'docs server did not start: {log.read_text(errors="replace")}')
                        time.sleep(0.1)
                print('PASS C10 /health 200', flush=True)
                _, home = checked(port, '/', 'text/html')
                require(b'std/json' in home, 'home page does not list std/json')
                headers, std = checked(port, '/std', 'text/html')
                require(headers.get('content-security-policy') == CSP, '/std CSP differs from docs.iyi')
                require(headers.get('x-content-type-options', '').lower() == 'nosniff', '/std missing nosniff')
                require(b'std/json' in std, '/std does not list std/json')
                print('PASS C10 /std 200 HTML exact CSP and nosniff', flush=True)
                groups = index['std'].get('categories', [])
                placed = [name for group in groups for name in group['modules']]
                require(groups and sorted(placed) == sorted(module['module'] for module in modules),
                        'the std groups do not place every module exactly once')
                for module in modules:
                    link = f'href="/{module["module"]}"'.encode()
                    require(std.count(link) == 1, f'/std lists {module["module"]} {std.count(link)} times')
                print(f'PASS /std lists {len(modules)} modules once each in {len(groups)} groups', flush=True)
                _, browse = checked(port, '/browse', 'text/html')
                require(b'>Modules</h2>' not in browse and b'href="/std/json"' not in browse and b'>Packages</h2>' in browse, '/browse is not the packages directory')
                _, packages = checked(port, '/packages', 'text/html')
                require(b'No community packages are documented here yet.' in packages, '/packages lacks its empty state')
                _, packages_json = checked(port, '/packages/-/exports.json', 'application/json')
                require(json.loads(packages_json) == {'modules': []}, '/packages JSON is not the empty package list')
                print('PASS /browse packages only, /packages empty state in HTML and JSON', flush=True)
                _, module = checked(port, '/std/json', 'text/html')
                require(b'std/json' in module and b'Any' in module, '/std/json lacks its API')
                _, type_page = checked(port, '/std/json/Any', 'text/html')
                require(b'Any' in type_page, '/std/json/Any lacks its type')
                print('PASS C10 /std/json 200 and std type page', flush=True)
                _, markdown = checked(port, '/std/json/-/index.md', 'text/markdown')
                require(b'std/json' in markdown, 'std markdown lacks module name')
                print('PASS C10 /std/json/-/index.md text/markdown', flush=True)
                _, raw = checked(port, '/std/json/-/exports.json', 'application/json')
                require(json.loads(raw)['compiler'] == '0.22.0', 'std JSON names a different compiler')
                print('PASS C10 /std/json/-/exports.json application/json compiler=0.22.0', flush=True)
                _, css = checked(port, '/docs-assets/docs.css', 'text/css')
                require(css, 'docs stylesheet is empty')
                print('PASS C10 /docs-assets/docs.css 200', flush=True)
                _, search = checked(port, '/search?q=json', 'text/html')
                require(b'/std/json' in search, 'std/json missing from search results')
                print('PASS std-only home and search', flush=True)
                for path in ('/current', '/index/x', '/exports/x', '/builds/x'):
                    status, _, body = request(port, path)
                    require(status == 404 and b'Page not found' in body, f'{path}: not renderer 404')
                    require(all(secret not in body for secret in (current, index_bytes, export_bytes, record_bytes)),
                            f'{path}: store bytes exposed')
                    print(f'PASS C10 {path} renderer 404', flush=True)

                def page_size(module):
                    path = '/' + module['module']
                    _, body = checked(port, path, 'text/html')
                    return len(body), path

                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                    size, largest = max(executor.map(page_size, built))
                print(f'U2 largest_module={largest} html_bytes={size} pages_measured={len(built)}', flush=True)
                for path in (largest, '/search?q=json'):
                    p95 = simultaneous(port, path)
                    print(f'U2 path={path} concurrency=20 requests=20 p95_ms={p95:.3f}', flush=True)
            finally:
                if timer.poll() is None:
                    children = Path(f'/proc/{timer.pid}/task/{timer.pid}/children').read_text().split()
                    for child in children:
                        try:
                            os.kill(int(child), signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    timer.wait(timeout=30)
                if metrics.exists():
                    lines = metrics.read_text().splitlines()
                    rss = next((line.strip() for line in lines if 'Maximum resident set size' in line), None)
                    if rss:
                        print(f'U2 docs {rss}', flush=True)
        require(metrics.exists() and 'Maximum resident set size' in metrics.read_text(),
                'time did not report renderer peak RSS')
        negative_controls(store, export_path, temporary)


if __name__ == '__main__':
    try:
        main()
    except (AssertionError, OSError, RuntimeError, KeyError, ValueError, subprocess.SubprocessError) as error:
        print(f'std store proof: {error}', file=sys.stderr)
        raise SystemExit(1)
