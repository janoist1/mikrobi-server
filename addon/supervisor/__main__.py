"""The server as a Home Assistant add-on: python -m addon.supervisor

One T25S of household h1, as tools/talk/home_server.py, but for all day: no typed yes, no end
after some minutes, no launcher. In place of the limits of one run it has those of a day
(spend.py). prepare.py reads the options and files, status.py is behind the ingress.

What is wrong with them is told in Hungarian before the start, exit status 2. From then on stdout
has the events of home_server.py, one JSON object per line, numbers and fixed words only. SIGTERM
drains: the robot gets goodbye(shutdown), the memory and the spend are written.
"""

import os
from asyncio import Event, get_running_loop, run, wait
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from addon.supervisor.prepare import Prepared, SetupError, prepare, shown
from addon.supervisor.spend import Day, Notes, opened_day
from addon.supervisor.status import EVERYWHERE, SUPERVISOR, State, showing
from addon.supervisor.status import PORT as STATUS_PORT
from addon.v1.__main__ import HARD_EXIT_S
from addon.v1.house import House
from addon.v1.listener import listening, utc_ms
from addon.v1.providers import Chosen, Open, doubles
from mikrobi.identity.principals import Board
from mikrobi.runtime.__main__ import arm_hard_exit
from mikrobi.runtime.diagnostics import contain_output, error_name, report, report_failures
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG, EXIT_FAILED
from mikrobi.runtime.signals import StopRelay
from mikrobi.sessions.core.ports import Clock
from tools.talk import live
from tools.talk.folder import FolderError
from tools.talk.home_server import Watch

SPEND = "spend.json"
YEARS = 3_650  # Days that the robot's token holds. The one-day house of a test locks it out.


@dataclass(frozen=True, slots=True)
class Place:
    """Where the Supervisor puts things. Tests use a folder and loopback."""

    data: Path = Path("/data")
    config: Path = Path("/config")
    address: str = EVERYWHERE  # Of the container. Which ports the host opens is in config.yaml.
    status_port: int = STATUS_PORT
    peer: str = SUPERVISOR
    loopback: bool = False


def daily(settings: live.Settings, day: Day) -> Open:
    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        notes = Notes(day)
        async with live.opened(clock, settings, day, notes, day.answered) as (providers, digest):
            yield Chosen(providers, day, digest)

    return opened


async def serve(ready: Prepared, place: Place, stop: Event) -> None:
    home = replace(ready.home, address=place.address)
    house = House(1, 1, board=Board.T25S, secret=home.bearer, days=YEARS)
    state = State(readers=ready.options.readers, settings=shown(ready.options))

    async def talk(providers: Open, devices: Path | None) -> None:
        async with listening(
            house,
            home.tls,
            providers,
            host=home.host,
            address=home.address,
            port=home.port,
            boards=frozenset({Board.T25S}),
            data=ready.data,
            home=devices,
        ) as listener:
            watch = Watch(listener)
            looking = get_running_loop().create_task(watch.run())
            state.listener = listener
            report("ready")
            await stop.wait()
            state.listener = None
            looking.cancel()
            await wait({looking})
        await watch.look()
        report("stopped", failures=listener.failures)

    options = ready.options
    async with showing(state, address=place.address, port=place.status_port, peer=place.peer):
        if options.live is None:
            await talk(doubles, None)
            return
        spend = ready.root / SPEND
        async with opened_day(spend, options.limit_eur, options.turns, utc_ms) as day:
            state.day = day
            await talk(daily(options.live, day), ready.private)


async def supervised(ready: Prepared, place: Place, relay: StopRelay) -> None:
    stop = Event()
    relay.connect(lambda _: stop.set())
    await serve(ready, place, stop)


def main(place: Place) -> int:
    os.umask(0o077)
    try:
        ready = prepare(place.data, place.config, loopback=place.loopback)
    except (SetupError, FolderError) as reason:
        print(f"Nem indult el. {reason}", flush=True)
        return EXIT_CONFIG
    except Exception as error:  # Its text could quote a value.
        print(f"Nem indult el ({type(error).__name__}).", flush=True)
        return EXIT_FAILED
    contain_output()
    report_failures()
    relay = StopRelay(arm_hard_exit, HARD_EXIT_S)
    relay.install()
    try:
        run(supervised(ready, place, relay))
        return EXIT_CLEAN
    except BaseException as error:  # Python would print the text of anything that escapes.
        report("failed", error=error_name(type(error)))
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main(Place()))
