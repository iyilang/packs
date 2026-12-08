#!/usr/bin/env python3
"""How to fetch and import each module: derived, then checked against iyi.

derive() computes every `iyi get`, `require` and `import` line the mock shows
from two inputs only: the module path (the `module` line of the version's
iyi.mod) and the exports `iyi doc --json` printed. build.py puts its result in
the page; nothing in the page is typed by hand.

    python3 imports.py IYI     # writes data/import-check.json

runs the derived lines through a real compiler: one scratch consumer per
version (`iyi init`, `iyi get PATH@TAG --as ALIAS`), then `iyi check` on a
file holding each import line. The page shows the result beside each line.

The rule, from SPEC.md ("A short name for a requirement"), `iyi get --help`
and iyi 0.22.0:

- PATH is the version's iyi.mod `module` line. `iyi get` refuses any other
  spelling: a path with capitals ("not a module path") or a path the
  repository's iyi.mod disagrees with ("identity is the path").
- ALIAS (`--as`) is one lower-case word other than `std`: the path's last
  segment, a `/vN` major suffix dropped, `-` and `.` written `_`.
- `iyi get` writes `require PATH TAG as ALIAS` into iyi.mod.
- A module the exports name M is imported as ALIAS/M; the bare ALIAS is the
  file named after the path's last segment, so `import db` and `import
  db/db` are the same module, while iyi-web, which has no `iyi-web.iyi`,
  has no bare form.
- `::{a, b}` selects exported types (visibility pub), functions and macros.
  Namespaces (`module`, `lib`, which the exports list with no visibility)
  are not selectable, and neither is a setter (`name=`), which the parser
  refuses inside braces. `::*` brings every exported name.
- std modules are `import std/<module>`, with nothing to get.
"""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = pathlib.Path(__file__).resolve().parent
SHOWN_NAMES = 8  # more than this and the shown line is `::*`

def root_segment(path):
    segs = path.split('/')
    return segs[-2] if len(segs) > 3 and re.fullmatch(r'v\d+', segs[-1]) else segs[-1]

def alias_for(path):
    return re.sub(r'[^a-z0-9_]', '_', root_segment(path).lower())

def get_path(module, version):
    """The path `iyi get` accepts: the tag's iyi.mod `module` line."""
    return (version or {}).get('mod', {}) and version['mod']['module'] or module.lower()

def import_path(path, alias, module):
    if path == 'std':
        return module
    return alias if module == root_segment(path) else f'{alias}/{module}'

def selectable(mod):
    names = [t['name'] for t in mod['types'] if t.get('visibility') == 'pub']
    names += [f['name'] for f in mod['functions']] + [m['name'] for m in mod.get('macros', [])]
    out = []
    for n in names:
        if n not in out and not n.endswith('='):
            out.append(n)
    return out

def lines_for(p, names):
    every = f'import {p}::{{{", ".join(names)}}}' if names else f'import {p}'
    shown = every if len(names) <= SHOWN_NAMES else f'import {p}::*'
    return shown, every

def install(module, version, latest):
    path = get_path(module, version)
    alias = alias_for(path)
    pin = version and latest and version['tag'] != latest['tag']
    return {
        'path': path, 'alias': alias,
        'get': f'iyi get {path}{"@" + version["tag"] if pin else ""} --as {alias}',
        'require': f'require {path} {version["tag"] if version else "v0.0.0-<time>-<commit>"} as {alias}',
        'root': f'import {alias}',
        'rootFile': f'{root_segment(path)}.iyi',
    }

def export_imports(exp, alias):
    """For one `iyi doc --json` output: {modules: {module: {path, names,
    shown, every}}, root, example}. root is the module the bare alias names,
    if the package has one; example is the module a package page shows when
    it has none: the one with the most exports in the package's own directory."""
    out = {}
    for mod in exp['modules']:
        p = import_path(exp['package'], alias, mod['module'])
        names = selectable(mod)
        shown, every = lines_for(p, names)
        out[mod['module']] = {'path': p, 'names': names, 'shown': shown, 'every': every}
    root = next((k for k, d in out.items() if d['path'] == alias), None) if exp['package'] != 'std' else None
    own = root_segment(exp['package']).replace('-', '_')
    pool = [k for k in out if k.split('/')[0] == own] or list(out)
    example = root or max(pool, key=lambda k: (len(out[k]['names']), k), default=None)
    return {'modules': out, 'root': root, 'example': example}

def derive(catalog, exports):
    mods = {}
    for m in catalog['modules']:
        vs = m['versions']
        latest = vs[0] if vs else None
        entry = {'head': install(m['module'], None, None), 'versions': {}}
        for v in vs:
            entry['versions'][v['tag']] = install(m['module'], v, latest)
        mods[m['slug']] = entry
    keyed = {}
    for m in catalog['modules']:
        for v in m['versions']:
            key = v['docs'].get('exports')
            if key and key not in keyed:
                keyed[key] = export_imports(exports[key], alias_for(get_path(m['module'], v)))
    for key in catalog['std']['exports'].values():
        keyed[key] = export_imports(exports[key], 'std')
    return {'modules': mods, 'exports': keyed, 'shownNames': SHOWN_NAMES}

# ---------------------------------------------------------------- checking
def sh(cmd, cwd):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=1800)
    return r.returncode, (r.stdout + r.stderr).strip()

def first_error(out):
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    hit = next((l for l in lines if l.startswith('Error:')), lines[-1] if lines else '')
    return hit if len(hit) <= 300 else hit[:299] + '…'

def check_lines(iyi, project, lines):
    res = {}
    for i, line in enumerate(lines):
        f = project / f'line_{i}.iyi'
        f.write_text(line + '\nputs 1\n')
        code, out = sh([iyi, 'check', f.name], project)
        res[line] = {'ok': True} if code == 0 else {'ok': False, 'error': first_error(out)}
    return res

def source_files(checkout):
    out = []
    for dp, dn, fn in os.walk(checkout):
        dn[:] = [d for d in dn if not d.startswith('.')]
        out += [str(pathlib.Path(dp, f).relative_to(checkout))[:-4] for f in fn if f.endswith('.iyi') and not f.endswith('_test.iyi')]
    return sorted(out)

def check(iyi, catalog, exports, derived, work):
    version = sh([iyi, '--version'], work)[1].split(' (')[0].split()[-1]
    cache = pathlib.Path.home() / '.cache/iyi/mod'

    def one(job):
        m, v = job
        inst = derived['modules'][m['slug']]['versions'][v['tag']] if v else derived['modules'][m['slug']]['head']
        project = work / f"{inst['alias']}-{v['tag'] if v else 'head'}"
        project.mkdir(parents=True)
        sh([iyi, 'init', 'example.test/consumer'], project)
        target = inst['path'] + ('@' + v['tag'] if v else '')
        code, out = sh([iyi, 'get', target, '--as', inst['alias']], project)
        row = {'get': {'command': f"iyi get {target} --as {inst['alias']}", 'ok': code == 0, 'out': out.splitlines()[0] if out else ''}}
        if code:
            return m, v, row
        row['require'] = [l for l in (project / 'iyi.mod').read_text().splitlines() if l.startswith('require ')]
        key = v and v['docs'].get('exports')
        lines = []
        if key:
            for d in derived['exports'][key]['modules'].values():
                lines += [d['shown'], d['every']]
        resolved = row['require'][0].split()[2] if row['require'] else None
        checkout = cache / f"{inst['path']}@{resolved}" if resolved else None
        if checkout and checkout.is_dir():
            files = source_files(checkout)
            root = root_segment(inst['path'])
            row['rootFile'] = root in files
            if not key:
                row['files'] = files
        if not key and row.get('rootFile'):
            lines.append(inst['root'])
        row['lines'] = check_lines(iyi, project, list(dict.fromkeys(lines)))
        return m, v, row

    jobs = [(m, v) for m in catalog['modules'] for v in m['versions']] + [(m, None) for m in catalog['modules'] if not m['versions']]
    results = {}
    with ThreadPoolExecutor(8) as pool:
        for m, v, row in pool.map(one, jobs):
            results[f"{m['slug']}@{v['tag'] if v else 'head'}"] = row

    std = work / 'std'
    std.mkdir()
    sh([iyi, 'init', 'example.test/consumer'], std)
    lines = [l for key in catalog['std']['exports'].values() for d in derived['exports'][key]['modules'].values() for l in (d['shown'], d['every'])]
    results['std'] = {'lines': check_lines(iyi, std, list(dict.fromkeys(lines)))}
    return {'compiler': version, 'checked': catalog['snapshot'], 'results': results}

if __name__ == '__main__':
    iyi = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else shutil.which('iyi')
    catalog = json.loads((HERE / 'data/catalog.json').read_text())
    exports = {p.stem: json.loads(p.read_text()) for p in (HERE / 'data/exports').glob('*.json')}
    work = pathlib.Path(tempfile.mkdtemp(prefix='iyi-imports-'))
    report = check(iyi, catalog, exports, derive(catalog, exports), work)
    (HERE / 'data/import-check.json').write_text(json.dumps(report, indent=1, sort_keys=True) + '\n')
    bad = {k: [l for l, r in row.get('lines', {}).items() if not r['ok']] for k, row in report['results'].items()}
    print(f"{report['compiler']}: {sum(len(r.get('lines', {})) for r in report['results'].values())} import lines checked in {work}")
    for k, row in sorted(report['results'].items()):
        if not row.get('get', {'ok': True})['ok'] or bad[k]:
            print(' ', k, 'get refused:' if not row.get('get', {'ok': True})['ok'] else '', row.get('get', {}).get('out', ''), bad[k][:3])
