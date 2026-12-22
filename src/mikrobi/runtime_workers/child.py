"""One-shot worker entry point. Only the parent supplies the reviewed entry point."""

import sys
from importlib import import_module
from os import close, dup, dup2, write


def main() -> None:
    # Reserve the pipe for status bytes alone, including during native imports.
    ready = dup(1)
    dup2(2, 1)
    _, module, name = sys.argv
    work = vars(import_module(module))[name]
    try:
        write(ready, b"R")
        if sys.stdin.buffer.read(1) != b"G":
            raise SystemExit(1)
        write(ready, b"S")
        work()
        write(ready, b"D")
    finally:
        close(ready)


if __name__ == "__main__":
    main()
