"""A riddle in the whole server: the child thinks, pauses inside the answer, and is not cut off."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

import pytest

from addon.speech.doubles import Step, offline
from addon.v1.providers import Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import MS, Lab, Tls, lab
from tests.integration.v1.robot import Robot
from tests.integration.v1.test_talk import again

pytestmark = pytest.mark.asyncio
WORD_MS = 600
RUNG_MS = WORD_MS + 40
"""Where the codec has faded out. How long that takes depends on its build, and the short hold
needs words that reach the end of the voice within 32 ms."""


def heard(*words: tuple[int, str]) -> Script:
    """Each text so far, with the ms of the upload where its last word ends."""
    *before, last = [(at * MS, text) for at, text in words]
    partials = [Event(Kind.PARTIAL, text, at) for at, text in (*before, last)]
    return Script((*partials, Event(Kind.FINAL, last[1], last[0] + 1)))


def told(prompts: list[Prompt], *rounds: tuple[Script, str]) -> Open:
    scripts = iter([script for script, _ in rounds])
    replies = iter([reply for _, reply in rounds if reply])

    def answer(prompt: Prompt) -> Iterable[Step]:
        prompts.append(prompt)
        return (next(replies),)

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        yield Chosen(offline(clock, lambda: next(scripts), answer), None)

    return opened


async def listens(room: Lab, robot: Robot, *steps: int) -> int:
    """Voice and silence in turn, in ms. The silence after them until the server closes."""
    robot.listen()
    for at, ms in enumerate(steps):
        await room.say(robot, ms, voiced=at % 2 == 0)
        assert robot.device.streams["up"] is not None, "cut off"
    began = room.clock.now
    await room.say(robot, 6_000, voiced=False)
    assert robot.device.streams["up"] is None, "still listening"
    waited = (room.clock.now - began) // MS
    await room.finish(robot)
    return waited


async def test_a_child_thinks_about_a_riddle(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    hat = "Fejen ül, de nem madár. Mi az? [[találós|Fejen ül, mi az?|sapka|nyitott]]"
    legs = "Ügyes! Hány lába van két kutyának? [[találós|Hány lába van?|huszonhárom|jó]]"
    providers = told(
        prompts,
        (heard((WORD_MS, "Kérdezz egy találós kérdést!")), hat),
        (heard((WORD_MS, "Várj, gondolkodom")), ""),
        (heard((WORD_MS, "Szerintem egy"), (3_600, "Szerintem egy piros"),
               (6_600, "Szerintem egy piros, várj"), (11_200, "Szerintem egy piros, várj, a kalap")),
         "Majdnem! [[találós|Fejen ül, mi az?|sapka|nyitott]]"),
        (heard((RUNG_MS, "a sapka")), legs),
        (heard((WORD_MS, "húsz"), (2_000 + WORD_MS + RUNG_MS, "huszonhárom")), "Szuper! [[vége|||jó]]"),
        (heard((WORD_MS, "Hány óra van?")), "Öt óra."),
    )  # fmt: skip
    async with lab(loopback_tls, monkeypatch, providers=providers) as room:
        robot = room.robot()
        await room.connect(robot)
        assert 940 <= await listens(room, robot, WORD_MS) <= 1_020
        assert 4_480 <= await listens(room, robot, WORD_MS) <= 4_560
        assert robot.last("turn_end")["outcome"] == "empty"
        assert robot.last("turn_end")["next"] == "listen"
        assert len(prompts) == 1, "it was no answer"
        # The three pauses inside this one answer are longer than all that was allowed before.
        waited = await listens(room, robot, 600, 2_400, 600, 2_400, 600, 4_000, 600)
        assert 2_480 <= waited <= 2_560
        assert robot.last("transcript")["text"] == "Szerintem egy piros, várj, a kalap"
        # The riddle is still known on the next connection.
        assert await again(room, robot) == "context"
        assert 580 <= await listens(room, robot, WORD_MS) <= 660
        assert "Eddig 0 kérdés" in prompts[2].note
        assert 580 <= await listens(room, robot, WORD_MS, 2_000, WORD_MS) <= 660
        assert robot.last("transcript")["text"] == "huszonhárom"
        assert "Eddig 1 kérdés zárult le, ebből 1 jó" in prompts[3].note
        assert 940 <= await listens(room, robot, WORD_MS) <= 1_020
        assert len(prompts) == 5 and prompts[4].note == ""


async def test_the_riddle_of_one_household_changes_nothing_for_another(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    hat = "Mi az? [[találós|Fejen ül, mi az?|sapka|nyitott]]"
    providers = told(
        [],
        (heard((WORD_MS, "Kérdezz egy találós kérdést!")), hat),
        (heard((WORD_MS, "Egy kalap")), "Jó."),
        (heard((WORD_MS, "Egy kalap")), "Nem az. [[találós|Fejen ül, mi az?|sapka|nyitott]]"),
    )
    async with lab(loopback_tls, monkeypatch, providers=providers) as room:
        first, second = room.robot(0), room.robot(1)
        await room.connect(first)
        await room.connect(second)
        await listens(room, first, WORD_MS)
        assert await listens(room, second, WORD_MS) <= 1_020
        assert await listens(room, first, WORD_MS) >= 2_480
