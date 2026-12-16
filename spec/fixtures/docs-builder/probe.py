#!/usr/bin/env python3
"""Report isolation properties from inside a compiler phase."""
import ctypes
import errno
import os
import socket
import subprocess
import sys

libc = ctypes.CDLL(None, use_errno=True)


def report(name, condition):
    print(f'PROBE {name}: {"REFUSED" if condition else "LEAK"}', flush=True)


if sys.argv[1] == 'flood':
    chunk = b'x' * 65536
    while True:
        os.write(1, chunk)
if sys.argv[1] == 'plant':
    subprocess.Popen(['/bin/sleep', '600'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    print('PROBE plant: STARTED', flush=True)
    sys.exit(0)
if sys.argv[1] == 'check':
    others = []
    for entry in os.listdir('/proc'):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            command = open('/proc/' + entry + '/cmdline', 'rb').read()
            if command.startswith(b'/bin/sleep\0' + b'600\0'):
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
allowed = {'HOME', 'PATH', 'PWD', 'LC_CTYPE', 'IYI_CACHE_DIR', 'IYI_MOD_MIRROR',
           'GIT_CONFIG_NOSYSTEM', 'GIT_CONFIG_GLOBAL', 'GIT_TERMINAL_PROMPT',
           'GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_ALLOW_PROTOCOL', 'GIT_CONFIG_COUNT'}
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
result = libc.ptrace(16, 1, None, None)
report('ptrace', result == -1)
report('proxy', not any(name.startswith('iyi-eg-') for name in os.listdir('/tmp')))
