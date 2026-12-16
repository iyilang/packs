#!/usr/bin/env python3
"""Inspect a checked-out manifest before invoking the pinned dependency resolver."""
import os
import stat
import sys
from pathlib import Path

MAX_MANIFEST = 64 * 1024


def kind(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_MANIFEST:
            raise ValueError('manifest is not a bounded regular file')
        with os.fdopen(fd, 'rb') as stream:
            fd = -1
            data = stream.read(MAX_MANIFEST + 1)
        if len(data) > MAX_MANIFEST:
            raise ValueError('manifest is too large')
        declared = None
        saw_module = saw_require = False
        for raw in data.decode('utf-8').splitlines():
            line = raw.split('#', 1)[0].strip()
            if not line:
                continue
            words = line.split()
            if words[0] == 'module':
                saw_module = True
            elif words[0] == 'require':
                saw_require = True
            elif words[0] == 'kind':
                if (len(words) != 2 or words[1] not in ('package', 'application') or
                        declared is not None or not saw_module or saw_require):
                    raise ValueError('invalid kind directive')
                declared = words[1]
        return declared or 'package', declared is not None
    finally:
        if fd >= 0:
            os.close(fd)


def main():
    try:
        value, explicit = kind(Path(sys.argv[1]))
    except (OSError, ValueError, UnicodeError):
        print('IYI_DOCS_INVALID_MANIFEST', file=sys.stderr)
        return 50
    if value == 'application':
        print('IYI_DOCS_APPLICATION', file=sys.stderr)
        return 48
    if explicit:
        print('IYI_DOCS_KIND_UNSUPPORTED', file=sys.stderr)
        return 49
    return 0


if __name__ == '__main__':
    sys.exit(main())
