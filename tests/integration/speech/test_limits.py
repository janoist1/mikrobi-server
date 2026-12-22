"""Stalls, trial limits and endings. Whatever goes wrong, the next turn works at once."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from addon.speech.doubles import ScriptedGateway
from addon.speech.path import Providers, Trial, open_speech
from mikrobi.dialogue.turn.turn import FIRST_AUDIO_US
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.phrases import Source
from mikrobi.providers.asr.turn import FINAL_US
from mikrobi.providers.gateway.client import GatewayError
from mikrobi.providers.tts.ports import PLAIN, Audio
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import settle
from tests.integration.speech.rig import LONG, Path, Wire, talking
from tests.sv_006.test_session import make
from tests.sv_017.rig import MS, SCOPE, SECOND

pytestmark = pytest.mark.asyncio


class Stalling(ToneSynthesizer):
    """Accepts the request for an answer with this word and never sends its audio."""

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
        async def silent() -> AsyncIterator[Audio]:
            await asyncio.Event().wait()
            yield Audio(0, 0, b"")

        async with super().speak(session, fence, segment, style, filler=filler) as audio:
            yield silent() if "Elakad" in segment.text else audio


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
    async with talking(arrange=stalling_speech) as rig:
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


@pytest.mark.parametrize("answer", [("Egy mondat. S", None), ("Egy mondat. Elakad.",)])
async def test_stall_inside_the_answer_is_visible_too(answer: tuple[str | None, ...]) -> None:
    async with talking(arrange=stalling_speech) as rig:
        rig.answer = answer
        await rig.ask("Mesélj!")
        flow = await rig.run()
        assert flow[-2:] == ["cue:Egy mondat.", "cancel:timeout"]
        assert rig.robot.played("answer") == [len("Egy mondat.") * 1200 // 480 * 480]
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


async def test_the_scripted_gateway_refuses_like_the_real_one() -> None:
    async with talking() as rig:
        await check_next_turn(rig)
        rig.listen()
        model = ScriptedGateway(rig.clock, lambda _: ("Szia!",))
        old, heard = rig.prompts[0], list[str]()

        def accept(_: Fence, text: str) -> bool:
            heard.append(text)
            return True

        for fence in (old.fence, rig.fence):
            with pytest.raises(GatewayError):
                await model.stream(rig.session, fence, old, accept)
        assert heard == []
        with pytest.raises(GatewayError):
            mine = replace(old, fence=rig.fence)
            await model.stream(rig.session, rig.fence, mine, lambda *_: False)
        rig.robot.act("cancel", reason="button")
        await rig.run(0)


async def test_a_turn_that_never_started_is_not_charged() -> None:
    async with talking(Trial(1, SECOND * 3_600)) as rig:
        with pytest.raises(RuntimeError):
            rig.speech.greet(7, Wire(rig, 7))
        await check_next_turn(rig)


async def test_trial_admits_its_turns_and_no_more() -> None:
    async with talking(Trial(2, SECOND * 3_600)) as rig:
        rig.greet()
        await rig.run()
        assert not rig.speech.over
        await rig.ask("Mi újság?")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.speech.over
        await check_refused(rig)


@pytest.mark.parametrize("early", [1, 0])
async def test_trial_ends_at_its_length(early: int) -> None:
    async with talking(Trial(10, 5 * SECOND)) as rig:
        await rig.run(5 * SECOND - early)
        if early:
            await check_next_turn(rig)
        await check_refused(rig)


async def check_refused(rig: Path) -> None:
    """The robot is told, and no provider is asked."""
    asked, rig.scripts = len(rig.prompts), [Script()]
    rig.listen()
    await rig.hear(1_000, voiced=True)
    assert await rig.run() == ["cancel:timeout"]
    assert len(rig.prompts) == asked and rig.scripts == [Script()]
    rig.greet()
    assert await rig.run() == ["cancel:timeout"]


@pytest.mark.parametrize("limits", [(0, 1), (1, 0), (True, 1), (1, 1.5)])
async def test_trial_needs_limits(limits: tuple[int, int]) -> None:
    with pytest.raises(ValueError):
        Trial(*limits)


async def test_errors_leave_as_they_are_after_a_full_join() -> None:
    for error in (EOFError, asyncio.CancelledError):
        for at in (100, 1_600, 1_900):
            before, rig = asyncio.all_tasks(), Path()
            with pytest.raises(error):
                async with talking(rig=rig):
                    rig.listen()
                    await rig.hear(at, voiced=True)
                    raise error
            await settle()
            assert asyncio.all_tasks() == before and rig.clock.pending == 0
            assert not rig.session._active


async def test_only_a_device_with_its_own_phrases_gets_a_path() -> None:
    demo, rig = make(Path().robot, Path().clock, demo=True), Path()
    foreign = Source(1, ("Holdvirág",), replace(SCOPE, household="other"))
    for session, phrases in ((demo, ()), (rig.session, (foreign,))):
        with pytest.raises(ValueError):
            providers = replace(rig.providers(), phrases=phrases)
            async with open_speech(session, rig.clock, providers, LONG):
                pytest.fail("opened")
