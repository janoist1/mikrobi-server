"""One private v1 server for sim robots: python -m addon.v1 [options]

    --port 0            a free port of 127.0.0.1
    --host 127.0.0.1    the name that robots use, or localhost
    --providers doubles the provider set, or package.module:name (providers.py)
    --households 2 --devices 1
    --data <folder>     keep what was said there (memory.py). Without it nothing is kept
                        its persona.txt replaces the built-in persona (persona.py)
                        its home.toml allows devices in Home Assistant (homes.py)

Everything else it needs is made at the start in a new private directory and deleted at the end:
secrets, key and certificate. It reads no other configuration and no household. Of the environment it
uses only PATH, to find openssl, and MIKROBI_LANGUAGE (mikrobi/language). A provider set of its own may read more (tools/talk/live.py).

stdout has one JSON object per line. The first one is `ready`, and robots may connect then:

    {"event":"ready","port":51234,"authority":"127.0.0.1:51234","ca":"<root>/ca.crt",
     "credentials":"<root>","robots":"h1d1 h2d1","providers":"doubles","contract":"v1.0",
     "schema":"<sha256>","vectors":"<sha256>"}

A robot connects to `authority` with the trusted certificate `ca` and the secret in the file
`credentials`/`<robot>`. Any other line is a diagnostic with another `event`.

It ends on SIGTERM, on SIGINT and when its stdin closes, so it cannot outlive the test that
started it. Keep stdin open for as long as it is needed. Each robot gets goodbye(shutdown).
Exit status: 0 after an orderly end, 1 after a failure, 2 for wrong options.
"""

import ssl
import sys
from argparse import ArgumentParser, Namespace
from asyncio import Event, get_running_loop, run
from collections.abc import Callable
from contextlib import suppress
from os import defpath, environ, read
from pathlib import Path
from subprocess import DEVNULL
from subprocess import run as run_process
from tempfile import TemporaryDirectory
from threading import Thread
from typing import NoReturn

from addon.v1.house import House
from addon.v1.listener import CLOSE_S, DRAIN_S, LOOPBACK, listening
from addon.v1.providers import find
from mikrobi.adapters.v1.hello.negotiation import SCHEMA_DIGEST, VECTOR_DIGEST
from mikrobi.runtime.__main__ import arm_hard_exit
from mikrobi.runtime.diagnostics import contain_output, error_name, report, report_failures
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG, EXIT_FAILED
from mikrobi.runtime.signals import StopRelay

HARD_EXIT_S = DRAIN_S + 2 * CLOSE_S + 2
STDIN = 0
WATCH = "stdin-watch"


class Options(ArgumentParser):
    def error(self, message: str) -> NoReturn:
        """argparse quotes the wrong value, and this output is public in CI."""
        raise ValueError


def options(args: list[str]) -> Namespace:
    parser = Options(prog="addon.v1", add_help=False)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--host", choices=(LOOPBACK, "localhost"), default=LOOPBACK)
    parser.add_argument("--providers", default="doubles")
    parser.add_argument("--households", type=int, default=2)
    parser.add_argument("--devices", type=int, default=1)
    parser.add_argument("--data", type=Path)
    chosen = parser.parse_args(args)
    if not 0 <= chosen.port <= 65535:
        raise ValueError
    chosen.open = find(chosen.providers)
    return chosen


def certify(root: Path) -> None:
    """A one-day identity that is its own authority. Nobody else can ever be trusted by it."""
    command = "openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=mikrobi-sim".split()
    names = "subjectAltName=IP:127.0.0.1,DNS:localhost"
    command += ["-addext", names, "-keyout", "server.key", "-out", "ca.crt"]
    # A provider set may have its keys in the environment. They are none of openssl's business.
    run_process(
        command,
        cwd=root,
        env={"PATH": environ.get("PATH", defpath)},
        stdin=DEVNULL,
        stdout=DEVNULL,
        stderr=DEVNULL,
        check=True,
        timeout=15,
    )
    (root / "server.key").chmod(0o600)


def server_tls(root: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(root / "ca.crt", root / "server.key")
    return context


def watch_stdin(closed: Callable[[], None]) -> None:
    """A thread, because the loop cannot wait for a file, a terminal or /dev/null everywhere."""

    def wait() -> None:
        try:
            while read(STDIN, 4096):
                pass
        except OSError:
            pass  # It was closed from the beginning.
        closed()

    Thread(target=wait, name=WATCH, daemon=True).start()


async def serve(chosen: Namespace, root: Path, relay: StopRelay) -> None:
    loop, stop = get_running_loop(), Event()
    house = House(chosen.households, chosen.devices)
    house.write(root)

    def closed() -> None:
        arm_hard_exit(HARD_EXIT_S)
        with suppress(RuntimeError):  # The loop has ended already.
            loop.call_soon_threadsafe(stop.set)

    relay.connect(lambda _: stop.set())
    watch_stdin(closed)
    async with listening(
        house,
        server_tls(root),
        chosen.open,
        host=chosen.host,
        port=chosen.port,
        data=chosen.data,
        home=chosen.data,
    ) as listener:
        report(
            "ready",
            port=listener.port,
            authority=listener.authority,
            ca=str(root / "ca.crt"),
            credentials=str(root),
            robots=" ".join(robot.name for robot in house.robots),
            providers=chosen.providers,
            contract="v1.0",
            schema=SCHEMA_DIGEST,
            vectors=VECTOR_DIGEST,
        )
        await stop.wait()
    report("stopped", failures=listener.failures)


def main(args: list[str]) -> int:
    contain_output()
    report_failures()
    relay = StopRelay(arm_hard_exit, HARD_EXIT_S)
    relay.install()
    try:
        chosen = options(args)
        House(chosen.households, chosen.devices)
    except ValueError:
        report("options_rejected")
        return EXIT_CONFIG
    try:
        # mkdtemp gives a new directory with mode 0700.
        with TemporaryDirectory(prefix="mikrobi-v1-") as root:
            certify(Path(root))
            run(serve(chosen, Path(root), relay))
        return EXIT_CLEAN
    except BaseException as error:  # Python would print the text of anything that escapes.
        report("failed", error=error_name(type(error)))
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
