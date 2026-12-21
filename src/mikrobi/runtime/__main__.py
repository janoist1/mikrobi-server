"""Entry point: python -m mikrobi.runtime [config.json]"""

from asyncio import run
from collections.abc import Callable
from faulthandler import dump_traceback_later
from os import O_WRONLY
from os import open as open_descriptor
from sys import argv

from mikrobi.runtime.config import ConfigError, RuntimeConfig, load
from mikrobi.runtime.diagnostics import error_name, redact_library_output, report
from mikrobi.runtime.service import EXIT_CONFIG, EXIT_FAILED, Service
from mikrobi.runtime.signals import StopRelay


def hard_exit(null: int) -> Callable[[float], None]:
    """Return a function that makes the process exit with status 1 after the given seconds.

    The timer is a C thread. It works while Python is blocked, during interpreter shutdown
    and as PID 1, where the kernel ignores a default SIGALRM. It writes a traceback first.
    That goes to `null`, an open /dev/null, because a full stderr pipe would block the exit.
    """
    return lambda seconds: dump_traceback_later(seconds, file=null, exit=True)


async def serve(config: RuntimeConfig, relay: StopRelay) -> int:
    service = Service(config, relay.pending)
    relay.connect(service.request_stop)
    return await service.run()


def main(args: list[str]) -> int:
    redact_library_output()
    null = open_descriptor("/dev/null", O_WRONLY)  # Stays open, as the timer may fire last.
    relay = StopRelay(hard_exit(null), RuntimeConfig().hard_exit_seconds)
    relay.install()
    try:
        if len(args) > 1:
            raise ConfigError("expected at most one config path")
        config = load(args[0]) if args else RuntimeConfig()
        relay.hard_exit_seconds = config.hard_exit_seconds
        return run(serve(config, relay))
    except ConfigError as error:
        report("config_rejected", reason=str(error))
        return EXIT_CONFIG
    except BaseException as error:  # Python would print the text of anything that escapes.
        report("failed", error=error_name(type(error)))
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main(argv[1:]))
