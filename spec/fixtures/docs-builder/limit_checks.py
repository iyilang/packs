"""Exercise individual file-size and descriptor limits in throwaway children."""
import errno
import os
import resource
import signal


def _child_result(check):
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        try:
            result = check()
        except BaseException:
            result = False
        try:
            os.write(write_fd, b'1' if result else b'0')
        finally:
            os._exit(0)
    os.close(write_fd)
    try:
        result = os.read(read_fd, 1) == b'1'
        _, status = os.waitpid(pid, 0)
        return result and os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    finally:
        os.close(read_fd)


def file_limit_enforced(home):
    def check():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
        path = os.path.join(home, '.docs-file-limit-test')
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            try:
                os.write(fd, b'x' * 8192)
                os.write(fd, b'x')
            except OSError as error:
                return error.errno == errno.EFBIG and os.fstat(fd).st_size <= 4096
            return False
        finally:
            os.close(fd)
            os.unlink(path)
    return _child_result(check)


def fd_limit_enforced():
    def check():
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
        opened = []
        try:
            for _ in range(64):
                try:
                    opened.append(os.open('/dev/null', os.O_RDONLY))
                except OSError as error:
                    return bool(opened) and error.errno == errno.EMFILE
            return False
        finally:
            for fd in opened:
                os.close(fd)
    return _child_result(check)
