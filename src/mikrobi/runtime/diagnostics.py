"""Allowlisted process output: one JSON object per line, on the stdout the process began with."""

import logging
import sys
import threading
from json import dumps
from os import O_WRONLY, close, dup, dup2, write
from os import open as open_descriptor
from time import monotonic

from mikrobi.runtime.config import ConfigError
from mikrobi.runtime.lifecycle import AdmissionClosed, InvalidTransition

STDOUT, STDERR = 1, 2
# Loggers can be named at run time, so an unknown name is reported as "other".
KNOWN_LOGGERS = frozenset(
    "asyncio aiohttp.access aiohttp.client aiohttp.internal aiohttp.server aiohttp.web".split()
)
# Exception classes can be created, named and renamed at run time. Only these classes are named.
ERROR_NAMES: dict[type[BaseException], str] = {
    error: error.__name__
    for error in (
        *(AdmissionClosed, ConfigError, InvalidTransition),
        *(ArithmeticError, AssertionError, AttributeError, BrokenPipeError, ConnectionError),
        *(ConnectionRefusedError, ConnectionResetError, EOFError, ExceptionGroup, ImportError),
        *(FileNotFoundError, IndexError, KeyboardInterrupt, KeyError, LookupError, MemoryError),
        *(NotImplementedError, OSError, PermissionError, RecursionError, RuntimeError),
        *(SystemError, SystemExit, TimeoutError, TypeError, UnicodeError, ValueError),
    )
}

_output = STDOUT
tally: dict[str, tuple[int, float]] = {}
"""How often each event was reported, and when last on the monotonic clock."""


def contain_output() -> None:
    """Keep stdout for report() alone and discard everything else that is printed.

    Native libraries, handlers of other loggers and the interpreter while it shuts down write
    to descriptors 1 and 2, where no Python hook sees their text. Native abort messages are lost.
    """
    global _output
    null = open_descriptor("/dev/null", O_WRONLY)
    while null <= STDERR:  # The parent closed a standard descriptor. Fill the gap and go on.
        null = dup(null)
    if _output == STDOUT:
        _output = dup(STDOUT)
    dup2(null, STDOUT)
    dup2(null, STDERR)
    close(null)


def report(event: str, **fields: str | int) -> None:
    """Pass only state names, counts and type names. Exception text can quote payloads."""
    count, _ = tally.get(event, (0, 0.0))
    tally[event] = count + 1, monotonic()
    try:
        write(_output, (dumps({"event": event, **fields}) + "\n").encode())
    except OSError:
        return  # A closed log pipe must not change how the process shuts down.


def error_name(error: type[BaseException]) -> str:
    return ERROR_NAMES.get(error, "other")


class LibraryLogs(logging.Handler):
    """Reports where a library warning came from and drops its text."""

    def emit(self, record: logging.LogRecord) -> None:
        error = record.exc_info[0] if record.exc_info else None
        report(
            "library_log",
            logger=record.name if record.name in KNOWN_LOGGERS else "other",
            level=record.levelno,
            error=error_name(error) if error else "none",
        )


def report_uncaught(details: "sys.UnraisableHookArgs | threading.ExceptHookArgs") -> None:
    report("uncaught", error=error_name(details.exc_type))


def report_failures() -> None:
    """Record what contain_output() would otherwise discard without a trace."""
    logging.basicConfig(handlers=[LibraryLogs()], force=True)
    sys.excepthook = lambda kind, _error, _trace: report("uncaught", error=error_name(kind))
    sys.unraisablehook = report_uncaught
    threading.excepthook = report_uncaught
