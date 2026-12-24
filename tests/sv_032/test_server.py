"""The whole server with a private folder, a fake Home Assistant and two households."""

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from addon.speech.doubles import Step, offline
from addon.v1 import homes, memory
from addon.v1.homes import HomeError, load
from addon.v1.providers import ANSWER, Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.sessions.core.ports import Clock
from mikrobi.storage.store import FILE, StorageError
from mikrobi.tools.home import speech
from mikrobi.tools.home.control import NAME, Hand
from tests.integration.v1.rig import Lab, Tls, lab
from tests.integration.v1.test_talk import again, turn
from tests.sv_032.house import LAMP, TOKEN, TOML, configure, fake_home, private


def asked(prompts: list[str], *turns: tuple[str, Iterable[Step]]) -> Open:
    """What the robot hears in each turn, and what the model answers if it is asked."""
    said, answers = iter([heard for heard, _ in turns]), dict(turns)

    def heard() -> Script:
        return Script((Event(Kind.FINAL, next(said), 1),))

    def answer(prompt: Prompt) -> Iterable[Step]:
        prompts.append(prompt.text)
        return answers[prompt.text]

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        yield Chosen(offline(clock, heard, answer), None)

    return opened


def propose(action: str, device: str = "lámpa") -> ToolCall:
    return ToolCall("1", NAME, {"device": device, "action": action}, "")


ON = ("Kapcsold fel a lámpát!", (propose("turn_on"),))


@pytest.fixture
def real_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk and the fake home work in real time, so virtual time waits for them."""
    running: list[int] = []
    run, io = Hand.run, Lab._io

    async def counted(self: Hand, *args: Any) -> str:
        running.append(1)
        try:
            return await run(self, *args)
        finally:
            running.pop()

    monkeypatch.setattr(Hand, "run", counted)
    monkeypatch.setattr(Lab, "_io", lambda self: asyncio.sleep(0.000_2) if running else io(self))


def captions(robot: Any) -> str:
    return " ".join(str(m["caption"]) for m in robot.log if m.get("type") == "cue")


@pytest.mark.asyncio
async def test_a_light_goes_on_and_back_off(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_io: None
) -> None:
    prompts: list[str] = []
    misheard = ("Kapcsold be a lámpát!", (propose("turn_on"),))
    providers = asked(prompts, ON, misheard, ("Igen.", ()), ("Miért?", (ANSWER,)))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data
        ) as room:
            robot = room.robot()
            await room.connect(robot)
            await turn(room, robot)
            assert fake.states[LAMP]["state"] == "on"
            assert await again(room, robot) == "context"
            assert len(fake.calls) == 1, "a reconnect does nothing"
            await turn(room, robot)
            assert len(fake.calls) == 1
            await turn(room, robot)
            assert fake.states[LAMP]["state"] == "off"
            assert prompts == [ON[0], misheard[0]], "neither a result nor a yes needs the model"
            await turn(room, robot)
            assert prompts[-1] == "Miért?" and len(fake.calls) == 2
    with sqlite3.connect(data / FILE) as file:
        answers = [a for (a,) in file.execute("SELECT answer FROM turns ORDER BY n")]
        outcomes = file.execute("SELECT household, outcome FROM operations").fetchall()
    file.close()
    assert answers == [
        "A lámpa felkapcsolva.",
        "A lámpa már ég. Lekapcsoljam?",
        "A lámpa lekapcsolva.",
        ANSWER,
    ]
    assert outcomes == [("h1", "done")] * 2


@pytest.mark.asyncio
async def test_a_full_disk_is_told_as_such(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_io: None
) -> None:
    def full(*_: object) -> None:
        raise StorageError("SQLITE_FULL")

    lost: list[Any] = []
    monkeypatch.setattr(memory, "report", lambda event, **fields: lost.append((event, fields)))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(
            loopback_tls, monkeypatch, providers=asked([], ON), data=data, home=data
        ) as room:
            robot = room.robot()
            await room.connect(robot)
            (store,) = {kept._store for kept in room.listener.shared.memories.values()}
            monkeypatch.setattr(store, "_transact", full)
            await turn(room, robot)
            assert captions(robot) == speech.UNRECORDED and fake.calls == []
    assert set(map(str, lost)) == {str(("storage_failed", {"error": "SQLITE_FULL"}))}


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 1])
async def test_nothing_happens_without_a_configuration(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, index: int
) -> None:
    """No file at all, and a file that names only the other household."""
    prompts: list[str] = []
    async with fake_home() as fake:
        data = tmp_path / "data"
        if index:
            configure(data, fake.url)
        providers = asked(prompts, (ON[0], (ANSWER,)), ("Igen", ON[1]))
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data, healthy=False
        ) as room:
            robot = room.robot(index)
            await room.connect(robot)
            await turn(room, robot)
            adapter = room.served(robot).adapter
            assert adapter is not None and adapter._talk.tools is None  # type: ignore[attr-defined]
            await room.ask(robot, "manual")
            await room.until(lambda: robot.flow[-1] == "cancel")
        assert fake.reads == 0 and fake.calls == []


@pytest.mark.parametrize(
    ("toml", "word"),
    [
        ("h1 = ", "TOML"),
        ("", "HOUSEHOLD"),
        (TOML.replace("h1", "h7"), "HOUSEHOLD"),
        (TOML + "[h1.more]", "FIELDS"),
        (TOML.replace('"{url}"', "7"), "URL"),
        (TOML.replace("light", "lock"), "KIND"),
        (TOML.replace("light.lamp_one", "lock.lamp_one"), "ENTITY"),
        (TOML.replace("light.lamp_one", "light.a/../b"), "ENTITY"),
        (TOML.replace("max = 80", "max = 101"), "LIMITS"),
        (TOML.replace("min = 18", "min = 25"), "LIMITS"),
        (TOML.replace("min = 18", "min = true"), "LIMITS"),
        (TOML.replace("max = 80", "maximum = 80"), "FIELDS"),
        (TOML.replace("kislámpa", "Fűtés"), "AMBIGUOUS"),
        (TOML.replace('name = "lámpa"', 'name = "?"'), "NAME"),
        ('[h1]\nurl = "{url}"\ndevices = []', "DEVICES"),
    ],
)
def test_a_wrong_file_is_refused_as_a_whole(tmp_path: Path, toml: str, word: str) -> None:
    folder = configure(tmp_path / "data", "http://127.0.0.1:1", toml=toml)
    with pytest.raises(ValueError, match=f"^{word}$"):
        load(folder, frozenset({"h1"}))


def test_the_files_are_private(tmp_path: Path) -> None:
    folder = configure(tmp_path / "data", "http://127.0.0.1:1")
    assert load(folder, frozenset({"h1", "h2"})).keys() == {"h1"}
    for name in ("home.toml", "home-h1.token"):
        (folder / name).chmod(0o640)
        with pytest.raises(HomeError, match="^UNSAFE$"):
            load(folder, frozenset({"h1"}))
        (folder / name).chmod(0o600)
    (folder / "home-h1.token").unlink()
    with pytest.raises(HomeError, match="^TOKEN$"):
        load(folder, frozenset({"h1"}))
    (folder / "home-h1.token").symlink_to(folder / "home.toml")
    with pytest.raises(HomeError, match="^FILE$"):
        load(folder, frozenset({"h1"}))
    (folder / "home.toml").write_bytes(b"\xff")
    with pytest.raises(HomeError, match="^TEXT$"):
        load(folder, frozenset({"h1"}))
    (folder / "home.toml").write_bytes(b"#" * 70_000)
    with pytest.raises(HomeError, match="^SIZE$"):
        load(folder, frozenset({"h1"}))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "token", "word"),
    [
        ("ftp://127.0.0.1", TOKEN, "URL"),
        ("http://me:word@127.0.0.1", TOKEN, "URL"),
        ("http://127.0.0.1/path", TOKEN, "URL"),
        ("http://127.0.0.1:0", TOKEN, "URL"),
        ("http://127.0.0.1", "two words", "TOKEN"),
        ("http://127.0.0.1", "", "TOKEN"),
    ],
)
async def test_a_server_with_a_wrong_file_does_not_start(
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    url: str,
    token: str,
    word: str,
) -> None:
    said: list[Any] = []
    monkeypatch.setattr(homes, "report", lambda event, **fields: said.append((event, fields)))
    data = configure(tmp_path / "data", url, token=token)
    with pytest.raises(ValueError, match=f"^{word}$"):
        async with lab(loopback_tls, monkeypatch, data=data, home=data):
            raise AssertionError
    assert said == [("home_rejected", {"error": word})]


@pytest.mark.asyncio
async def test_more_devices_than_the_model_can_be_told(tmp_path: Path) -> None:
    entry = '[[h1.devices]]\nname = "{0} {1}"\nkind = "light"\nentity = "light.a{1}"\n'
    many = "".join(entry.format("m" * 35, n) for n in range(24))
    data = configure(tmp_path / "data", "", toml="")
    private(data / "home.toml", '[h1]\nurl = "http://127.0.0.1"\n' + many)
    from addon.v1.house import House
    from mikrobi.storage.store import opened

    async with opened(str(data), print) as store:
        with pytest.raises(ValueError, match="^SIZE$"):
            async with homes.opened_homes(data, House(), store):
                raise AssertionError
