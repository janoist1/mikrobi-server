"""One-shot worker entry point. Only the parent supplies the reviewed entry points."""

import socket
import sys
from importlib import import_module
from os import close, dup, dup2, write


def adopt(number: bytes) -> socket.socket:
    link = socket.socket(fileno=int.from_bytes(number, "big"))
    link.set_inheritable(False)
    return link


def main() -> None:
    # Reserve the pipe for status bytes alone, including during native imports.
    ready = dup(1)
    dup2(2, 1)
    _, module, name, warm, kind = sys.argv
    commands = sys.stdin.buffer
    link = adopt(commands.read(4)) if kind == "link" else None
    entries = vars(import_module(module))
    work = entries[name]
    try:
        if warm:
            entries[warm]()
        write(ready, b"R")
        if commands.read(1) != b"G":
            raise SystemExit(1)
        write(ready, b"S")
        if link is None:
            work()
        else:
            with link:
                work(link)
        write(ready, b"D")
    finally:
        if link is not None:
            link.close()
        close(ready)


if __name__ == "__main__":
    main()
