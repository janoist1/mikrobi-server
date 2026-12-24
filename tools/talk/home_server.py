"""The server process of home.py: python -m tools.talk.home_server <private folder> <provider set>

As `python -m addon.v1`, with the identity, address, port and token of the private folder and
for one T25S. What is said stays in a folder of its own in the private one, see folder.py.
With the live providers it also
uses the devices that the folder's home.toml allows (addon/v1/homes.py). It ends in the same ways. stdout has one JSON object per line, numbers and fixed
words only. Beside the events of the server and of the provider set:

    ready            the robot may connect
    robot_connected  connection=N, after its hello was accepted
    robot_gone       connection=N
    turn_started     connection=N turn=N
    turn_finished    connection=N turn=N kind=question|greeting result=played|silent|aborted
                     timeouts=N gaps=N asr_ms=N model_ms=N audio_ms=N

The server has no event for a turn, so the last three groups are read from the public trace of
each session every LOOK_S. `result` is what that trace can tell: audio went out until the turn
ended, none did, or a fence cut the turn, whoever asked for it. The outcome on the wire is not in
it, so a spoken apology counts as played. The times count from the server's endpoint decision
and are absent if not observed. `audio_ms` is the first packet given to the socket, which may
be a filler, and the robot is heard later than that.
"""

import sys
from asyncio import Event, get_running_loop, run, sleep, wait
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from itertools import count
from pathlib import Path

from addon.v1.__main__ import HARD_EXIT_S, watch_stdin
from addon.v1.connection import Connection
from addon.v1.house import House
from addon.v1.listener import Listener, listening
from addon.v1.providers import Open, find
from mikrobi.identity.principals import Board
from mikrobi.metrics.trace import Trace
from mikrobi.runtime.__main__ import arm_hard_exit
from mikrobi.runtime.diagnostics import contain_output, error_name, report, report_failures
from mikrobi.runtime.service import EXIT_CLEAN, EXIT_CONFIG, EXIT_FAILED
from mikrobi.runtime.signals import StopRelay
from mikrobi.sessions.core.session import Session
from tools.talk.folder import MEMORY, REHEARSAL, Home, load

LOOK_S = 0.05
ASKED = "server_endpoint_decided"
WAITS = {
    "asr_ms": "server_asr_final",
    "model_ms": "server_first_model_text",
    "audio_ms": "server_socket_write",
}


def described(trace: Trace) -> dict[str, str | int]:
    marks, counts = trace.markers, trace.counters
    if marks.get("server_abort_received") is not None:
        result = "aborted"
    else:
        result = "silent" if marks.get("server_socket_write") is None else "played"
    found: dict[str, str | int] = {
        "kind": "question" if ASKED in marks else "greeting",
        "result": result,
        "timeouts": counts.get("timeouts", 0),
        "gaps": counts.get("sample_gaps", 0),
    }
    asked = marks.get(ASKED)
    for name, marker in WAITS.items():
        if asked is not None and (at := marks.get(marker)) is not None:
            found[name] = (at - asked) // 1_000
    return found


@dataclass(slots=True, eq=False)
class Seen:
    """One connection. `trace` is that of its latest turn, until its end was reported."""

    number: int
    session: Session
    turn: int = 0
    latest: Trace | None = None
    trace: Trace | None = None

    def finished(self) -> None:
        if self.trace is not None:
            report("turn_finished", connection=self.number, turn=self.turn, **described(self.trace))
            self.trace = None

    async def look(self) -> None:
        # A session has a trace from its first turn on, and a new one for each.
        trace: Trace | None = getattr(self.session, "trace", None)
        if trace is not self.latest:
            self.finished()
            self.latest = self.trace = trace
            self.turn += 1
            report("turn_started", connection=self.number, turn=self.turn)
        if self.trace is not None and await self.session.settled():
            self.finished()


class Watch:
    """Only looks. It keeps no server object longer than the listener does, but for LOOK_S."""

    def __init__(self, listener: Listener) -> None:
        self._listener = listener
        self._seen: dict[Connection, Seen] = {}
        self._numbers: Iterator[int] = count(1)

    async def run(self) -> None:
        while True:
            await self.look()
            await sleep(LOOK_S)

    async def look(self) -> None:
        for connection in tuple(self._listener.connections):
            if connection not in self._seen and connection.session is not None:
                self._seen[connection] = seen = Seen(next(self._numbers), connection.session)
                report("robot_connected", connection=seen.number)
        for connection, seen in tuple(self._seen.items()):
            await seen.look()
            if connection not in self._listener.connections:
                seen.finished()
                report("robot_gone", connection=seen.number)
                del self._seen[connection]


async def serve(
    home: Home, providers: Open, stop: Event, data: Path, devices: Path | None = None
) -> None:
    house = House(1, 1, board=Board.T25S, secret=home.bearer)
    async with listening(
        house,
        home.tls,
        providers,
        host=home.host,
        address=home.address,
        port=home.port,
        boards=frozenset({Board.T25S}),
        data=data,
        home=devices,
    ) as listener:
        watch = Watch(listener)
        looking = get_running_loop().create_task(watch.run())
        report("ready")
        await stop.wait()
        looking.cancel()
        await wait({looking})
    await watch.look()  # Every connection has ended now, also the turn that was running.
    report("stopped", failures=listener.failures)


async def supervised(
    home: Home, providers: Open, relay: StopRelay, data: Path, devices: Path | None
) -> None:
    loop, stop = get_running_loop(), Event()

    def closed() -> None:
        arm_hard_exit(HARD_EXIT_S)
        with suppress(RuntimeError):  # The loop has ended already.
            loop.call_soon_threadsafe(stop.set)

    relay.connect(lambda _: stop.set())
    watch_stdin(closed)
    await serve(home, providers, stop, data, devices)


def main(args: list[str], *, loopback: bool = False) -> int:
    contain_output()
    report_failures()
    relay = StopRelay(arm_hard_exit, HARD_EXIT_S)
    relay.install()
    try:
        folder, providers = args
        home, chosen = load(Path(folder), loopback=loopback), find(providers)
        rehearsal = providers == "doubles"
        data = Path(folder) / (REHEARSAL if rehearsal else MEMORY)
        devices = None if rehearsal else Path(folder)
    except ValueError:
        report("options_rejected")
        return EXIT_CONFIG
    try:
        run(supervised(home, chosen, relay, data, devices))
        return EXIT_CLEAN
    except BaseException as error:  # Python would print the text of anything that escapes.
        report("failed", error=error_name(type(error)))
        return EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
