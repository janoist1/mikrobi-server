"""Allowlisted process output: one JSON object per line on stdout."""

from json import dumps
from logging import Handler, LogRecord, basicConfig
from os import write

STDOUT = 1
# Loggers can be named at run time, so an unknown name is reported as "other".
KNOWN_LOGGERS = frozenset(
    "asyncio aiohttp.access aiohttp.client aiohttp.internal aiohttp.server aiohttp.web".split()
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


class LibraryLogs(Handler):
    """Reports where a library warning came from and drops its text."""

    def emit(self, record: LogRecord) -> None:
        error = record.exc_info[0] if record.exc_info else None
        report(
            "library_log",
            logger=record.name if record.name in KNOWN_LOGGERS else "other",
            level=record.levelno,
            error=error.__name__ if error else "none",
        )


def redact_library_logs() -> None:
    basicConfig(handlers=[LibraryLogs()], force=True)
