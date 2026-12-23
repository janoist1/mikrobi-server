"""Stalls and endings. Whatever goes wrong, the next turn works at once."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from addon.speech.path import Providers, open_speech
from mikrobi.dialogue.turn.turn import FIRST_AUDIO_US
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.phrases import Source
from mikrobi.providers.asr.turn import FINAL_US
from mikrobi.providers.tts.ports import PLAIN, Audio
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import settle
from tests.integration.speech.rig import Path, generous, talking
from tests.sv_006.test_session import make
from tests.sv_017.rig import MS, SCOPE, SECOND

pytestmark = pytest.mark.asyncio


class Stall:
    """The first parts of a segment, then nothing and no end."""

    def __init__(self, audio: AsyncIterator[Audio], parts: int) -> None:
        self._audio, self._parts = audio, parts

    def __aiter__(self) -> "Stall":
        return self

    async def __anext__(self) -> Audio:
        if not self._parts:
            await asyncio.Event().wait()
        self._parts -= 1
        return await anext(self._audio)


class Stalling(ToneSynthesizer):
    """Two words stop the voice, one before its first sound and one after three letters."""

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
        async with super().speak(session, fence, segment, style, filler=filler) as audio:
            parts = {"Elakad.": 0, "Megakad.": 3}.get(segment.text)
            yield audio if parts is None else Stall(audio, parts)


def stalling_speech(rig: Path, providers: Providers) -> Providers:
    return replace(providers, synthesizer=Stalling())


async def check_next_turn(rig: Path) -> None:
    rig.answer = ("Itt vagyok.",)
    await rig.ask("Hol vagy?")
    assert (await rig.run())[-1] == "turn_end:ok:listen"


def deaf(rig: Path) -> None:
    rig.scripts = [Script(ending=None)]


def silent_model(rig: Path) -> None:
    rig.answer = (None,)


def silent_speech(rig: Path) -> None:
    rig.answer = ("Elakad.",)


@pytest.mark.parametrize(
    ("stall", "limit"),
    [(deaf, FINAL_US), (silent_model, FIRST_AUDIO_US), (silent_speech, FIRST_AUDIO_US)],
)
async def test_stalled_provider_gives_one_visible_timeout(
    stall: Callable[[Path], None], limit: int
) -> None:
    """The provider gets its whole window, and the robot hears of the end right after it."""
    async with talking(stalling_speech) as rig:
        stall(rig)
        await rig.ask("Mi újság?")
        endpoint = rig.markers()["server_endpoint_decided"]
        assert endpoint is not None
        await rig.run(endpoint - 1 + limit - 1 - rig.clock.now)
        assert not any(step.startswith(("cancel", "turn_end")) for step in rig.robot.flow)
        assert "timeouts" not in rig.session.trace.counters
        assert (await rig.run(1))[-1] == "cancel:timeout"
        assert rig.session.trace.counters["timeouts"] == 1
        assert rig.ended
        await check_next_turn(rig)


@pytest.mark.parametrize(
    ("answer", "last", "chars"),
    [
        (("Egy mondat. S", None), "Egy mondat.", 11),
        (("Egy mondat. Elakad.",), "Egy mondat.", 11),
        (("Egy mondat. Megakad.",), "Megakad.", 14),
    ],
)
async def test_stall_inside_the_answer_is_visible_too(
    answer: tuple[str | None, ...], last: str, chars: int
) -> None:
    async with talking(stalling_speech) as rig:
        rig.answer = answer
        await rig.ask("Mi újság?")
        flow = await rig.run()
        assert flow[-2:] == [f"cue:{last}", "cancel:timeout"]
        assert rig.robot.played("answer") == [chars * 1200 // 480 * 480]
        assert rig.session.trace.counters["timeouts"] == 1
        await check_next_turn(rig)


async def test_no_turn_leaves_anything_behind() -> None:
    before = asyncio.all_tasks()
    async with talking() as rig:
        audio = asyncio.all_tasks() - before - {rig.session._pump}
        for index in range(24):
            rig.answer = ("Első mondat. ", 300 * MS, "Második mondat.")
            if index % 4 == 0:
                rig.greet()
            elif index % 4 == 1:
                await rig.ask("Mi újság?", mode="manual")
            elif index % 4 == 2:
                rig.answer = ("Egy. ", None)
                await rig.ask("Mi újság?")
            else:
                rig.listen()
                await rig.hear(200, voiced=True)
            await rig.run(index * 97 * MS)
            if not rig.ended:
                rig.robot.act("cancel", reason="button")
            await rig.run(0)
            rig.at_rest(before | audio)
        await check_next_turn(rig)


async def test_cancel_reaches_the_model_only_while_it_works() -> None:
    async with talking() as rig:
        for answer, working in ((("Egy mondat. S", None), True), (("Egy mondat.",), False)):
            rig.answer = answer
            await rig.ask("Mesélj!")
            await rig.run(200 * MS)
            assert rig.robot.flow[-1] == "cue:Egy mondat."
            rig.robot.act("cancel", reason="button")
            await rig.run(0)
            assert rig.ended and rig.robot.flow[-1] == "cancelled"
            assert ("server_model_cancel_dispatched" in rig.markers()) == working
        await check_next_turn(rig)


async def open_only(rig: Path) -> None:
    rig.listen()


async def capture(rig: Path) -> None:
    rig.listen()
    await rig.hear(100, voiced=True)
    assert rig.robot.uploading


async def model_wait(rig: Path) -> None:
    rig.answer = (None,)
    await rig.ask("Mi újság?")
    assert (await rig.run(SECOND))[-1] == "reply_begin:answer"


async def filler(rig: Path) -> None:
    rig.answer = (None,)
    await rig.ask("Mi újság?")
    flow = await rig.run(2_700 * MS)
    assert flow[-2] == "media_begin:filler" and rig.robot.played("filler")[0] > 0


async def playback(rig: Path) -> None:
    rig.answer = ("Ez egy hosszú mondat. És", None)
    await rig.ask("Mi újság?")
    flow = await rig.run(200 * MS)
    assert flow[-1] == "cue:Ez egy hosszú mondat." and rig.robot.played("answer")[0] > 0


@pytest.mark.parametrize("error", [EOFError, asyncio.CancelledError])
@pytest.mark.parametrize("phase", [open_only, capture, model_wait, filler, playback])
async def test_errors_leave_as_they_are_after_a_full_join(
    phase: Callable[[Path], Awaitable[None]], error: type[BaseException]
) -> None:
    before, rig = asyncio.all_tasks(), Path()
    with pytest.raises(error):
        async with talking(rig=rig):
            await phase(rig)
            raise error
    await settle()
    assert asyncio.all_tasks() == before and rig.clock.pending == 0
    assert not rig.session._active and rig.session._dispatch == {}


async def test_only_a_device_with_its_own_phrases_gets_a_path() -> None:
    demo, rig = make(Path().robot, Path().clock, demo=True), Path()
    foreign = Source(1, ("Holdvirág",), replace(SCOPE, household="other"))
    for session, phrases in ((demo, ()), (rig.session, (foreign,))):
        with pytest.raises(ValueError):
            providers = replace(rig.providers(), phrases=phrases)
            async with open_speech(session, rig.clock, providers, generous(rig.clock)):
                pytest.fail("opened")
