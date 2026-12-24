"""Whole evenings of invented families: the running server, its robots, its homes and its file.

Everything but the clock, the recognizer, the model, the voice and Home Assistant is the real
server behind real loopback TLS. Virtual time stands still while the disk or a home is at work,
so a slow machine changes no result.

After every evening the rig itself checks what must hold whatever was said: each request to the
model fits into one of the real gateway and tells only what this robot has heard, no report of a
game is heard or stored, and no task, connection, file or thread is left.
"""

import asyncio
import os
import sqlite3
import threading
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientTimeout, web

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.v1 import listener
from addon.v1.errand import errands
from addon.v1.providers import Chosen
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.ports import Functions
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.gateway import client as gateway
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from mikrobi.storage.store import FILE, Place, Rows, Store
from mikrobi.tools.home import client
from mikrobi.tools.home.client import RestAssistant
from mikrobi.tools.home.control import NAME
from mikrobi.tools.home.ports import Sent
from mikrobi.tools.home.speech import State
from tests.integration.v1 import rig
from tests.integration.v1.rig import MS, SECOND, Lab, Tls, lab
from tests.integration.v1.robot import Robot
from tests.sv_032.house import LAMP, TOML, FakeHome, fake_home, private

ROBOTS = ("h1d1", "h1d2", "h2d1", "h2d2")
"""Zoé's family has the first two. Marci's family next door has the others."""
HANG_US = 3 * SECOND  # What the client of the homes waits for an answer.
QUESTION, ANSWER = "Kérdés: ", "Válasz: "


def home(action: str, device: str = "lámpa", value: float | None = None) -> ToolCall:
    """What the model proposes for a device."""
    given: dict[str, object] = {"device": device, "action": action}
    if value is not None:
        given["value"] = value
    return ToolCall("1", NAME, given, "")


@dataclass
class Asked:
    """One request to the model."""

    robot: str
    text: str
    context: str
    note: str
    tale: bool
    tools: bool
    size: int
    """Bytes of the request that the real gateway would send."""


@dataclass
class Said:
    text: str
    """All that the robot said, fillers included, whether it was played or not."""
    next: str
    asked: Asked | None


@dataclass
class Line:
    """One turn of a chorus. Without `steps` no model may be asked."""

    heard: str
    steps: tuple[Step, ...] = ()
    said: str = ""


class House(FakeHome):
    """A Home Assistant with its own token. It may hang: then it does nothing and never answers.

    `hangs` is "" or "services", or "everything" if it does not even tell a state.
    """

    def __init__(self, token: str) -> None:
        super().__init__()
        self.token = token
        self.hangs = ""

    async def _hang(self, request: web.Request) -> None:
        """Until the client gives up, which its handler is not told."""
        for _ in range(2_000):
            if request.transport is None:
                return
            await asyncio.sleep(0.005)

    def _known(self, request: web.Request) -> bool:
        known = request.headers.get("Authorization") == f"Bearer {self.token}"
        self.refused += not known
        return known

    async def read(self, request: web.Request) -> web.Response:
        if self.hangs == "everything":
            await self._hang(request)
        return await super().read(request)

    async def service(self, request: web.Request) -> web.Response:
        if self.hangs:
            self.calls.append(("lost", {}))
            await self._hang(request)
            return web.Response()
        return await super().service(request)

    @property
    def lamp(self) -> str:
        return str(self.states[LAMP]["state"])

    @lamp.setter
    def lamp(self, state: str) -> None:
        self.states[LAMP]["state"] = state

    @property
    def services(self) -> list[str]:
        """What it was told to do, in order."""
        return [name for name, _ in self.calls]


class _Model(ScriptedGateway):
    """Writes down what it is asked, as the client of SV-014 would send it."""

    def __init__(self, clock: Clock, evening: "Evening") -> None:
        super().__init__(clock, evening._answer)
        self._evening = evening

    async def stream(
        self,
        session: Session,
        fence: Fence,
        prompt: Prompt,
        emit: Callable[[Fence, str], bool],
        functions: Functions = (),
    ) -> tuple[ToolCall, ...]:
        self._evening._ask(prompt, functions)
        return await super().stream(session, fence, prompt, emit, functions)


@dataclass
class Evening:
    tls: Tls
    patch: pytest.MonkeyPatch
    folder: Path
    now: datetime
    homes: dict[str, House]
    asked: list[Asked] = field(default_factory=list)
    noted: list[tuple[str, str]] = field(default_factory=list)
    """Which household's day was given to the model for its notes, and the text."""
    notes: str = "NINCS"
    """What the model writes about a day."""
    robots: dict[str, Robot] = field(default_factory=dict)
    captions: list[tuple[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._ears: defaultdict[str, deque[str]] = defaultdict(deque)
        self._lines: defaultdict[str, deque[tuple[Step, ...]]] = defaultdict(deque)
        self._heard: defaultdict[str, list[str]] = defaultdict(list)
        self._faults: list[str] = []
        self._clock: Any = None
        self._waiting = 0
        self.room: Lab
        self._virtual_wall()
        self._patient()

    # Time

    def _virtual_wall(self) -> None:
        """The calendar of the server goes with its virtual clock."""
        listening = listener.listening

        def on_calendar(house: Any, tls: Any, providers: Any, clock: Any, **options: Any) -> Any:
            self._clock = clock
            return listening(house, tls, providers, clock, utc_ms=self._utc_ms, **options)

        self.patch.setattr(rig, "listening", on_calendar)

    def _utc_ms(self) -> int:
        now: int = self._clock.now
        return int(self.now.timestamp() * 1_000) + now // 1_000

    def home_time(self) -> str:
        """Winter time of the families, to the minute."""
        at = datetime.fromtimestamp(self._utc_ms() / 1_000 + 3_600, UTC)
        return at.strftime("%Y-%m-%d %H:%M")

    def _patient(self) -> None:
        """Hold virtual time while the store or a home is at work, and count a hang in it."""
        run, io, read, call = Store.run, Lab._io, RestAssistant.read, RestAssistant.call

        async def counted[T](work: Awaitable[T]) -> T:
            self._waiting += 1
            try:
                return await work
            finally:
                self._waiting -= 1

        async def hang(assistant: RestAssistant, *kinds: str) -> None:
            if any(h.hangs in kinds and h.url == assistant._url for h in self.homes.values()):
                await self._clock.delay(HANG_US)

        async def stored[T](store: Store, place: Place, work: Callable[[Rows], T]) -> T:
            return await counted(run(store, place, work))

        async def patient_read(assistant: RestAssistant, entity: str) -> State | None:
            state = await counted(read(assistant, entity))
            await hang(assistant, "everything")
            return state

        async def patient_call(assistant: RestAssistant, *given: Any) -> Sent:
            sent = await counted(call(assistant, *given))
            await hang(assistant, "everything", "services")
            return sent

        def busy(room: Lab) -> Any:
            return asyncio.sleep(0.000_2) if self._waiting else io(room)

        self.patch.setattr(Store, "run", stored)
        self.patch.setattr(RestAssistant, "read", patient_read)
        self.patch.setattr(RestAssistant, "call", patient_call)
        self.patch.setattr(Lab, "_io", busy)
        # The three seconds are virtual, so the real wait is short.
        self.patch.setattr(client, "LIMITS", ClientTimeout(total=0.3))

    async def wait(self, seconds: int) -> None:
        await self.room.run(seconds * SECOND)

    async def silence(self, minutes: int) -> None:
        """Nobody speaks and nothing plays, so the clocks of the loudspeakers may stand still."""
        for task in self.room._playing:
            task.cancel()
        await self.wait(minutes * 60)
        self.room._playing = [
            asyncio.create_task(self.room._play(robot)) for robot in self.room.robots
        ]

    # The server

    @asynccontextmanager
    async def server(self, *names: str, later_s: int = 5) -> AsyncIterator["Evening"]:
        """One life of the server, `later_s` after the one before. Robots come back as they were."""
        files, threads = _descriptors(), set(threading.enumerate())
        if self._clock is not None:
            self.now += timedelta(microseconds=self._clock.now, seconds=later_s)
        async with lab(
            self.tls,
            self.patch,
            devices=2,
            providers=self._open,
            data=self.folder,
            home=self.folder,
        ) as room:
            self.room = room
            for name in names:
                await self._bring(name)
            yield self
            assert self._faults == []
            assert not any(self._ears.values()) and not any(self._lines.values())
        assert self._waiting == 0
        for _ in range(200):  # A closed socket leaves the loop a few steps later.
            if _descriptors() <= files and set(threading.enumerate()) <= threads:
                break
            await asyncio.sleep(0.005)
        assert _descriptors() <= files, "a file or a socket was left open"
        assert set(threading.enumerate()) <= threads, "a thread was left"
        self._check_file()

    async def _bring(self, name: str) -> None:
        robot = self.room.robot(ROBOTS.index(name))
        if (older := self.robots.get(name)) is not None:
            # The same device in front of a new server, so it offers what it knows.
            robot.device = older.device
            robot.device.inspect = Robot(robot.authority, "", robot.tls).device.inspect
        self.robots[name] = robot
        await self.room.connect(robot, resume=older is not None)

    @asynccontextmanager
    async def _open(self, clock: Clock) -> AsyncIterator[Chosen]:
        def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
            name = _device(session)
            heard = self._ears[name].popleft() if self._ears[name] else ""
            if heard:
                self._heard[name].append(heard)
            script = Script((Event(Kind.FINAL, heard, 1),) if heard else ())
            return ScriptedRecognizer(script, script)

        def note(prompt: Prompt) -> Iterable[Step]:
            self.noted.append((prompt.scope.household, prompt.text))
            return (self.notes,)

        providers = Providers(recognizer, _Model(clock, self), ToneSynthesizer())
        yield Chosen(providers, None, errands(ScriptedGateway(clock, note), clock))

    def _ask(self, prompt: Prompt, functions: Functions) -> None:
        name = prompt.scope.device
        try:
            body, _ = gateway._request("m" * 100, prompt, functions)
            size = len(gateway._serialize(body).encode())
        except ValueError:
            size = 0
            self._faults.append(f"{name}: the request is too long")
        if not _in_order(told(prompt.context), self._heard[name]):
            self._faults.append(f"{name}: the prompt tells what was not heard, or twice")
        self.asked.append(
            Asked(
                name,
                prompt.text,
                prompt.context,
                prompt.note,
                prompt.tale,
                bool(functions),
                size,
            )
        )

    def _answer(self, prompt: Prompt) -> Iterable[Step]:
        lines = self._lines[prompt.scope.device]
        if not lines:
            self._faults.append(f"{prompt.scope.device}: nobody expected {prompt.text!r}")
            return ("Nem tudom.",)
        return lines.popleft()

    # What is said

    def _script(self, name: str, heard: str, steps: tuple[Step, ...]) -> None:
        self._ears[name].append(heard)
        if steps:
            self._lines[name].append(steps)

    async def begin(self, name: str, heard: str, *steps: Step) -> tuple[int, int]:
        """One question up to the end of its upload. Without `steps` no model may be asked.

        What finish() needs to tell what belongs to the answer.
        """
        start = len(self.robots[name].log), len(self.asked)
        self._script(name, heard, steps)
        await self.room.ask(self.robots[name])
        return start

    async def say(self, name: str, heard: str, *steps: Step) -> Said:
        """One question and its whole answer."""
        return await self.finish(name, await self.begin(name, heard, *steps))

    async def finish(self, name: str, start: tuple[int, int]) -> Said:
        robot = self.robots[name]
        await self.room.finish(robot)
        assert self._faults == []
        assert not self._lines[name], "the model was not asked"
        log, asked = start
        mine = [request for request in self.asked[asked:] if request.robot == name]
        assert len(mine) <= 1
        end = robot.last("turn_end")
        assert end["outcome"] == "ok"
        text = spoken(robot, log)
        self.captions.append((name, text))
        return Said(text, str(end["next"]), mine[0] if mine else None)

    async def heard_until(self, name: str, sentence: str) -> None:
        """Until the speaker has played this sentence to its end."""
        memory = self.room.listener.shared.memories[Place(name[:2], name)]

        def played() -> bool:
            recent = memory.recent()
            return bool(recent) and recent[-1][1].endswith(sentence)

        await self.room.until(played)

    async def press(self, name: str) -> None:
        """The button."""
        robot = self.robots[name]
        robot.act("cancel", reason="button")
        await self.room.until(lambda: "cancelled" in robot.flow[-1:])
        await self.room.rest()
        self._lines[name].clear()

    async def interrupted(self, name: str, heard: str, *steps: Step, after: str) -> None:
        """A reply that the button cuts off right after the sentence `after`."""
        await self.begin(name, heard, *steps)
        await self.heard_until(name, after)
        await self.press(name)

    async def reconnect(self, name: str, *, away_s: int = 1) -> str:
        """Lose the socket and come back. The resume state."""
        robot = self.robots[name]
        old = self.room.served(robot)
        robot.cut()
        await self.room.until(lambda: old not in self.room.listener.connections)
        self._lines[name].clear()
        await self.wait(away_s)
        return await self.room.connect(robot, resume=True)

    async def chorus(self, parts: Mapping[str, Sequence[Line]], *, gap: dict[str, int]) -> None:
        """Everybody talks at once, each robot at its own pace. `gap` is in packets of 20 ms."""
        left = {name: deque(lines) for name, lines in parts.items()}
        state = dict.fromkeys(parts, 0)  # Over 0 packets to speak, under 0 packets to pause.
        now: dict[str, tuple[Line, int]] = {}
        while any(left.values()) or now:
            for name, robot in self.robots.items():
                if name not in parts:
                    continue
                if state[name] > 0:
                    robot.speak(voiced=True)
                    state[name] -= 1
                    if state[name] == 0:
                        robot.stop()
                elif name in now:
                    line, start = now[name]
                    turn = robot.device.turn.id
                    if robot.flow[-1] == "turn_end" and robot.last("turn_end")["turn"] == turn:
                        line.said = spoken(robot, start)
                        self.captions.append((name, line.said))
                        assert not self._lines[name], f"{line.heard}: the model was not asked"
                        del now[name]
                        state[name] = -gap[name]
                elif state[name] < 0:
                    state[name] += 1
                elif left[name]:
                    line = left[name].popleft()
                    now[name] = line, len(robot.log)
                    self._script(name, line.heard, line.steps)
                    robot.listen("manual")
                    state[name] = 15
            await self.room.run(20 * MS)
            assert self._faults == []

    # What is stored

    def rows(self, query: str) -> list[Any]:
        """Pre: the server has ended."""
        with sqlite3.connect(self.folder / FILE) as file:
            found = file.execute(query).fetchall()
        file.close()
        return found

    def _check_file(self) -> None:
        everything = [str(row) for table in TABLES for row in self.rows(f"SELECT * FROM {table}")]
        heard = [text for _, text in self.captions]
        assert not any("[[" in text or "]]" in text for text in (*everything, *heard))


TABLES = ("turns", "facts", "notes", "digests", "asked", "operations")


def _descriptors() -> set[int]:
    """The open ones. The listing itself has one that is closed again."""
    found = set()
    for name in os.listdir("/dev/fd"):
        try:
            os.fstat(int(name))
        except OSError:
            continue
        found.add(int(name))
    return found


def _device(session: Session) -> str:
    principal: Any = session._admission.principal
    return str(principal.scope.device)


def told(context: str) -> list[str]:
    """The questions in the background of a request, oldest first."""
    lines = context.splitlines()
    return [line.removeprefix(QUESTION) for line in lines if line.startswith(QUESTION)]


def _in_order(some: list[str], everything: list[str]) -> bool:
    rest = iter(everything)
    return all(question in rest for question in some)


def spoken(robot: Robot, start: int = 0) -> str:
    return " ".join(
        str(m["caption"]) for m in robot.log[start:] if m["type"] == "cue" and m.get("caption")
    )


@asynccontextmanager
async def evening(
    tls: Tls, patch: pytest.MonkeyPatch, tmp_path: Path, start: str = "2030-03-01 19:00"
) -> AsyncIterator[Evening]:
    """`start` is the time in UTC. The families live an hour ahead of it in winter."""
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    async with AsyncExitStack() as stack:
        homes = {}
        for name in ("h1", "h2"):
            homes[name] = House(f"invented-token-{name}")
            await stack.enter_async_context(fake_home(homes[name]))
            private(folder / f"home-{name}.token", homes[name].token)
        tables = [TOML.replace("h1", name).format(url=homes[name].url) for name in homes]
        private(folder / "home.toml", "\n".join(tables))
        yield Evening(tls, patch, folder, datetime.fromisoformat(start).replace(tzinfo=UTC), homes)
        assert all(home.refused == 0 for home in homes.values()), "a token of somebody else"
