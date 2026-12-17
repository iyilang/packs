#!/usr/bin/env python3
"""Run a docs build phase under the hosted builder's Linux confinement."""
import ctypes
import os
import re
import selectors
import shutil
import signal
import subprocess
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
MAX_PHASE_RSS = 1024 * 1024 * 1024
MAX_PHASE_TASKS = 64
MAX_PHASE_CPU_SECONDS = 300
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
        except FileNotFoundError:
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
        except FileNotFoundError:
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
        except FileNotFoundError:
            continue
        matches = re.findall(rb'(?m)^Threads:[ \t]*([0-9]+)[ \t]*$', raw)
        if len(matches) != 1 or int(matches[0]) < 1:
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
        except FileNotFoundError:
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
            total += int(fields[1]) * page_size
        except FileNotFoundError:
            continue
        except ValueError as error:
            raise RuntimeError('ambiguous process memory record') from error
    return total


def _allocated_bytes(root):
    fs = os.statvfs(root)
    return (fs.f_blocks - fs.f_bfree) * fs.f_frsize


def _size_exceeded(root, pids=()):
    count = total = 0
    scratch_device = root.stat().st_dev
    seen = set()
    for directory, dirs, files in os.walk(root, followlinks=False):
        count += len(dirs) + len(files)
        if count > MAX_ENTRIES:
            return True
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
                return True
    # Unlinked tmpfs files retain their pages until the last descriptor closes.
    for pid in pids:
        fd_dir = PROC / str(pid) / 'fd'
        try:
            descriptors = list(fd_dir.iterdir())
        except (FileNotFoundError, PermissionError):
            continue
        for descriptor in descriptors:
            try:
                info = descriptor.stat()
            except (FileNotFoundError, PermissionError):
                continue
            if info.st_dev == scratch_device and info.st_nlink == 0:
                key = (info.st_dev, info.st_ino)
                if key not in seen:
                    seen.add(key)
                    count += 1
                    total += info.st_size
                    if total > MAX_SCRATCH or count > MAX_ENTRIES:
                        return True
    return False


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
        args = ['prlimit', '--cpu=60', '--as=536870912', '--nproc=256',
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
                    deadline = time.monotonic() + TIMEOUTS[action]
                    cpu_samples = {}
                    cpu_ticks = 0
                    spin_cpu_baseline = None
                    for stream in ('stdout', 'stderr'):
                        selector.register(getattr(process, stream), selectors.EVENT_READ, stream)
                    while selector.get_map() or process.poll() is None:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            failure = 'sandbox timed out'
                            break
                        pids = _uid_processes()
                        if _phase_tasks(pids) > MAX_PHASE_TASKS:
                            failure = 'sandbox process budget exceeded'
                            break
                        cpu_ticks = _phase_cpu(pids, cpu_samples, cpu_ticks)
                        clock_ticks = os.sysconf('SC_CLK_TCK')
                        if _probe == 'spin' and (work / 'home/cpu-started').is_file():
                            if spin_cpu_baseline is None:
                                spin_cpu_baseline = cpu_ticks
                            elif cpu_ticks - spin_cpu_baseline > 2 * clock_ticks:
                                failure = 'sandbox CPU budget exceeded'
                                break
                        if cpu_ticks > MAX_PHASE_CPU_SECONDS * clock_ticks:
                            failure = 'sandbox CPU budget exceeded'
                            break
                        if _phase_rss(pids) > MAX_PHASE_RSS:
                            failure = 'sandbox aggregate memory exceeded its limit'
                            break
                        if _scratch_exceeded(root, pids, scratch_baseline):
                            failure = 'sandbox scratch exceeded its limit'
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
                                break
                        if failure:
                            break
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
        return 125, bytes(captured['stdout']), stderr + f'docs sandbox: {infrastructure}\n'.encode()
    if failure:
        return 124, bytes(captured['stdout']), stderr + (failure + '\n').encode()
    return status, bytes(captured['stdout']), stderr
