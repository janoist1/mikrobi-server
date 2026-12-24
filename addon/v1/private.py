"""The one way to read a file of the owner: this user's own, mode 0600, no link and not too large."""

from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, close, fstat, geteuid
from os import open as os_open
from pathlib import Path
from stat import S_ISREG


class PrivateFileError(Exception):
    """FILE, UNSAFE or SIZE. It never quotes and never names the folder."""


def read_private(path: Path, limit: int) -> bytes:
    """FileNotFoundError with the bare name if there is none."""
    try:
        descriptor = os_open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    except FileNotFoundError:
        raise FileNotFoundError(path.name) from None
    except OSError:
        raise PrivateFileError("FILE") from None
    info = fstat(descriptor)
    if not S_ISREG(info.st_mode) or info.st_uid != geteuid() or info.st_mode & 0o7777 != 0o600:
        close(descriptor)  # open() refuses a folder with an error of its own.
        raise PrivateFileError("UNSAFE")
    with open(descriptor, "rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise PrivateFileError("SIZE")
    return raw
