"""What the recognizer and the endpoint get to hear."""

import pytest

from mikrobi.dialogue.turn.capture import EARLY_BYTES, NO_SPEECH_SAMPLES, RATE, Capture
from mikrobi.media.endpoint.decide import Endpoint, Endpointer, Heard, Reason
from mikrobi.media.endpoint.hungarian import Kind
from mikrobi.media.input.stream import Audio, Decision
from tests.harness.clock import Clock, settle
from tests.sv_017.doubles import Transcript
from tests.sv_017.rig import MS, SECOND, conversation

pytestmark = pytest.mark.asyncio


async def test_audio_before_the_first_step_of_the_turn_is_kept() -> None:
    async with conversation() as rig:
        rig.ears.text = "Mi újság?"
        rig.listen("manual")
        rig.turn.hear(Audio(0, b"\1\0" * 512, (Decision(0, 512, True),)))
        assert rig.ears.pcm == b""
        tail = Audio(512, b"\2\0" * 600, (Decision(512, 1024, True),))
        rig.turn.stop(tail, (Decision(1024, 1112, True),))
        rig.robot.act("stop", reason="stop", work=rig.robot.work)
        assert (await rig.run())[-1] == "turn_end:ok:idle"
        assert rig.ears.pcm == b"\1\0" * 512 + b"\2\0" * 600
        assert rig.ears.calls == [(1112 * 1_000_000 // 16_000, None)]


async def test_early_audio_is_bounded() -> None:
    async with conversation() as rig:
        rig.listen()
        rig.turn.hear(Audio(0, bytes(EARLY_BYTES), ()))
        with pytest.raises(RuntimeError):
            rig.turn.hear(Audio(EARLY_BYTES // 2, bytes(2), ()))
        rig.robot.act("cancel", reason="button")
        await settle()


async def test_input_after_the_decision_changes_nothing() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        heard = bytes(rig.ears.pcm)
        rig.turn.hear(Audio(0, bytes(640), ()))
        rig.turn.stop()
        assert rig.ears.pcm == heard
        flow = await rig.run()
        assert flow.count("listen_close:endpoint") == 1 and flow[-1] == "turn_end:ok:listen"


async def test_greeting_has_no_upload() -> None:
    async with conversation() as rig:
        rig.greet()
        with pytest.raises(RuntimeError):
            rig.turn.hear(Audio(0, bytes(640), ()))
        await rig.run()


async def test_recognized_words_shorten_the_wait() -> None:
    """A quick phrase that is heard to its end closes earlier than an unheard one."""
    lengths = []
    for partials in ([(600 * MS, "stop")], []):
        async with conversation() as rig:
            rig.ears.partials = partials
            await rig.ask("Stop!")
            lengths.append(rig.wire.samples // 16)
            await rig.run()
    assert lengths[0] <= 1_100 and lengths[1] >= 1_500


async def test_late_words_can_end_the_turn_at_once() -> None:
    async with conversation() as rig:
        rig.ears.partials, rig.ears.lag_us = [(1_120 * MS, "stop")], 500 * MS
        await rig.ask("Stop!")
        assert rig.wire.samples == 1_120 * 16
        await rig.run()


async def test_words_without_voice_are_speech() -> None:
    """A whisper below the VAD must not run into the window for no speech."""
    async with conversation() as rig:
        rig.ears.partials = [(6_500 * MS, "mesélj egy"), (8_200 * MS, "mesélj egy hosszú")]
        rig.ears.text = "Mesélj egy hosszú mesét!"
        rig.listen()
        await rig.hear(12_000)
        assert rig.robot.flow[0] == "listen_close:endpoint"
        assert rig.wire.samples > 8 * 16_000
        assert (await rig.run())[-1] == "turn_end:ok:listen"


async def test_recognizer_learns_voice_and_distance_to_the_reply() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run()
        quiet = rig.talk.quiet_at
        assert quiet is not None
        await rig.clock.advance(1 * SECOND)
        began = rig.clock.now
        await rig.ask("És még?")
        await rig.run()
        (voiced, before), (_, since) = rig.ears.calls
        assert before is None and since is not None
        assert began - quiet <= since <= began - quiet + 60 * MS
        assert 580 * MS <= voiced <= 640 * MS


class Deaf:
    hypothesis = None

    def feed(self, pcm: bytes) -> bool:
        return True

    async def finish(self, *, voiced_us: int, since_reply_us: int | None = None) -> Transcript:
        return Transcript("")


class Undecided(Endpointer):
    def vad(self, start: int, end: int, voiced: bool) -> Endpoint | None:
        return None

    def heard(self, result: Heard) -> Endpoint | None:
        return None


@pytest.mark.parametrize(("run", "speech"), [(2, False), (3, True)])
async def test_clicks_are_not_speech(run: int, speech: bool) -> None:
    clock = Clock()
    capture = Capture(clock, Undecided(), manual=False)
    capture.connect(Deaf())
    end = None
    for index in range(NO_SPEECH_SAMPLES // 512):
        at = index * 512
        window = Decision(at, at + 512, index % 10 < run)
        end = capture.hear(Audio(at, bytes(1024), (window,)))
    assert capture.speech is speech
    assert (end is None) is speech
    assert speech or capture.end == Endpoint(Reason.LIMIT, Kind.EMPTY, NO_SPEECH_SAMPLES, None)


async def test_a_cut_off_reply_counts_as_our_own_sound() -> None:
    async with conversation() as rig:
        await rig.ask("Mi újság?")
        await rig.run(200 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert rig.talk.quiet_at == rig.clock.now


async def test_the_end_of_the_wake_phrase_is_no_speech() -> None:
    capture = Capture(Clock(), Undecided(), manual=False, called=6_560)
    capture.connect(Deaf())
    end = None
    for index in range(NO_SPEECH_SAMPLES // 512):
        at = index * 512
        window = Decision(at, at + 512, index < 12)
        end = capture.hear(Audio(at, bytes(1024), (window,)))
    assert not capture.speech and capture.voiced_samples == 0
    assert end is not None and end.speech_end is None


async def test_a_question_in_one_breath_with_the_wake_phrase_is_speech() -> None:
    capture = Capture(Clock(), Undecided(), manual=False, called=6_560)
    capture.connect(Deaf())
    for index in range(20):
        at = index * 512
        capture.hear(Audio(at, bytes(1024), (Decision(at, at + 512, True),)))
    assert capture.speech and capture.voiced_samples == 7 * 512


@pytest.mark.parametrize(("called", "ended"), [(0, True), (6_560, False)])
async def test_only_the_wake_phrase_may_be_followed_by_a_long_pause(
    called: int, ended: bool
) -> None:
    capture = Capture(Clock(), Endpointer(), manual=False, called=called)
    capture.connect(Deaf())
    end = None
    for index in range(2 * RATE // 512):  # The first 128 ms sound, as on the robot.
        at = index * 512
        window = Decision(at, at + 512, index < 4)
        end = end or capture.hear(Audio(at, bytes(1024), (window,)))
    assert (end is not None) is ended
