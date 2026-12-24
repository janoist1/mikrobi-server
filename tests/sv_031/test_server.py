"""Tales in the whole server: a restart, a lost connection and another household."""

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from addon.speech.doubles import offline
from addon.v1.providers import Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.tts.ports import PLAIN
from mikrobi.providers.tts.text import Segment, Style, Voice, ssml
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_talk import again, scripted, turn

pytestmark = pytest.mark.asyncio
TELL, GO_ON = "Mesélj egy mesét!", "Folytasd!"
TALE = "Volt egy róka. Elindult az erdőbe. Talált egy almát."


async def test_a_tale_goes_on_after_a_restart_and_only_in_its_household(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    data = tmp_path / "data"
    first = scripted(prompts, TELL, reply=(TALE,))
    async with lab(loopback_tls, monkeypatch, providers=first, data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        mine = next(iter(room.listener.shared.memories.values()))
        await room.until(lambda: mine.recent() != ())
        robot.act("cancel", reason="button")
        await room.rest()
        ((_, heard),) = mine.recent()
    assert heard and TALE.startswith(heard) and heard != TALE
    prompts.clear()
    second = scripted(prompts, GO_ON, GO_ON, reply=(TALE,))
    async with lab(loopback_tls, monkeypatch, providers=second, data=data) as room:
        for index in (0, 1):
            robot = room.robot(index)
            await room.connect(robot)
            await turn(room, robot)
    mine_, other = prompts
    assert mine_.tale and f"«{heard}»" in mine_.note
    assert not other.tale and other.note == "" and "róka" not in other.context


@pytest.mark.parametrize("lost", [False, True])
async def test_a_tale_that_was_stopped_in_its_first_pause_goes_on(
    lost: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The robot plays 0.7 s of words, and then 1.5 s of silence."""
    prompts: list[Prompt] = []
    providers = scripted(prompts, TELL, GO_ON, reply=(TALE,))
    async with lab(loopback_tls, monkeypatch, providers=providers, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        await room.run(3 * SECOND // 2)
        if lost:
            assert await again(room, robot) == "context"
        else:
            robot.act("cancel", reason="button")
            await room.rest()
        await turn(room, robot)
        assert prompts[1].tale and "«Volt egy róka.»" in prompts[1].note


async def test_yesterdays_tale_goes_on_after_many_other_turns(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    data, by_name = tmp_path / "data", "Folytasd a tegnapi mesét!"
    for said, turns in (((TELL,), 14), ((by_name,), 1)):
        providers = scripted(prompts, *said, reply=("Volt egy róka.",))
        async with lab(loopback_tls, monkeypatch, providers=providers, data=data) as room:
            robot = room.robot()
            await room.connect(robot)
            for _ in range(turns):
                await turn(room, robot)
    assert prompts[0].tale and not prompts[1].tale
    assert prompts[-1].tale and "«Volt egy róka.»" in prompts[-1].note


class Styled(ToneSynthesizer):
    def __init__(self) -> None:
        self.styles: list[Style] = []

    def speak(self, session, fence, segment, style=PLAIN, *, filler=False):  # type: ignore[no-untyped-def]
        self.styles.append(style)
        return super().speak(session, fence, segment, style, filler=filler)


def styled(voice: Styled, *said: str) -> Open:
    texts = iter(said)

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        made = offline(
            clock, lambda: Script((Event(Kind.FINAL, next(texts), 1),)), lambda _: ("Jó.",)
        )
        yield Chosen(replace(made, synthesizer=voice), None)

    return opened


async def test_the_tempo_survives_a_reconnect_but_not_the_conversation(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    voice, ask = Styled(), "Mi az a pók?"
    said = (ask, "Lassabban!", ask, ask, ask)
    async with lab(loopback_tls, monkeypatch, providers=styled(voice, *said)) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await turn(room, robot)
        await turn(room, robot)
        assert await again(room, robot) == "context"
        await turn(room, robot)
        assert voice.styles[-1] == Style(-10)
        await turn(room, other)
        assert voice.styles[-1] == Style(), "the other household"
        await room.run(121 * SECOND)
        await turn(room, robot)
        assert voice.styles[-1] == Style()


async def test_the_voice_service_gets_the_rate_and_the_pause() -> None:
    text = ssml(Segment(0, "Volt egy róka.", True), Voice("hu-HU-NoemiNeural"), Style(-12, 1_500))
    assert re.search(r"rate='-12%'.*</prosody><break time='1500ms'/>", text)
