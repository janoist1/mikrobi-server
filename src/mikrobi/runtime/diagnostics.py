"""Allowlisted process output: one JSON object per line on stdout."""

import logging
import sys
import threading
from json import dumps
from os import write

STDOUT = 1
# Loggers can be named at run time, so an unknown name is reported as "other".
KNOWN_LOGGERS = frozenset(
    "asyncio aiohttp.access aiohttp.client aiohttp.internal aiohttp.server aiohttp.web py.warnings".split()
)


def report(event: str, **fields: str | int) -> None:
    """Pass only state names, counts and type names. Exception text can quote payloads.

    Unbuffered, because Python flushes a buffered stream again at exit and turns a closed
    log pipe into exit status 120.
    """
    try:
        write(STDOUT, (dumps({"event": event, **fields}) + "\n").encode())
    except OSError:
        return  # A closed log pipe must not change how the process shuts down.


def error_name(error: type[BaseException]) -> str:
    """The name of a built-in exception or of one that a mikrobi module defines, else "other".

    An exception class can be created and named at run time. Such a class is not the one that
    its module holds under that name.
    """
    module = error.__module__
    fixed = module == "builtins" or module.startswith("mikrobi.")
    holder = sys.modules.get(module) if fixed else None
    return error.__name__ if getattr(holder, error.__name__, None) is error else "other"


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


def redact_library_output() -> None:
    """Replace every place where Python itself would print a message or a traceback."""
    handler = LibraryLogs()
    logging.basicConfig(handlers=[handler], force=True)
    logging.lastResort = handler  # For a logger that neither propagates nor has a handler.
    logging.captureWarnings(True)
    sys.unraisablehook = report_uncaught
    threading.excepthook = report_uncaught
