"""One budget for the whole trial. No provider gets more than it allows."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from addon.speech.path import Providers, Trial
from addon.speech.trial import SENDS
from mikrobi.metrics.trace import SPEECH
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.tts.ports import PLAIN, Audio, SpeechError
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session
from tests.harness.clock import Clock
from tests.integration.speech.rig import Path, Wire, generous, talking, words
from tests.sv_017.rig import MS, SECOND

pytestmark = pytest.mark.asyncio
OK = "turn_end:ok:listen"


async def ask(rig: Path) -> str:
    await rig.ask("Mi újság?")
    return (await rig.run())[-1]


async def check_refused(rig: Path) -> None:
    """The robot is told, no provider is asked and no packet is decoded."""
    asked, rig.scripts = len(rig.prompts), [Script()]
    for start in (rig.listen, rig.greet):
        start()
        assert not rig.session.live(rig.fence), "refused too late"
        if start == rig.listen:
            rig.speak(voiced=True)
            await rig.hear(1_000, voiced=True)
        assert await rig.run() == ["cancel:timeout"]
        assert rig.wire.packets == 0 and rig.markers().keys().isdisjoint(SPEECH)
    assert len(rig.prompts) == asked and rig.scripts == [Script()]


async def test_a_reconnect_does_not_renew_the_turns() -> None:
    clock = Clock()
    trial = generous(clock, turns=2)
    for left in (1, 0):
        async with talking(rig=Path(clock), trial=trial) as rig:
            assert not rig.speech.over
            assert await ask(rig) == OK
            assert trial.turns_left == left
    async with talking(rig=Path(clock), trial=trial) as rig:
        assert rig.speech.over
        await check_refused(rig)
        assert trial.turns_left == 0


async def test_a_reconnect_does_not_renew_the_length() -> None:
    clock = Clock()
    trial = generous(clock, length_us=30 * SECOND)
    async with talking(rig=Path(clock), trial=trial) as rig:
        assert await ask(rig) == OK
    async with talking(rig=Path(clock), trial=trial) as rig:
        await rig.run(30 * SECOND - 1 - clock.now)
        assert await ask(rig) == OK, "a turn that runs may finish"
        await check_refused(rig)


async def test_the_length_ends_at_its_limit() -> None:
    rig = Path()
    async with talking(rig=rig, trial=generous(rig.clock, length_us=5 * SECOND)):
        await rig.run(5 * SECOND)
        await check_refused(rig)


async def test_a_turn_is_charged_before_any_provider_is_asked() -> None:
    rig, seen = Path(), list[int]()
    trial = generous(rig.clock, turns=5)

    def recognizer(*_: object) -> ScriptedRecognizer:
        seen.append(trial.turns_left)
        return ScriptedRecognizer(words("Mi újság?"))

    async with talking(lambda _, p: replace(p, recognizer=recognizer), rig, trial):
        with pytest.raises(RuntimeError):
            rig.speech.greet(7, Wire(rig, 7))
        assert trial.turns_left == 5, "a turn that never started"
        assert await ask(rig) == OK
    assert seen == [4]


async def used(rig: Path, trial: Trial, scenario: Callable[[Path], object]) -> tuple[int, int]:
    audio, chars = trial.recognized_us_left, trial.synthesized_chars_left
    async with talking(rig=rig, trial=trial):
        await scenario(rig)  # type: ignore[misc]
    return audio - trial.recognized_us_left, chars - trial.synthesized_chars_left


async def test_recognized_audio_is_bounded_to_the_sample() -> None:
    rig = Path()
    need, _ = await used(rig, generous(rig.clock), ask)
    assert need == len(rig.uploaded) * 20 * MS
    for limit, ending in ((need, OK), (need - 1, "cancel:timeout")):
        rig, heard = Path(), bytearray()

        class Listening(ScriptedRecognizer):
            async def write(self, pcm: bytes, heard: bytearray = heard) -> None:
                heard.extend(pcm)
                await super().write(pcm)

        def arrange(rig: Path, providers: Providers, made: type = Listening) -> Providers:
            return replace(providers, recognizer=lambda *_: made(words("Mi újság?")))

        async with talking(arrange, rig, generous(rig.clock, recognized_us=limit)):
            rig.ears.text = "Mi újság?"
            rig.listen()
            await rig.hear(600, voiced=True)
            await rig.hear(4_000)
            assert (await rig.run())[-1] == ending
            assert len(heard) * 1_000 // 32 <= limit
            await check_refused(rig)


async def test_a_retry_of_the_recognition_is_charged_again() -> None:
    rig = Path()

    async def mumble(rig: Path) -> None:
        rig.scripts = [Script()]
        rig.listen()
        await rig.hear(2_000, voiced=True)
        await rig.hear(4_000)
        assert (await rig.run())[-1] == "turn_end:empty:listen"

    assert await used(rig, generous(rig.clock), mumble) == (2 * len(rig.uploaded) * 20 * MS, 0)


@pytest.mark.parametrize(
    ("spare", "ending"), [(0, OK), (-1, "cancel:timeout")], ids=["fits", "too_long"]
)
async def test_synthesized_text_is_bounded_to_the_character(spare: int, ending: str) -> None:
    rig, texts = Path(), ("Ma napos idő lesz.", "Vigyél sapkát!")
    trial = generous(rig.clock, synthesized_chars=SENDS * len("".join(texts)) + spare)
    async with talking(rig=rig, trial=trial):
        rig.answer = (" ".join(texts),)
        assert await ask(rig) == ending
        assert f"cue:{texts[0]}" in rig.robot.flow
        assert trial.synthesized_chars_left == (0 if spare == 0 else SENDS * len(texts[1]) - 1)
        await check_refused(rig)


async def test_a_greeting_beyond_the_text_limit_fails_visibly() -> None:
    rig = Path()
    async with talking(rig=rig, trial=generous(rig.clock, synthesized_chars=3)):
        rig.greet()
        assert (await rig.run())[-1].startswith("turn_end:failed")
        await check_refused(rig)


async def test_only_a_refused_request_of_synthesis_is_free() -> None:
    class Busy(ToneSynthesizer):
        refusals = 3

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
            if self.refusals:
                self.refusals -= 1
                raise SpeechError("speech busy")
            async with super().speak(session, fence, segment, style, filler=filler) as audio:
                yield audio
                if "Hiba" in segment.text:
                    session._fail(fence)
                    raise SpeechError("speech failed")

    rig, busy = Path(), Busy()
    trial = generous(rig.clock, synthesized_chars=1_000)
    async with talking(lambda _, p: replace(p, synthesizer=busy), rig, trial):
        rig.answer = ("Napos idő.",)
        assert await ask(rig) == OK
        assert busy.refusals == 0 and trial.synthesized_chars_left == 1_000 - SENDS * 10
        rig.answer = ("Hiba.",)
        assert await ask(rig) == "cancel:timeout"
        assert trial.synthesized_chars_left == 1_000 - SENDS * 15


@pytest.mark.parametrize("name", ["turns", "length_us", "recognized_us", "synthesized_chars"])
@pytest.mark.parametrize("value", [0, -1, True, 1.5])
async def test_every_limit_is_a_positive_number(name: str, value: int) -> None:
    with pytest.raises(ValueError):
        generous(Clock(), **{name: value})
