"""Shared file checks for private storage, manager locks and downloads."""

import os
import stat
from contextlib import contextmanager
from pathlib import Path


def is_link(path):
    if os.name != "nt":
        return path.is_symlink()
    from ._windows import is_reparse_point

    return is_reparse_point(path)


def check_root(path):
    if os.name == "nt":
        absolute = Path(os.path.abspath(path))
        if any(is_link(p) for p in (*reversed(absolute.parents), absolute)):
            raise ValueError("Unsafe storage directory")


@contextmanager
def private_directory(path):
    check_root(path)
    if is_link(path):
        raise RuntimeError("Unsafe storage")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "nt":
        from ._windows import pin_directory

        with pin_directory(path, private=True):
            yield
    else:
        yield


def check_credentials_fd(fd):
    if os.name == "nt":
        import msvcrt

        from ._windows import require_private

        require_private(msvcrt.get_osfhandle(fd))


def regular_file(root, name, *, lock=False):
    """Open a single validated basename under a pinned directory."""
    if os.name == "nt":
        from ._windows import open_file

        reserved = (
            os.path.isreserved(name)
            if hasattr(os.path, "isreserved")
            else Path(name).is_reserved() or name.endswith((" ", "."))
        )
        if reserved:
            raise PermissionError("Unsafe file name")
        fd = open_file(Path(root) / name, lock=lock)
    else:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            flags = os.O_RDWR | os.O_CREAT if lock else os.O_RDONLY
            fd = os.open(
                name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory
            )
        finally:
            os.close(directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("Unsafe file")
        return os.fdopen(fd, "r+b" if lock else "rb")
    except BaseException:
        os.close(fd)
        raise
