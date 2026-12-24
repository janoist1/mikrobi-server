"""What the features of the server add to a short question on this machine (SV-076).

By hand, with invented data only: nice python -m tests.sv_076.measure

The whole server on real time and real loopback TLS. The providers are doubles with fixed
delays, so what is left after them is our own time. The robot works on the same loop. The
figures are evidence, never a gate.
"""

import asyncio
import ssl
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from itertools import cycle, pairwise
from os.path import commonprefix
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.v1.__main__ import certify, server_tls
from addon.v1.connection import HERE
from addon.v1.house import House
from addon.v1.listener import Listener, listening
from addon.v1.providers import Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Functions
from mikrobi.memory.asked.asked import EVERY
from mikrobi.memory.context.family import HOUSE
from mikrobi.memory.context.statements import folded
from mikrobi.memory.history.memory import KEEP_DAYS, SpokenTurn, _put
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.gateway import client
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.providers.tts.ports import PLAIN, Audio
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from mikrobi.storage.store import Place, Rows, opened
from tests.integration.v1.measure import at_rate, connect, play, tail, until
from tests.integration.v1.robot import Robot
from tests.sv_032.house import TOML, WEATHER, FakeHome, configure, fake_home

TURNS = 50
ASR_US, MODEL_US, VOICE_US = 250_000, 800_000, 150_000
DAYS, PER_DAY = 365, 200
QUESTIONS = (
    "Miért kék az ég?",
    "Mi a kedvenc színed?",
    "Hány lába van a póknak?",
    "Mit eszik a sün?",
    "Hogy hívják a kutya kicsinyét?",
    "Miért alszik télen a medve?",
    "Ki volt az első ember a holdon?",
    "Te mit csinálnál, ha egyszer egy igazi sárkánnyal találkoznál az erdőben?",
    "Miért?",
)
ANSWER = "Ez egy nagyon jó kérdés, örülök neki! Majd holnap ketten együtt utánanézünk a könyvben."
FACTS = [f"a {n}. rokon kedvence a {n}. fiókban lévő kék kocka" for n in range(1, 11)]
DEVICES = TOML.replace('url = "{url}"', f'url = "{{url}}"\nweather = "{WEATHER}"')
"""Three devices and the weather."""


class Ears(ScriptedRecognizer):
    def __init__(self, clock: Clock, heard: str) -> None:
        script = Script((Event(Kind.FINAL, heard, 1),))
        super().__init__(script, script)
        self._clock = clock

    async def end(self) -> None:
        await self._clock.delay(ASR_US)
        await super().end()


class Brain(ScriptedGateway):
    """Builds each request as the client of SV-014 does, and keeps it."""

    def __init__(self, clock: Clock) -> None:
        super().__init__(clock, self._think)
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def _think(self, prompt: Prompt) -> Iterable[Step]:
        return MODEL_US, ANSWER

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]:
        body, _ = client._request("model", prompt, functions)
        self.requests.append((client._serialize(body), body))
        return await super().stream(session, fence, prompt, emit, functions)


class Mouth:
    """5 ms of silence for each character, so that a run stays short."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    @asynccontextmanager
    async def speak(
        self,
        session: Session,
        fence: Fence,
        segment: Segment,
        style: Style = PLAIN,
        *,
        filler: bool = False,
    ) -> AsyncIterator[AsyncIterator[Audio]]:
        async def audio() -> AsyncIterator[Audio]:
            await self._clock.delay(VOICE_US)
            session.mark(fence, "server_first_synthesis_pcm")
            samples = 120 * len(segment.text)
            yield Audio(segment.index, 0, bytes(2 * samples))
            yield Audio(segment.index, samples, b"", final=True)

        session.mark(fence, "server_synthesis_requested")
        yield audio()


def fixed(brains: list[Brain], heard: list[str]) -> Open:
    """The robot hears `heard[0]`. The brain of the set goes into `brains`."""

    def ears(session: Session, clock: Clock, fence: Fence) -> Ears:
        return Ears(clock, heard[0])

    @asynccontextmanager
    async def providers(clock: Clock) -> AsyncIterator[Chosen]:
        brains.append(Brain(clock))
        yield Chosen(Providers(ears, brains[-1], Mouth(clock)), None)

    return providers


def _year(rows: Rows) -> None:
    today = datetime.now(HERE)
    for ago in range(DAYS, 0, -1):
        at = today - timedelta(days=ago)
        day, turns = at.date().isoformat(), []
        for n in range(PER_DAY):
            question = f"{QUESTIONS[n % len(QUESTIONS)]} Ez a {ago}. nap {n}. kérdése."
            when = int(at.timestamp() * 1_000) + n
            turns.append(SpokenTurn(f"{ago}:{n}", when, question, ANSWER))
        if ago > KEEP_DAYS:
            _put(rows, day, turns)
            continue
        for turn in turns:
            said, answer = turn.question, turn.answer
            rows.insert(
                "turns", id=turn.id, day=day, at_ms=turn.at_ms, question=said, answer=answer
            )
    for ago in range(30, 0, -1):
        day = (today - timedelta(days=ago)).date().isoformat()
        for rank in range(8):
            text = f"A {ago}. napon a {rank}. dologról volt szó, és mindenki nevetett rajta."
            rows.insert("notes", day=day, rank=rank, text=text)


async def fill(folder: Path) -> None:
    """A year of one robot and its household."""
    lost: list[str] = []
    today = datetime.now(HERE).date().isoformat()

    def facts(rows: Rows) -> None:
        for text in FACTS:
            rows.insert("facts", day=today, text=text)

    def asked(rows: Rows) -> None:
        for kind in ("kvíz", "találós"):
            for n in range(300):
                rows.insert("asked", kind=kind, solution=f"dolog {n}")

    folder.mkdir(mode=0o700, exist_ok=True)
    async with opened(str(folder), lost.append) as store:
        await store.run(Place("h1", "h1d1"), _year)
        await store.run(Place("h1", HOUSE), facts)
        await store.run(Place("h1", EVERY), asked)
    assert lost == []


SPANS = (
    ("server_endpoint_decided", "server_asr_final", ASR_US),
    ("server_asr_final", "server_reply_dispatched", 0),
    ("server_endpoint_decided", "server_reply_dispatched", ASR_US),
    ("server_endpoint_decided", "server_first_model_text", ASR_US + MODEL_US),
    ("server_endpoint_decided", "server_socket_write", ASR_US + MODEL_US + VOICE_US),
)


async def talk(
    robot: Robot, listener: Listener, said: Iterator[str], heard: list[str], turns: int
) -> dict[str, list[float]]:
    """Our own time in ms: each span without the delays of the providers in it."""
    found: defaultdict[str, list[float]] = defaultdict(list)
    arrivals: list[float] = []
    robot.on_message = lambda m: arrivals.append(perf_counter()) if m["type"] == "media" else None
    connection = next(c for c in listener.connections if c.session and c._sid == robot.sid)
    for _ in range(turns):
        arrivals.clear()
        robot.log.clear()
        heard[:] = [next(said)]
        robot.listen("manual")
        await at_rate(lambda _: robot.speak(voiced=True), 15)
        robot.stop()
        stopped = perf_counter()
        await until(lambda: robot.flow[-1:] == ["turn_end"])
        assert connection.session is not None and robot.last("turn_end")["outcome"] == "ok"
        marks = connection.session.trace.markers
        for first, last, fixed in SPANS:
            begun, ended = marks[first], marks[last]
            assert begun is not None and ended is not None, (first, last, marks)
            name = f"{first} -> {last}".replace("server_", "")
            found[name].append((ended - begun - fixed) / 1e3)
        fixed = ASR_US + MODEL_US + VOICE_US
        found["button -> first packet at the robot"].append(
            (arrivals[0] - stopped) * 1e3 - fixed / 1e3
        )
    return found


def _parts(body: dict[str, Any]) -> dict[str, int]:
    names = {"Háttér: ": "context", "Jegyzet: ": "note"}
    sizes: dict[str, int] = {}
    for message in body["messages"]:
        text = message["content"]
        found = [name for start, name in names.items() if text.startswith(start)]
        name = "first message" if message["role"] == "system" else (found or ["question"])[0]
        sizes[name] = len(text.encode())
    sizes["functions"] = len(client._serialize(body.get("tools", [])).encode())
    return sizes


def shared(one: dict[str, Any], two: dict[str, Any]) -> int:
    """Bytes from the start of the messages that two requests have in common."""
    texts = [client._serialize(body["messages"]) for body in (one, two)]
    return len(commonprefix(texts).encode())


async def search(listener: Listener) -> None:
    """As the owner's page does, one search after the other."""
    memory = next(iter(listener.shared.memories.values()))
    while True:
        await memory.saying(lambda turn: "sellő" in folded(turn.question + " " + turn.answer))


async def run(
    name: str,
    tls: tuple[Any, Any],
    data: Path | None,
    said: Iterable[str],
    *,
    searching: bool = False,
) -> None:
    house, heard = House(1), [""]
    brains: list[Brain] = []
    providers = fixed(brains, heard)
    async with listening(house, tls[1], providers, data=data, home=data) as listener:
        robot = Robot(listener.authority, house.robots[0].secret, tls[0])
        await connect(robot)
        robot.tell("capabilities", revision=1, tools=["status", "volume"])
        beside = [asyncio.create_task(play(robot))]
        if searching:
            beside.append(asyncio.create_task(search(listener)))
        found = await talk(robot, listener, cycle(said), heard, TURNS)
        for task in beside:
            task.cancel()
        robot.cut()
    print(f"-- {name}")
    for span, values in found.items():
        print(f"{span}:", tail(values, "ms"))
    bodies = [body for _, body in brains[0].requests]
    sizes = [len(text.encode()) for text, _ in brains[0].requests]
    print("request:", tail([float(size) for size in sizes], "bytes"), _parts(bodies[-1]))
    common = [float(shared(*pair)) for pair in pairwise(bodies)]
    print("same start of two requests:", tail(common, "bytes"), f"min={min(common):.0f}")


async def measure(root: Path) -> None:
    certify(root)
    tls = ssl.create_default_context(cafile=str(root / "ca.crt")), server_tls(root)
    home = FakeHome()
    now = datetime.now(HERE)
    home.states[WEATHER] = {
        "state": "sunny",
        "attributes": {"temperature": 3, "temperature_unit": "°C"},
        "last_reported": now.isoformat(),
    }
    home.forecasts[WEATHER] = [
        {"datetime": (now + timedelta(days=n)).isoformat(), "condition": "rainy", "temperature": n}
        for n in range(7)
    ]
    async with fake_home(home):
        empty, year = root / "empty", root / "year"
        for folder in (empty, year):
            configure(folder, home.url, toml=DEVICES)
        await fill(year)
        await run("everything off", tls, None, QUESTIONS)
        await run("everything on, empty store", tls, empty, QUESTIONS)
        await run("everything on, a year", tls, year, QUESTIONS)
        await run("everything on, a year, weather", tls, year, ["Milyen idő lesz holnap?"])
        await run("everything on, a year, page searches", tls, year, QUESTIONS, searching=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="mikrobi-measure-") as private:
        asyncio.run(measure(Path(private)))
