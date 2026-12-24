"""Everyday questions in the whole server."""

import sqlite3
from pathlib import Path

import pytest

from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.turn.again import NOTHING
from mikrobi.storage.store import FILE
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import again, scripted, turn
from tests.sv_026.ingress import living
from tests.sv_026.test_changes import buttons, confirmed
from tests.sv_032.house import LAMP, configure, fake_home
from tests.sv_032.test_server import ON, asked, propose
from tests.sv_071.test_play import BED, HAT, PLAY
from tests.sv_072.test_server import Parts, calls, captions, equipped

pytestmark = pytest.mark.asyncio
TELL, GO_ON, WHAT = "Mesélj egy mesét!", "Folytasd!", "Mit mondtál?"


@pytest.mark.parametrize("keeps", [True, False])
@pytest.mark.parametrize("reconnects", [False, True])
async def test_a_repetition_leaves_no_trace_and_the_tale_goes_on(
    reconnects: bool,
    keeps: bool,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    prompts: list[Prompt] = []
    parts = Parts("Volt egy róka.", "Elment az erdőbe.")
    said = scripted(prompts, TELL, WHAT, WHAT, GO_ON, reply=parts)
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=said, data=data if keeps else None) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        for _ in range(2):
            robot.log.clear()
            await turn(room, robot)
            assert captions(robot) == ["Volt egy róka."]
            assert robot.last("turn_end")["outcome"] == "ok"
            if reconnects:  # What the robot said last comes back with the conversation.
                assert await again(room, robot) == "context"
        await turn(room, robot)
        assert len(prompts) == 2 and prompts[1].tale and "«Volt egy róka.»" in prompts[1].note
        assert "mondtál" not in prompts[1].context
    if keeps:
        with sqlite3.connect(data / FILE) as file:
            rows = file.execute("SELECT question, answer FROM turns ORDER BY n").fetchall()
        file.close()
        assert rows == [(TELL, "Volt egy róka."), (GO_ON, "Elment az erdőbe.")]


async def test_the_other_household_hears_nothing_of_it(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = scripted([], TELL, WHAT, reply=("Volt egy róka.",))
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await turn(room, robot)
        await turn(room, other)
        assert " ".join(captions(other)) == NOTHING[0]


async def test_the_answer_comes_again_at_the_new_volume(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    both = "Mondd még egyszer hangosabban!"
    said = scripted(prompts, "Mi az a pók?", both, reply=("Egy kis állat.",))
    data = tmp_path / "data"
    async with lab(loopback_tls, monkeypatch, providers=said, data=data) as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        await turn(room, robot)
        assert captions(robot) == ["Egy kis állat."] * 2 and len(prompts) == 1
        assert calls(robot)[-1] == ("volume", {"level": 60})


@pytest.mark.parametrize("quiz", [False, True])
@pytest.mark.parametrize("what", [WHAT, "Mondd még egyszer hangosabban!"])
async def test_a_question_about_a_device_stays_open(
    what: str,
    quiz: bool,
    loopback_tls: Tls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    real_io: None,
) -> None:
    prompts: list[str] = []
    twice = ("Kapcsold be a lámpát!", (propose("turn_on"),))
    play = [(PLAY, (HAT,))] if quiz else []
    providers = asked(prompts, ON, *play, twice, (what, ()), ("Igen.", ()))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data
        ) as room:
            robot = await equipped(room, "status", "volume")
            for _ in range(3 + quiz):
                robot.log.clear()
                await turn(room, robot)
            assert " ".join(captions(robot)) == "A lámpa már ég. Lekapcsoljam?"
            assert len(fake.calls) == 1
            await turn(room, robot)
            assert fake.states[LAMP]["state"] == "off" and len(prompts) == 2 + quiz


async def test_a_riddle_and_a_device_in_one_answer_come_again_together(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_io: None
) -> None:
    both = ("Sapka! Kapcsold be a lámpát!", (BED, propose("turn_on")))
    providers = asked([], ON, (PLAY, (HAT,)), both, (WHAT, ()))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data
        ) as room:
            robot = await equipped(room)
            for _ in range(4):
                robot.log.clear()
                await turn(room, robot)
            said = " ".join(captions(robot))
            assert said.startswith("Ügyes! Négy lába") and said.endswith("Lekapcsoljam?")


@pytest.mark.parametrize("what", ["Hangosabban!", "Mennyi az akkud?"])
async def test_another_order_gives_up_the_question(
    what: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_io: None
) -> None:
    prompts: list[str] = []
    twice = ("Kapcsold be a lámpát!", (propose("turn_on"),))
    providers = asked(prompts, ON, twice, (what, ()), ("Igen.", ("Jó.",)))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(
            loopback_tls, monkeypatch, providers=providers, data=data, home=data
        ) as room:
            robot = await equipped(room, "status", "volume")
            for _ in range(4):
                await turn(room, robot)
            assert fake.states[LAMP]["state"] == "on" and len(prompts) == 3


RIDDLE = "Szereted az almát, ezért: fán nő, piros. Mi az? [[találós|Fán nő, mi az?|alma|nyitott]]"
LIKES = "Jegyezd meg, hogy szeretem az almát!"


async def test_a_fact_forgotten_in_a_riddle_is_not_said_again(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    forget = "Felejtsd el, hogy szeretem az almát!"
    said = asked([], (LIKES, ()), (PLAY, (RIDDLE,)), (forget, ()), (WHAT, ()))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = await equipped(room)
        for _ in range(4):
            robot.log.clear()
            await turn(room, robot)
        assert captions(robot) and "alm" not in " ".join(captions(robot))


@pytest.mark.parametrize("reconnects", ["no", "before", "after"])
async def test_what_the_page_deletes_is_not_said_again(
    reconnects: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    said = asked([], (PLAY, (RIDDLE,)), (WHAT, ()))
    async with living(loopback_tls, monkeypatch, tmp_path / "data", providers=said) as home:
        room, robot = home.room, home.room.robot()
        await room.connect(robot)
        await turn(room, robot)
        if reconnects == "before":  # Deleted while the robot is away.
            old = room.served(robot)
            robot.cut()
            await room.until(lambda: old not in room.listener.connections)
        await home.parent.get("conversations")
        await confirmed(home.parent, **buttons(home.parent)[0])
        if reconnects == "before":
            assert await room.connect(robot, resume=True) == "context"
        if reconnects == "after":
            assert await again(room, robot) == "context"
        robot.log.clear()
        await turn(room, robot)
        assert " ".join(captions(robot)) == NOTHING[0]
