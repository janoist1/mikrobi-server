"""Entry point: python -m mikrobi.runtime [config.json]"""

from asyncio import run
from faulthandler import dump_traceback_later
from sys import argv

from mikrobi.runtime.config import ConfigError, RuntimeConfig, load
from mikrobi.runtime.diagnostics import (
    STDERR,
    contain_output,
    error_name,
    report,
    report_failures,
)
from mikrobi.runtime.service import EXIT_CONFIG, EXIT_FAILED, Service
from mikrobi.runtime.signals import StopRelay


def arm_hard_exit(seconds: float) -> None:
    """Make the process exit with status 1 after the given seconds.

    The timer is a C thread. It works while Python is blocked, during interpreter shutdown
    and as PID 1, where the kernel ignores a default SIGALRM. It writes a traceback first,
    which a full pipe would block. contain_output() has pointed stderr at /dev/null.
    """
    dump_traceback_later(seconds, file=STDERR, exit=True)


async def serve(config: RuntimeConfig, relay: StopRelay) -> int:
    service = Service(config, relay.pending)
    relay.connect(service.request_stop)
    return await service.run()


def main(args: list[str]) -> int:
    contain_output()
    report_failures()
    relay = StopRelay(arm_hard_exit, RuntimeConfig().hard_exit_seconds)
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
