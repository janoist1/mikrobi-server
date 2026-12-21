"""Allowlisted process output: one JSON object per line on stdout."""

from json import dumps
from logging import Handler, LogRecord, basicConfig


def report(event: str, **fields: str | int) -> None:
    """Pass only state names, counts and type names. Exception text can quote payloads."""
    try:
        print(dumps({"event": event, **fields}), flush=True)
    except OSError:
        return  # A closed log pipe must not change how the process shuts down.


class LibraryLogs(Handler):
    """Reports where a library warning came from and drops its text."""

    def emit(self, record: LogRecord) -> None:
        error = record.exc_info[0] if record.exc_info else None
        report(
            "library_log",
            logger=record.name,
            level=record.levelname,
            error=error.__name__ if error else "none",
        )


def redact_library_logs() -> None:
    basicConfig(handlers=[LibraryLogs()], force=True)
