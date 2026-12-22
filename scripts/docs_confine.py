#!/usr/bin/env python3
"""Run a docs build phase under the hosted builder's Linux confinement."""
import ctypes
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

import docs_sandbox
from docs_egress import EgressProxy

TIMEOUTS = docs_sandbox.TIMEOUTS
MAX_STDOUT = docs_sandbox.MAX_STDOUT
MAX_STDERR = docs_sandbox.MAX_STDERR
MAX_SCRATCH = 768 * 1024 * 1024
MAX_ENTRIES = 100000
# RSS counts shared pages once per process, deliberately conservative. This
# leaves room below the 4 GiB instance for scratch, the supervisor and bursts.
MAX_PHASE_RSS = 2 * 1024 * 1024 * 1024
MAX_PHASE_TASKS = 64
MAX_PHASE_CPU_SECONDS = 300
# The import helper reads an export of a few hundred KiB and uses a few MiB of
# resident memory, but the iyi runtime reserves address space up front: under
# `prlimit --as` the helper aborts with "iyi: out of memory" below about 1 GiB,
# even for a 3 KiB export (measured on compiler 0.22.0, ubuntu:24.04 x86_64:
# 768 MiB fails, 1 GiB passes). Resident memory stays bounded by the phase
# watcher and the container, so this caps reservations, not use.
HELPER_ADDRESS_SPACE = 2 * 1024 * 1024 * 1024
WATCH_INTERVAL = 0.05
SCRATCH = Path('/scratch')
PROC = Path('/proc')
UIDS = (20001, 20002)
cleanup_failed = False
phase_timings = []


_UID_RECORD = re.compile(rb'\nTracerPid:\s*[0-9]+\nUid:\s*([0-9]+)\s+([0-9]+)\s+([0-9]+)\s+([0-9]+)\nGid:')
_STATE_RECORD = re.compile(rb'\nState:[ \t]+([A-Z])[^\n]*\nTgid:[ \t]*[0-9]+\n')


def set_subreaper():
    # Also needed by docker-exec test drivers: orphans reparent to the closest
    # subreaper, not necessarily the builder server running as PID 1.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        error = ctypes.get_errno()
        raise OSError(error, 'cannot enable child subreaper')
 
 
def _uid_from_status(raw):
    # /proc task names are untrusted bytes, not Unicode or credential records.
    matches = list(_UID_RECORD.finditer(raw))
    if len(matches) != 1:
        raise RuntimeError('ambiguous process credential record')
    return tuple(int(value) for value in matches[0].groups())
 
 
def _state_from_status(raw):
    matches = list(_STATE_RECORD.finditer(raw))
    if len(matches) != 1:
        raise RuntimeError('ambiguous process state record')
    return matches[0].group(1).decode('ascii')


# A task that exits after readdir is ENOENT on Linux, but a read of its
# /proc/<pid>/{status,stat,statm} can also fail with ESRCH, and gVisor (Cloud
# Run gen1) reports ESRCH from open() once the task inode is gone. Both mean
# the process exited, not that its record is unreadable.
_VANISHED = (FileNotFoundError, ProcessLookupError)


def _exited_since_census(pid, raw):
    """True when an ambiguous status record belongs to a process that exited.

    gVisor reports `Threads: 0` for a task whose thread group exited after the
    census listed it. Accept that only when this read or a fresh one shows the
    process zombie, dead or gone; a live process with a broken record stays
    ambiguous so a forged record still fails closed.
    """
    for attempt in range(2):
        try:
            if _state_from_status(raw) in ('Z', 'X'):
                return True
        except RuntimeError:
            pass
        if attempt:
            return False
        time.sleep(.01)
        try:
            raw = (PROC / str(pid) / 'status').read_bytes()
        except _VANISHED:
            return True


def _survivor_details(pids):
    details = []
    for pid in pids[:8]:
        try:
            raw = (PROC / str(pid) / 'status').read_bytes()
            state = _state_from_status(raw)
            first_line = raw.split(b'\n', 1)[0]
            name = first_line.partition(b'\t')[2][:32]
            name = ''.join(chr(byte) if 32 <= byte < 127 else '?' for byte in name)
            details.append(f'{pid}:{state}:{name}')
        except _VANISHED:
            details.append(f'{pid}:vanished')
        except (OSError, RuntimeError):
            details.append(f'{pid}:unreadable')
    if len(pids) > 8:
        details.append(f'plus-{len(pids) - 8}')
    return ','.join(details)


def _uid_processes():
    found = []
    for entry in PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / 'status').read_bytes()
            uids = _uid_from_status(raw)
            if any(uid in UIDS for uid in uids) and _state_from_status(raw) != 'Z':
                found.append(int(entry.name))
        except _VANISHED:
            continue
    return found


def reap():
    """Kill all untrusted processes; refuse reuse if the result cannot be checked."""
    deadline = time.monotonic() + 5
    empty_scans = 0
    while True:
        while True:
            try:
                child, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if child == 0:
                break
        pids = _uid_processes()
        if not pids:
            empty_scans += 1
            if empty_scans >= 2:
                return
            time.sleep(.02)
            continue
        empty_scans = 0
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if time.monotonic() >= deadline:
            raise RuntimeError('confined processes survived cleanup: ' + _survivor_details(pids))
        time.sleep(.02)


def _phase_tasks(pids):
    total = 0
    for pid in pids:
        try:
            raw = (PROC / str(pid) / 'status').read_bytes()
        except _VANISHED:
            continue
        matches = re.findall(rb'(?m)^Threads:[ \t]*([0-9]+)[ \t]*$', raw)
        if len(matches) != 1 or int(matches[0]) < 1:
            if _exited_since_census(pid, raw):
                continue
            raise RuntimeError('ambiguous process thread count')
        total += int(matches[0])
    return total


def _phase_cpu(pids, previous, ticks):
    # PID start time prevents a recycled PID from inheriting its predecessor's
    # sample. Only positive deltas are charged; short-lived unsampled tasks
    # remain bounded by the independent wall deadline.
    elapsed = 0
    for pid in pids:
        try:
            raw = (PROC / str(pid) / 'stat').read_bytes()
        except _VANISHED:
            continue
        tail = raw.rpartition(b')')[2].split()
        try:
            if len(tail) < 20:
                raise ValueError('short stat')
            used = int(tail[11]) + int(tail[12])
            key = (pid, int(tail[19]))
            if used < 0 or key[1] < 0:
                raise ValueError('negative stat')
        except ValueError as error:
            raise RuntimeError('ambiguous process CPU record') from error
        elapsed += max(0, used - previous.get(key, 0))
        previous[key] = used
    return ticks + elapsed


def _phase_rss(pids):
    total = 0
    page_size = os.sysconf('SC_PAGE_SIZE')
    for pid in pids:
        try:
            fields = (PROC / str(pid) / 'statm').read_bytes().split()
            if len(fields) < 2:
                raise RuntimeError('ambiguous process memory record')
            resident = int(fields[1])
            if resident < 0:
                raise ValueError('negative resident pages')
            total += resident * page_size
        except _VANISHED:
            continue
        except ValueError as error:
            raise RuntimeError('ambiguous process memory record') from error
    return total


def _allocated_bytes(root):
    fs = os.statvfs(root)
    return (fs.f_blocks - fs.f_bfree) * fs.f_frsize


def _scratch_usage(root, pids=()):
    count = total = 0
    scratch_device = root.stat().st_dev
    seen = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        count += len(dirs) + len(files)
        if count > MAX_ENTRIES:
            return total, count
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except FileNotFoundError:
                continue
            key = (info.st_dev, info.st_ino)
            if key not in seen:
                seen.add(key)
                total += info.st_size
            if total > MAX_SCRATCH:
                return total, count
    # Unlinked tmpfs files retain their pages until the last descriptor closes.
    for pid in pids:
        fd_dir = PROC / str(pid) / 'fd'
        try:
            descriptors = list(fd_dir.iterdir())
        except (*_VANISHED, PermissionError):
            continue
        for descriptor in descriptors:
            try:
                info = descriptor.stat()
            except (*_VANISHED, PermissionError):
                continue
            if info.st_dev == scratch_device and info.st_nlink == 0:
                key = (info.st_dev, info.st_ino)
                if key not in seen:
                    seen.add(key)
                    count += 1
                    total += info.st_size
                    if total > MAX_SCRATCH or count > MAX_ENTRIES:
                        return total, count
    return total, count


def _size_exceeded(root, pids=()):
    size, count = _scratch_usage(root, pids)
    return size > MAX_SCRATCH or count > MAX_ENTRIES


def _diagnostic_text(path, limit=512):
    try:
        with open(path, 'rb') as stream:
            data = stream.read(limit + 1)
        text = data[:limit].decode('utf-8', 'replace')
        return ''.join(char if 32 <= ord(char) < 127 else ' ' for char in text)
    except OSError as error:
        return f'unavailable errno={error.errno}'


def runtime_diagnostics():
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = None
    try:
        uname = ' '.join(os.uname())
    except OSError:
        uname = 'unavailable'
    def identity(name):
        return re.sub(r'[^A-Za-z0-9_.-]', '?', os.environ.get(name, '')[:128])
    return {
        'K_SERVICE': identity('K_SERVICE'), 'K_REVISION': identity('K_REVISION'),
        'uname': uname[:512], 'proc_version': _diagnostic_text('/proc/version'),
        'cpu_count': os.cpu_count(), 'affinity_count': affinity,
        'clock_ticks_per_second': os.sysconf('SC_CLK_TCK'),
        'page_bytes': os.sysconf('SC_PAGE_SIZE'),
        'cgroup': _diagnostic_text('/proc/self/cgroup'),
    }


def watcher_snapshot(pids, root):
    tasks = []
    for pid in pids[:128]:
        entry = {'pid': pid}
        try:
            raw = (PROC / str(pid) / 'status').read_bytes()[:16384]
            for key in (b'Name', b'State', b'Threads', b'VmRSS', b'VmSize', b'RssAnon', b'RssShmem'):
                matches = re.findall(rb'(?m)^' + key + rb':[ \t]*([^\n]*)', raw)
                if len(matches) == 1:
                    value = matches[0][:80].decode('utf-8', 'replace')
                    entry[key.decode('ascii')] = ''.join(c if 32 <= ord(c) < 127 else '?' for c in value)
            entry['statm'] = _diagnostic_text(PROC / str(pid) / 'statm', 160)
        except OSError as error:
            entry['error'] = f'errno={error.errno}'
        tasks.append(entry)
    try:
        fs = os.statvfs(root)
        filesystem = {'blocks': fs.f_blocks, 'free': fs.f_bfree, 'available': fs.f_bavail,
                      'block_size': fs.f_frsize, 'files': fs.f_files, 'files_free': fs.f_ffree}
    except OSError as error:
        filesystem = {'error': f'errno={error.errno}'}
    return {
        'pid_count': len(pids), 'tasks': tasks, 'omitted': max(0, len(pids) - len(tasks)),
        'scratch_statvfs': filesystem,
        'loadavg': _diagnostic_text('/proc/loadavg', 128),
        'uptime': _diagnostic_text('/proc/uptime', 128),
        'memory_current': _diagnostic_text('/sys/fs/cgroup/memory.current', 128),
        'memory_max': _diagnostic_text('/sys/fs/cgroup/memory.max', 128),
        'memory_events': _diagnostic_text('/sys/fs/cgroup/memory.events', 512),
        'memory_v1_usage': _diagnostic_text('/sys/fs/cgroup/memory/memory.usage_in_bytes', 128),
        'memory_v1_limit': _diagnostic_text('/sys/fs/cgroup/memory/memory.limit_in_bytes', 128),
    }


def _diagnostic_link(path):
    try:
        value = os.readlink(path)
        return ''.join(c if 32 <= ord(c) < 127 else '?' for c in value[:256])
    except OSError as error:
        return f'unavailable errno={error.errno}'


def _process_diagnostics(pid, thread_budget):
    root = PROC / str(pid)
    entry = {'pid': pid, 'cmdline': _diagnostic_text(root / 'cmdline', 1024),
             'cwd': _diagnostic_link(root / 'cwd'), 'fds': [], 'threads': []}
    try:
        names = sorted((path for path in (root / 'fd').iterdir() if path.name.isdigit()),
                       key=lambda path: int(path.name))
        for fd in names[:64]:
            entry['fds'].append({'fd': int(fd.name), 'target': _diagnostic_link(fd)})
        entry['fds_omitted'] = max(0, len(names) - 64)
    except OSError as error:
        entry['fd_error'] = f'errno={error.errno}'
    try:
        tids = sorted((path for path in (root / 'task').iterdir() if path.name.isdigit()),
                      key=lambda path: int(path.name))
        for thread in tids[:thread_budget]:
            entry['threads'].append({
                'tid': int(thread.name),
                'status': _diagnostic_text(thread / 'status', 2048),
                'wchan': _diagnostic_text(thread / 'wchan', 256),
                'syscall': _diagnostic_text(thread / 'syscall', 512),
                'stat': _diagnostic_text(thread / 'stat', 1024),
            })
        entry['threads_omitted'] = max(0, len(tids) - len(entry['threads']))
    except OSError as error:
        entry['thread_error'] = f'errno={error.errno}'
    return entry


def _cache_diagnostics(root):
    cache = root / 'work' / 'cache'
    found = []
    errors = []
    def onerror(error):
        errors.append(f'errno={error.errno}')
    for directory, dirs, files in os.walk(cache, topdown=True, followlinks=False, onerror=onerror):
        dirs.sort()
        files.sort()
        relative = Path(directory).relative_to(cache)
        if len(relative.parts) >= 4:
            dirs[:] = []
        for name in dirs + files:
            if len(found) >= 128:
                return {'entries': found, 'truncated': True, 'errors': errors[:8]}
            path = Path(directory) / name
            try:
                info = path.lstat()
                safe = ''.join(c if 32 <= ord(c) < 127 else '?' for c in str(path.relative_to(cache))[:256])
                found.append({'name': safe, 'mode': oct(info.st_mode), 'uid': info.st_uid,
                              'gid': info.st_gid, 'bytes': info.st_size, 'mtime_ns': info.st_mtime_ns})
            except OSError as error:
                errors.append(f'errno={error.errno}')
    return {'entries': found, 'truncated': False, 'errors': errors[:8]}


def _due_snapshots(offsets, elapsed):
    due = []
    while offsets and elapsed >= offsets[0]:
        due.append(offsets.pop(0))
    return due


def log_phase_disappearances(case, action, elapsed, pids):
    try:
        event = {'case': case, 'action': action, 'elapsed_seconds': round(elapsed, 3),
                 'pids': sorted(pids)[:32], 'omitted': max(0, len(pids) - 32),
                 'state': 'left confined live scan; exit status unavailable'}
        print('docs-builder-phase-child: ' +
              json.dumps(event, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
    except Exception:
        pass


def log_phase_diagnostics(case, action, stage, elapsed, pids, root, stderr, leader_status):
    """Log bounded, read-only snapshots without consuming the compiler's pipes."""
    try:
        base = watcher_snapshot(pids, root)
        base.update(case=case, action=action, stage=stage, elapsed_seconds=round(elapsed, 3),
                    leader_status=leader_status,
                    stderr_scope='launcher pipes only; compiler-captured child stderr unavailable',
                    stderr_head=stderr[:256].decode('utf-8', 'replace'),
                    stderr_tail=stderr[-2048:].decode('utf-8', 'replace'))
        print('docs-builder-phase-snapshot: ' +
              json.dumps(base, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
        thread_budget = 128
        for pid in pids[:128]:
            details = _process_diagnostics(pid, thread_budget)
            threads = details.pop('threads')
            thread_budget -= len(threads)
            details.update(case=case, action=action, stage=stage, threads_reported=len(threads))
            print('docs-builder-phase-process: ' +
                  json.dumps(details, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
            for thread in threads:
                thread.update(pid=pid, case=case, action=action, stage=stage)
                print('docs-builder-phase-thread: ' +
                      json.dumps(thread, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
        cache = _cache_diagnostics(root)
        cache.update(case=case, action=action, stage=stage)
        print('docs-builder-phase-cache: ' +
              json.dumps(cache, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
    except Exception as error:
        # Instrumentation cannot replace a phase result or weaken cleanup.
        try:
            print(f'docs-builder-phase-snapshot: unavailable error={type(error).__name__}',
                  file=sys.stderr, flush=True)
        except OSError:
            pass


def log_watcher_snapshot(case, watcher, measured, limit, elapsed, pids, root):
    try:
        snapshot = watcher_snapshot(pids, root)
    except Exception as error:
        # Diagnostics must not replace the original budget verdict.
        snapshot = {'pid_count': len(pids), 'snapshot_error': type(error).__name__}
    snapshot.update(case=case, watcher=watcher, measured=measured, limit=limit,
                    elapsed_seconds=round(elapsed, 3))
    expected = ((case == 'process-pressure' and watcher == 'tasks') or
                (case == 'spin' and watcher == 'cpu-probe') or
                (case in ('scratch', 'scratch-unlinked') and watcher.startswith('scratch')) or
                (case == 'memory-aggregate' and watcher == 'rss'))
    prefix = ('docs-builder-budget-test:' if expected else
              'docs-builder-boot-failure:' if case else 'docs-builder-budget:')
    # These records contain only resource counters and bounded process names.
    try:
        print(prefix + ' watcher-snapshot ' +
              json.dumps(snapshot, ensure_ascii=True, separators=(',', ':')), file=sys.stderr, flush=True)
    except OSError:
        pass


def _scratch_exceeded(root, pids, baseline):
    # statvfs includes allocated tmpfs pages retained by unlinked open files,
    # including descriptors hidden by the kernel's ptrace permission check.
    return (_size_exceeded(root, pids) or
            _allocated_bytes(root) - baseline > MAX_SCRATCH)


def _own_tree(root, uid):
    for directory, dirs, files in os.walk(root, followlinks=False):
        os.chown(directory, uid, uid, follow_symlinks=False)
        for name in dirs + files:
            os.chown(os.path.join(directory, name), uid, uid, follow_symlinks=False)


def run_helper(command, env, output_limit):
    """Parse exports as an unprivileged, networkless, resource-limited process."""
    set_subreaper()
    with tempfile.TemporaryDirectory(prefix='lines-', dir=SCRATCH) as tmp:
        root = Path(tmp)
        export = root / 'export.json'
        shutil.copyfile(env['DOCS_EXPORT'], export)
        _own_tree(root, 20001)
        args = ['prlimit', '--cpu=60', f'--as={HELPER_ADDRESS_SPACE}', '--nproc=256',
                f'--fsize={output_limit}', '--nofile=256', '--',
                '/opt/docs/bin/extra-deny', '--', '/opt/docs/bin/no-egress',
                '--user', '20001:20001', '/usr/bin/env',
                f'DOCS_EXPORT={export}', f'DOCS_PACKAGE={env["DOCS_PACKAGE"]}',
                f'DOCS_VERSION={env["DOCS_VERSION"]}', f'DOCS_ALIAS={env["DOCS_ALIAS"]}',
                str(command)]
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = None
            try:
                process = subprocess.Popen(args, env={'PATH': '/usr/bin:/bin', 'HOME': str(root)},
                                           stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                           start_new_session=True)
                try:
                    code = process.wait(timeout=120)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise RuntimeError('import helper timed out') from None
                if stdout.tell() >= output_limit or stderr.tell() >= output_limit:
                    raise RuntimeError('import helper output exceeded limit')
                stdout.seek(0)
                return code, stdout.read(output_limit)
            finally:
                if process is not None and process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                try:
                    reap()
                except (OSError, RuntimeError):
                    global cleanup_failed
                    cleanup_failed = True
                    raise


def cache_mount_diagnostic():
    return ('echo "IYI_DOCS_CACHE_MOUNT_DIAGNOSTIC" >&2; '
            'ls -ld "$IYI_CACHE_DIR" "$IYI_CACHE_DIR"/*/macro_run >&2 2>&1 || :; '
            'findmnt -T "$IYI_CACHE_DIR" -o TARGET,FSTYPE,OPTIONS -n >&2 2>&1 || :; ')


def cache_exec_command():
    return ("sh -c '"
            'target="$IYI_CACHE_DIR/.docs-exec-test"; '
            'if printf "#!/bin/sh\\nexit 0\\n" > "$target" && chmod 700 "$target" && "$target"; '
            'then echo "PROBE cache-exec: OPEN"; '
            'else echo "scratch cache is not executable (possibly noexec)" >&2; exit 1; fi'
            "'")


def probe_finish_script(action, case):
    diagnostic = ''
    if action == 'doc' and case == 'inspect':
        # `iyi doc` truncates the compiler's nested error to its first line.
        diagnostic = ('if [ "$status" -ne 0 ]; then '
                      'echo "IYI_DOCS_PROBE_CHECK_DIAGNOSTIC" >&2; '
                      'iyi check -f json probe.iyi >&2 || :; '
                      + cache_mount_diagnostic() + 'fi; ')
    return diagnostic + 'cat "$HOME/probe-output"; exit "$status"'


def write_probe_source(target, action):
    macro = '{{ run("./docs-builder-helper") }}\n'
    if action == 'doc':
        # `iyi doc` discovers documentable modules before expanding macros.
        # Keep a visible declaration in the source, not only in macro output.
        (target / 'probe.iyi').write_text(
            'module probe\n\n' + macro + '\npub def probe_marker : Int32\n  1\nend\n'
        )
    elif action == 'check':
        (target / 'docs-check.iyi').write_text(macro)
    else:
        raise ValueError('invalid probe action')


def run(image, workspace, action, module='', tag='', alias='', expected='', *, stdout_sink=None, _probe=None):
    global cleanup_failed
    started = time.monotonic()
    captured = {'stdout': bytearray(), 'stderr': bytearray()}
    sizes = {'stdout': 0, 'stderr': 0}
    limits = {'stdout': 64 * 1024 * 1024 if action == 'fetch' else MAX_STDOUT,
              'stderr': MAX_STDERR}
    process = None
    proxy_instance = None
    selector = selectors.DefaultSelector()
    failure = None
    infrastructure = None
    watcher_summary = ''
    active_watcher = 'setup'
    watch_measured = None
    watch_limit = None
    snapshot_logged = False
    last_pids = []
    phase_started = started
    status = 125
    marker = b'IYI_DOCS_FETCH_STARTED\n' if action == 'fetch' else b'IYI_DOCS_COMPILER_STARTED\n'
    try:
        set_subreaper()
        SCRATCH.mkdir(mode=0o711, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='phase-', dir=SCRATCH) as temporary:
            root = Path(temporary)
            work = root / 'work'
            work.mkdir(mode=0o700)
            uid = 20002 if action == 'fetch' else 20001
            # The Docker command owns validation, the shell program and its git policy.
            with (EgressProxy() if action == 'fetch' else nullcontext()) as proxy:
                proxy_instance = proxy
                args = docs_sandbox.command('docker', 'sha256:' + '0' * 64,
                                            workspace, action, 'unused', module, tag,
                                            alias, expected,
                                            egress_dir=Path(proxy.socket_path).parent if proxy else None)
                env = {}
                for i, value in enumerate(args):
                    if value == '--env':
                        key, item = args[i + 1].split('=', 1)
                        env[key] = item
                shell_index = args.index('/bin/sh')
                script = args[shell_index + 3]
                if action == 'fetch':
                    anchor = 'rm -rf /work/source/.git; '
                    if anchor not in script:
                        raise RuntimeError('fetch manifest inspection anchor missing')
                    script = script.replace(anchor,
                        '/usr/bin/python3 /opt/docs/scripts/docs_kind.py /work/source/iyi.mod || exit $?; ' + anchor, 1)
                if action != 'fetch':
                    shutil.copytree(workspace, work, dirs_exist_ok=True, symlinks=True)
                    script = script.replace('cp -RP /input/. /work/ && ', '', 1)
                if _probe is not None:
                    if action not in ('doc', 'check') or _probe not in ('cache-exec', 'inspect', 'plant', 'check', 'flood', 'spin', 'scratch', 'memory-aggregate', 'scratch-unlinked', 'process-pressure'):
                        raise ValueError('invalid internal probe')
                    target = work / ('source' if action == 'doc' else 'consumer')
                    redirect = '' if _probe in ('flood', 'spin', 'scratch', 'memory-aggregate', 'scratch-unlinked', 'process-pressure') else '> \\"$HOME/probe-output\\"'
                    helper = (Path('/opt/docs/fixtures/docs-builder/macro_probe.cr').read_text()
                              .replace('@PROBE_PATH@', '/opt/docs/fixtures/docs-builder/probe.py')
                              .replace('@CASE@', _probe).replace('@REDIRECT@', redirect)
                              .replace('@STATUS_PATH@', str(work / 'home/probe-system-status')))
                    (target / 'docs-builder-helper.cr').write_text(helper)
                    write_probe_source(target, action)
                    if _probe == 'cache-exec':
                        if action != 'doc':
                            raise ValueError('cache exec probe requires doc phase')
                        script = script.replace('iyi doc --json .', cache_exec_command())
                        script = script.replace('exit "$status"',
                                                'if [ "$status" -ne 0 ]; then ' +
                                                cache_mount_diagnostic() + 'fi; exit "$status"')
                    else:
                        if action == 'doc' and _probe not in ('flood', 'spin', 'scratch', 'memory-aggregate', 'scratch-unlinked', 'process-pressure'):
                            script = script.replace('iyi doc --json .', 'iyi doc --json . >/dev/null')
                        if _probe not in ('flood', 'spin', 'scratch', 'memory-aggregate', 'scratch-unlinked', 'process-pressure'):
                            script = script.replace('exit "$status"', probe_finish_script(action, _probe))
                script = script.replace('/work', str(work))
                env = {key: value.replace('/work', str(work)) for key, value in env.items()}
                (work / 'tmp').mkdir(mode=0o700)
                env['TMPDIR'] = str(work / 'tmp')
                if proxy:
                    script = script.replace('/egress/proxy.sock', proxy.socket_path)
                _own_tree(root, uid)
                scratch_baseline = _allocated_bytes(root)
                shell_args = ['/bin/sh', '-eu', '-c', script, *args[shell_index + 4:]]
                if os.environ.get('DOCS_BUILDER_UNSAFE') == '1':
                    launch = ['setpriv', f'--reuid={uid}', f'--regid={uid}', '--clear-groups', '--no-new-privs', *shell_args]
                elif action == 'fetch':
                    launch = ['/opt/docs/bin/extra-deny', '--', 'setpriv', f'--reuid={uid}',
                              f'--regid={uid}', '--clear-groups', '--no-new-privs', *shell_args]
                else:
                    launch = ['/opt/docs/bin/extra-deny', '--', '/opt/docs/bin/no-egress',
                              '--user', f'{uid}:{uid}', *shell_args]
                # prlimit avoids running Python after fork while the proxy thread exists.
                launch = ['prlimit', '--cpu=900', '--as=3221225472', '--nproc=256',
                          '--fsize=67108864', '--nofile=256', '--', *launch]
                try:
                    process = subprocess.Popen(launch, env=env, stdin=subprocess.DEVNULL,
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                               start_new_session=True)
                    phase_started = time.monotonic()
                    deadline = phase_started + TIMEOUTS[action]
                    cpu_samples = {}
                    cpu_ticks = 0
                    spin_cpu_baseline = None
                    snapshot_offsets = [5, 20]
                    previous_pids = set()
                    disappearance_logs = 0
                    for stream in ('stdout', 'stderr'):
                        selector.register(getattr(process, stream), selectors.EVENT_READ, stream)
                    while selector.get_map() or process.poll() is None:
                        remaining = deadline - time.monotonic()
                        elapsed = time.monotonic() - phase_started
                        if remaining <= 0:
                            failure = 'sandbox timed out'
                            active_watcher = 'wall'
                            watch_measured, watch_limit = round(elapsed, 3), TIMEOUTS[action]
                            watcher_summary = f'watcher=wall measured={elapsed:.3f} limit={TIMEOUTS[action]} elapsed={elapsed:.3f}s'
                            break
                        active_watcher = 'uid-census'
                        pids = _uid_processes()
                        last_pids = pids
                        current_pids = set(pids)
                        disappeared = previous_pids - current_pids
                        if disappeared and disappearance_logs < 32:
                            log_phase_disappearances(_probe, action, elapsed, disappeared)
                            disappearance_logs += 1
                        previous_pids = current_pids
                        for offset in _due_snapshots(snapshot_offsets, elapsed):
                            log_phase_diagnostics(_probe, action, f'{offset}s', elapsed, pids, root,
                                                  bytes(captured['stderr']), process.poll())
                        active_watcher = 'tasks'
                        tasks = _phase_tasks(pids)
                        if tasks > MAX_PHASE_TASKS:
                            failure = 'sandbox process budget exceeded'
                            watch_measured, watch_limit = tasks, MAX_PHASE_TASKS
                            watcher_summary = f'watcher=tasks measured={tasks} limit={MAX_PHASE_TASKS} elapsed={elapsed:.3f}s'
                            break
                        active_watcher = 'cpu'
                        cpu_ticks = _phase_cpu(pids, cpu_samples, cpu_ticks)
                        clock_ticks = os.sysconf('SC_CLK_TCK')
                        if _probe == 'spin' and (work / 'home/cpu-started').is_file():
                            if spin_cpu_baseline is None:
                                spin_cpu_baseline = cpu_ticks
                            elif cpu_ticks - spin_cpu_baseline > 2 * clock_ticks:
                                failure = 'sandbox CPU budget exceeded'
                                active_watcher = 'cpu-probe'
                                watch_measured, watch_limit = cpu_ticks - spin_cpu_baseline, 2 * clock_ticks
                                watcher_summary = f'watcher=cpu-probe measured_ticks={cpu_ticks - spin_cpu_baseline} limit_ticks={2 * clock_ticks} clock_ticks_per_second={clock_ticks} elapsed={elapsed:.3f}s'
                                break
                        if cpu_ticks > MAX_PHASE_CPU_SECONDS * clock_ticks:
                            failure = 'sandbox CPU budget exceeded'
                            watch_measured, watch_limit = cpu_ticks, MAX_PHASE_CPU_SECONDS * clock_ticks
                            watcher_summary = f'watcher=cpu measured_ticks={cpu_ticks} limit_ticks={MAX_PHASE_CPU_SECONDS * clock_ticks} clock_ticks_per_second={clock_ticks} elapsed={elapsed:.3f}s'
                            break
                        active_watcher = 'rss'
                        rss = _phase_rss(pids)
                        if rss > MAX_PHASE_RSS:
                            failure = 'sandbox aggregate memory exceeded its limit'
                            watch_measured, watch_limit = rss, MAX_PHASE_RSS
                            watcher_summary = f'watcher=rss measured_bytes={rss} limit_bytes={MAX_PHASE_RSS} elapsed={elapsed:.3f}s'
                            break
                        active_watcher = 'scratch'
                        scratch_bytes, scratch_entries = _scratch_usage(root, pids)
                        allocated = _allocated_bytes(root) - scratch_baseline
                        if (scratch_bytes > MAX_SCRATCH or scratch_entries > MAX_ENTRIES or
                                allocated > MAX_SCRATCH):
                            failure = 'sandbox scratch exceeded its limit'
                            watch_measured = {'logical_bytes': scratch_bytes, 'allocated_delta_bytes': allocated,
                                              'entries': scratch_entries}
                            watch_limit = {'bytes': MAX_SCRATCH, 'entries': MAX_ENTRIES}
                            watcher_summary = (f'watcher=scratch measured_bytes={scratch_bytes} '
                                               f'allocated_delta_bytes={allocated} limit_bytes={MAX_SCRATCH} '
                                               f'entries={scratch_entries} limit_entries={MAX_ENTRIES} elapsed={elapsed:.3f}s')
                            break
                        if not selector.get_map():
                            time.sleep(min(remaining, WATCH_INTERVAL))
                            continue
                        for key, _ in selector.select(min(remaining, WATCH_INTERVAL)):
                            data = os.read(key.fileobj.fileno(), 65536)
                            if not data:
                                selector.unregister(key.fileobj)
                                continue
                            stream = key.data
                            available = max(0, limits[stream] - sizes[stream])
                            sizes[stream] += len(data)
                            if stream == 'stdout' and stdout_sink is not None:
                                stdout_sink.write(data[:available])
                            else:
                                captured[stream].extend(data[:available])
                            if sizes[stream] > limits[stream]:
                                failure = f'sandbox {stream} exceeded its output limit'
                                active_watcher = 'output-' + stream
                                watch_measured, watch_limit = sizes[stream], limits[stream]
                                watcher_summary = f'watcher={active_watcher} measured_bytes={sizes[stream]} limit_bytes={limits[stream]} elapsed={time.monotonic() - phase_started:.3f}s'
                                break
                        if failure:
                            break
                    if failure:
                        elapsed = time.monotonic() - phase_started
                        log_phase_diagnostics(_probe, action, 'kill', elapsed, last_pids, root,
                                              bytes(captured['stderr']), process.poll())
                        log_watcher_snapshot(_probe, active_watcher, watch_measured,
                                             watch_limit, elapsed, last_pids, root)
                        snapshot_logged = True
                    if failure and process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                    status = process.returncode
                    if _probe in ('memory-aggregate', 'scratch-unlinked', 'process-pressure'):
                        try:
                            if (work / 'home/budget-probe-started').read_text() == _probe:
                                captured['stderr'].extend(b'IYI_DOCS_BUDGET_PROBE_STARTED\n')
                        except OSError:
                            pass
                    if _probe == 'spin':
                        try:
                            started = (work / 'home/cpu-started').read_text() == 'started'
                            if started:
                                captured['stderr'].extend(b'IYI_DOCS_CPU_TEST_STARTED\n')
                            system_status = int((work / 'home/probe-system-status').read_text())
                            if started and (system_status == 9 or system_status >> 8 == 137):
                                captured['stderr'].extend(b'IYI_DOCS_CPU_LIMIT_KILLED\n')
                        except (OSError, ValueError):
                            pass
                    if failure:
                        os.set_blocking(process.stderr.fileno(), False)
                        try:
                            captured['stderr'].extend(os.read(process.stderr.fileno(), max(0, MAX_STDERR - len(captured['stderr']))))
                        except BlockingIOError:
                            pass
                    if proxy and (not proxy.healthy or status == 121):
                        infrastructure = 'egress isolation failed'
                    if proxy:
                        kinds = {event['kind'] for event in proxy.log}
                        if 'denied' in kinds or b"transport 'iyi-denied' not allowed" in captured['stderr']:
                            captured['stderr'].extend(b'IYI_DOCS_FETCH_DENIED_ORIGIN\n')
                        if kinds & {'busy', 'budget', 'upstream_error'}:
                            infrastructure = 'egress transport failed'
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    log_phase_diagnostics(_probe, action, 'error', time.monotonic() - phase_started,
                                          last_pids, root, bytes(captured['stderr']) +
                                          f'\nlauncher error: {type(error).__name__}'.encode(),
                                          process.poll() if process is not None else None)
                    watcher_summary = f'watcher={active_watcher} error={type(error).__name__} elapsed={time.monotonic() - phase_started:.3f}s'
                    log_watcher_snapshot(_probe, active_watcher, type(error).__name__,
                                         None, time.monotonic() - phase_started, last_pids, root)
                    snapshot_logged = True
                    raise
                finally:
                    if process is not None and process.poll() is None:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    try:
                        reap()
                    except (OSError, RuntimeError):
                        cleanup_failed = True
                        raise
                    if process is not None:
                        process.stdout.close()
                        process.stderr.close()
                # The proxy's context closes before the scratch directory is removed.
            if marker not in captured['stderr']:
                infrastructure = infrastructure or 'start marker missing'
            if status < 0 and not failure:
                if action in ('doc', 'check') and marker in captured['stderr'] and status in (-signal.SIGKILL, -signal.SIGABRT, -signal.SIGXCPU):
                    captured['stderr'].extend(f'compiler terminated by signal {-status}\n'.encode())
                    status = 1
                else:
                    infrastructure = infrastructure or 'launcher terminated'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        infrastructure = str(error)
        if process is not None and Path(temporary).exists():
            cleanup_failed = True
    finally:
        selector.close()
        phase_timings.append((action, time.monotonic() - started))
        if proxy_instance is not None:
            try:
                live = (Path(proxy_instance.socket_path).exists() or
                        proxy_instance._thread.is_alive() or
                        any(thread.is_alive() for thread in tuple(proxy_instance._threads)))
            except (AttributeError, RuntimeError):
                live = True
            if live:
                cleanup_failed = True
                infrastructure = 'egress proxy cleanup failed'
    stderr = bytes(captured['stderr'])
    if infrastructure:
        if not watcher_summary:
            watcher_summary = f'watcher={active_watcher} error=infrastructure elapsed={time.monotonic() - phase_started:.3f}s'
        if not snapshot_logged:
            log_watcher_snapshot(_probe, active_watcher, 'infrastructure', None,
                                 time.monotonic() - phase_started, last_pids, SCRATCH)
        return 125, bytes(captured['stdout']), stderr + f'docs sandbox: {infrastructure}\n{watcher_summary}\n'.encode()
    if failure:
        return 124, bytes(captured['stdout']), stderr + (watcher_summary + '\n' + failure + '\n').encode()
    return status, bytes(captured['stdout']), stderr
