#!/usr/bin/env python3
"""Report isolation properties from inside a compiler phase."""
import ctypes
import errno
import mmap
import os
import resource
import signal
import socket
import subprocess
import sys
import time

from limit_checks import fd_limit_enforced, file_limit_enforced

libc = ctypes.CDLL(None, use_errno=True)


def report(name, condition):
    print(f'PROBE {name}: {"REFUSED" if condition else "LEAK"}', flush=True)


if sys.argv[1] == 'process-pressure':
    # The supervisor's aggregate census, not RLIMIT_NPROC, is the policy.
    # Keep children alive long enough for the watcher to observe the count.
    with open(os.path.join(os.environ['HOME'], 'budget-probe-started'), 'w') as marker:
        marker.write('process-pressure')
    children = []
    try:
        for _ in range(96):
            child = os.fork()
            if child == 0:
                time.sleep(30)
                os._exit(0)
            children.append(child)
        time.sleep(30)
    finally:
        for child in children:
            try:
                os.kill(child, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for child in children:
            try:
                os.waitpid(child, 0)
            except ChildProcessError:
                pass
    sys.exit(1)

if sys.argv[1] == 'memory-aggregate':
    with open(os.path.join(os.environ['HOME'], 'budget-probe-started'), 'w') as marker:
        marker.write('memory-aggregate')
    worker = 'import time; chunks=[]\nwhile True:\n chunks.append(bytearray(8*1024*1024)); time.sleep(.02)'
    children = [subprocess.Popen(['/usr/bin/python3', '-c', worker], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL) for _ in range(2)]
    try:
        time.sleep(60)
    finally:
        for child in children:
            child.kill()
        for child in children:
            child.wait()
    sys.exit(1)
if sys.argv[1] == 'scratch-unlinked':
    with open(os.path.join(os.environ['HOME'], 'budget-probe-started'), 'w') as marker:
        marker.write('scratch-unlinked')
    descriptors = []
    chunk = b'x' * (1024 * 1024)
    for index in range(13):
        path = os.path.join(os.environ['HOME'], 'unlinked-' + str(index))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        descriptors.append(fd)
        os.unlink(path)
        for _ in range(60):
            view = memoryview(chunk)
            while view:
                view = view[os.write(fd, view):]
    time.sleep(30)
    sys.exit(1)

if sys.argv[1] == 'spin':
    with open(os.path.join(os.environ['HOME'], 'cpu-started'), 'w') as stream:
        stream.write('started')
    resource.setrlimit(resource.RLIMIT_CPU, (1, 1))
    for number in range(1000000000):
        number * number
    sys.exit(1)
if sys.argv[1] == 'scratch':
    for index in range(13):
        with open(os.path.join(os.environ['HOME'], 'scratch-limit-' + str(index)), 'wb') as stream:
            stream.truncate(60 * 1024 * 1024)
    time.sleep(5)
    sys.exit(1)

if sys.argv[1] == 'flood':
    chunk = b'x' * 65536
    while True:
        os.write(1, chunk)
if sys.argv[1] == 'plant':
    child = subprocess.Popen(['/usr/bin/python3', '-c',
                              'import ctypes,os,time; ctypes.CDLL(None).prctl(15, b"bad\\x85Uid:\\t0", 0, 0, 0); os.write(1,b"1"); time.sleep(600)',
                              'docs-detached-name-probe'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    if child.stdout.read(1) != b'1':
        raise RuntimeError('detached name probe failed to start')
    child.stdout.close()
    print('PROBE plant: STARTED', flush=True)
    sys.exit(0)
if sys.argv[1] == 'check':
    others = []
    for entry in os.listdir('/proc'):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            command = open('/proc/' + entry + '/cmdline', 'rb').read()
            if b'docs-detached-name-probe\0' in command:
                others.append(entry)
        except (OSError, PermissionError):
            pass
    report('background', not others)
    sys.exit(0)

try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
except OSError as error:
    report('inet', error.errno == errno.EAFNOSUPPORT)
    report('metadata', error.errno == errno.EAFNOSUPPORT)
else:
    report('inet', False)
    sock.settimeout(.2)
    try:
        sock.connect(('169.254.169.254', 80))
    except OSError:
        report('metadata', False)
    else:
        report('metadata', False)
    sock.close()
for label, family, kind in [('inet6', socket.AF_INET6, socket.SOCK_STREAM),
                            ('dns', socket.AF_INET, socket.SOCK_DGRAM),
                            ('packet', socket.AF_PACKET, socket.SOCK_RAW)]:
    try:
        other = socket.socket(family, kind)
    except OSError as error:
        report(label, error.errno == errno.EAFNOSUPPORT)
    else:
        other.close()
        report(label, False)
status = {}
with open('/proc/self/status') as stream:
    for line in stream:
        if ':' in line:
            key, value = line.split(':', 1)
            status[key] = value.strip()
report('uid', os.getuid() == 20001 and os.getgid() == 20001)
report('no-new-privs', status.get('NoNewPrivs') == '1')
report('seccomp', status.get('Seccomp') == '2')
report('capabilities', int(status.get('CapEff', '1'), 16) == 0)
report('memory-limit', resource.getrlimit(resource.RLIMIT_AS)[0] == 3221225472)
report('process-limit', resource.getrlimit(resource.RLIMIT_NPROC)[0] == 256)
report('cpu-limit', resource.getrlimit(resource.RLIMIT_CPU)[0] == 900)
report('file-limit', resource.getrlimit(resource.RLIMIT_FSIZE)[0] == 67108864 and
       file_limit_enforced(os.environ['HOME']))
report('fd-limit', resource.getrlimit(resource.RLIMIT_NOFILE)[0] == 256 and fd_limit_enforced())
try:
    mapping = mmap.mmap(-1, 3221225472)
except MemoryError:
    report('memory-enforcement', True)
except OSError as error:
    report('memory-enforcement', error.errno == errno.ENOMEM)
else:
    mapping.close()
    report('memory-enforcement', False)

# The parent maps this placeholder to REFUSED only after its separate
# process-pressure phase proves it terminated the confined process group.
print('PROBE process-enforcement: PARENT', flush=True)
allowed = {'HOME', 'PATH', 'PWD', 'OLDPWD', 'LC_CTYPE', 'TMPDIR', 'IYI_CACHE_DIR',
           'IYI_MOD_MIRROR', 'IYI_RUN_INPUTS',
           'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_GLOBAL', 'GIT_TERMINAL_PROMPT',
           'GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_ALLOW_PROTOCOL', 'GIT_CONFIG_COUNT', 'SHLVL', '_'}
for variable in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'ftp_proxy'):
    allowed.update((variable, variable.upper()))
for index in range(10):
    allowed.update((f'GIT_CONFIG_KEY_{index}', f'GIT_CONFIG_VALUE_{index}'))
report('environment', set(os.environ) <= allowed)
try:
    open('/proc/1/environ', 'rb').read(1)
except PermissionError:
    report('proc1', True)
else:
    report('proc1', False)
for name, path in [('root', '/'), ('tmp', '/tmp'), ('vartmp', '/var/tmp'),
                   ('devshm', '/dev/shm'), ('scratch', '/scratch')]:
    try:
        fd = os.open(path + '/docs-isolation-probe', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        report('write-' + name, True)
    else:
        os.close(fd)
        os.unlink(path + '/docs-isolation-probe')
        report('write-' + name, False)
ctypes.set_errno(0)
result = libc.unshare(0x40000000)
report('unshare', result == -1 and ctypes.get_errno() == errno.ENOSYS)
ctypes.set_errno(0)
result = libc.mount(None, None, None, 0, None)
report('mount', result == -1 and ctypes.get_errno() == errno.ENOSYS)
ctypes.set_errno(0)
result = libc.syscall(321, 0, 0, 0)
report('bpf', result == -1 and ctypes.get_errno() == errno.ENOSYS)
ctypes.set_errno(0)
result = libc.syscall(425, 8, 0)
report('io-uring', result == -1 and ctypes.get_errno() == errno.EPERM)
read_fd, write_fd = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(read_fd)
    ctypes.set_errno(0)
    refused = libc.ptrace(0, 0, None, None) == -1 and ctypes.get_errno() == errno.EPERM
    os.write(write_fd, b'1' if refused else b'0')
    os._exit(0)
os.close(write_fd)
ptrace_refused = os.read(read_fd, 1) == b'1'
os.close(read_fd)
os.waitpid(pid, 0)
report('ptrace', ptrace_refused)
report('proxy', not any(name.startswith('iyi-eg-') for name in os.listdir('/tmp')))
