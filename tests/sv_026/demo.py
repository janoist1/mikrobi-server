"""The owner's page with an invented family, for a look at it: python -m tests.sv_026.demo

It prints the one address to open, on a free port of 127.0.0.1, and runs until Ctrl-C. The server,
the store and the page are the real ones. The words, both robots and the ingress are not, and no
provider or network is asked. All of it is in a new private folder that is deleted at the end.
"""

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from signal import SIGINT, SIGTERM
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from addon.supervisor.spend import EURO, Day
from addon.supervisor.status import State, showing
from addon.v1.__main__ import certify, server_tls
from addon.v1.house import ZONE, House
from addon.v1.listener import Listener, listening, utc_ms
from addon.v1.providers import SETS
from mikrobi.storage.store import Place, Rows
from tests.integration.v1.robot import Robot
from tests.pr_030.private import until
from tests.sv_026.ingress import LOOPBACK, PARENT, ingress
from tests.sv_033.ears import TOOLS, Ears

TALE = "Volt egyszer egy kis sárkány, aki félt a sötéttől. " * 30
TALKS = [
    ("Szia Mikrobi! Mi az a Hold?", "A Hold a Föld kísérője. Este szépen világít."),
    ("Mesélj egy mesét a sárkányról!", TALE.strip()),
    ("Mit szólsz ehhez: <script>alert('hoppá')</script>?", "Ezt <b>nem</b> értem & kész."),
    ("Hallasz engem?", ""),
]
FACTS = ["Zoé szereti a dínókat", "a nagyi szombaton jön", "Marci <kis>öccse Peti"]
NOTES = ["Zoé és Mikrobi a Holdról beszélgettek.", "Marci sárkányos mesét kért."]


async def fill(listener: Listener) -> None:
    """Six days of two robots, the last one today."""
    context = listener.shared.families.of("h1")
    assert context is not None
    for text in FACTS:
        await context.add(text)
    today = datetime.now(ZoneInfo(ZONE))
    for number, place in enumerate(context.places):
        memory = listener.shared.memories[place]
        for back in reversed(range(6)):
            then = today - timedelta(days=back)
            memory._utc_ms = partial(int, then.timestamp() * 1_000)
            for at, (question, answer) in enumerate(TALKS[number:]):
                memory.begin(f"{place.device}-{back}-{at}", question)
                memory.heard(f"{place.device}-{back}-{at}", answer)
            if back:
                await noted(listener, place, f"{then:%Y-%m-%d}")
        memory._utc_ms = utc_ms
        await context._load_notes(place)


async def noted(listener: Listener, place: Place, day: str) -> None:
    def work(rows: Rows) -> None:
        for rank, text in enumerate(NOTES):
            rows.insert("notes", day=day, rank=rank, text=text)

    context = listener.shared.families.of(place.household)
    assert context is not None
    await context._store.run(place, work)


async def arrive(robot: Robot, build: str, *tools: str) -> None:
    assert await robot.dial() == 101
    robot.hello(build=build)
    await until(lambda: robot.device.state == "open")
    robot.tell("capabilities", revision=1, tools=["status", "volume", *tools])


@asynccontextmanager
async def shown() -> AsyncIterator[str]:
    """The address of the page."""
    with TemporaryDirectory(prefix="mikrobi-page-") as made:
        root = Path(made)
        certify(root)
        tls, trusted = server_tls(root), ssl.create_default_context(cafile=root / "ca.crt")
        house, day = House(1, 2), Day(2 * EURO, 300, utc_ms)
        day.start_turn()
        day.synthesize(1_200)
        async with listening(house, tls, SETS["doubles"], data=root / "data") as listener:
            await fill(listener)
            here, asleep = (Robot(listener.authority, r.secret, trusted) for r in house.robots)
            here.state |= {"battery": 82, "charging": False}
            Ears(here)
            await arrive(here, "alpha-7", *TOOLS[2:])
            await arrive(asleep, "alpha-5")
            asleep.tell("goodbye", reason="sleep")
            await until(lambda: len(listener.connections) == 1)
            settings = {"Modell": "synthetic-model", "Az átjáró kulcsa": "megadva, rejtve"}
            state = State(day, listener, frozenset({PARENT}), settings)
            async with (
                showing(state, address=LOOPBACK, port=0, peer=LOOPBACK) as port,
                ingress(port) as address,
            ):
                yield address
            here.cut()


async def main() -> None:
    stop = asyncio.Event()
    for signal in (SIGINT, SIGTERM):
        asyncio.get_running_loop().add_signal_handler(signal, stop.set)
    async with shown() as address:
        print(address, flush=True)
        await stop.wait()


if __name__ == "__main__":
    asyncio.run(main())
