"""Entry point: python -m mikrobi.runtime [config.json]"""

from asyncio import run
from faulthandler import dump_traceback_later
from sys import argv

from mikrobi.runtime.config import ConfigError, RuntimeConfig, load
from mikrobi.runtime.diagnostics import redact_library_logs, report
from mikrobi.runtime.service import EXIT_CONFIG, Service
from mikrobi.runtime.signals import StopRelay


def arm_hard_exit(seconds: float) -> None:
    """Exit with status 1 after `seconds`, printing only file, line and function names.

    The timer is a C thread. It works while Python is blocked, during interpreter shutdown
    and as PID 1, where the kernel ignores a default SIGALRM.
    """
    dump_traceback_later(seconds, exit=True)


async def serve(config: RuntimeConfig, relay: StopRelay) -> int:
    service = Service(config)
    relay.connect(service.request_stop)
    return await service.run()


def main(args: list[str]) -> int:
    relay = StopRelay(arm_hard_exit, RuntimeConfig().hard_exit_seconds)
    relay.install()
    redact_library_logs()
    try:
        if len(args) > 1:
            raise ConfigError("expected at most one config path")
        config = load(args[0]) if args else RuntimeConfig()
    except ConfigError as error:
        report("config_rejected", reason=str(error))
        return EXIT_CONFIG
    relay.hard_exit_seconds = config.hard_exit_seconds
    return run(serve(config, relay))


if __name__ == "__main__":
    raise SystemExit(main(argv[1:]))
