"""What the real client of SV-015 writes to its connection, against what the trial charges."""

import pytest

from addon.speech.trial import SENDS, MeteredSynthesizer
from mikrobi.providers.tts.ports import SpeechError
from mikrobi.providers.tts.text import Segment
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.integration.speech.rig import generous
from tests.sv_015.test_azure import Rig, rig
from tests.sv_015.wire import Wire

pytestmark = pytest.mark.asyncio
__all__ = ["rig"]
TEXT = "Szia."


def written(*wires: Wire) -> int:
    """Characters of text, not of markup."""
    return len(TEXT) * sum(r.count(TEXT.encode()) for wire in wires for r in wire.requests)


@pytest.mark.parametrize(("limit", "segments"), [(20, 2), (19, 1)], ids=["fits", "too_long"])
async def test_text_sent_twice_stays_within_the_limit(rig: Rig, limit: int, segments: int) -> None:
    """The worst case: the connection drops after every first request."""
    trial = generous(rig.clock, synthesized_chars=limit)
    wires = one, two, three = Wire(), Wire(), Wire()
    rig.wires(*wires)
    speech = [Segment(index, TEXT, True) for index in range(3)]
    rig.run.begin(MeteredSynthesizer(rig.tts, trial), *speech)
    await settle()
    one.drop()
    await settle()
    two.reply(b"\1\2")
    await settle()
    if segments == 2:
        two.drop()
        await settle()
        three.reply(b"\3\4")
        await settle()
    assert rig.run.pcm == b"\1\2\3\4"[: 2 * segments]
    assert written(*wires) == segments * SENDS * len(TEXT) <= limit
    assert trial.synthesized_chars_left == limit - written(*wires) and trial.over
    assert rig.run.peer.sent == ["cancel"], "the segment beyond the trial was not refused"


@pytest.mark.parametrize("cause", ["rejected", "dropped"])
async def test_a_failed_request_stays_charged(rig: Rig, cause: str) -> None:
    """It fails before any audio, like a refusal, but the provider has the text."""
    trial = generous(rig.clock, synthesized_chars=100)
    wires = one, two, _ = Wire(), Wire(), Wire()
    rig.wires(*wires)
    fence = rig.run.begin(MeteredSynthesizer(rig.tts, trial), Segment(0, TEXT, True))
    await settle()
    if cause == "rejected":
        one.headers("500 No")
    else:
        one.drop()
        await settle()
        two.drop()
    await settle()
    assert not rig.run.session.live(fence) and rig.run.parts == []
    assert 0 < written(*wires) <= 100 - trial.synthesized_chars_left == SENDS * len(TEXT)


async def test_a_refusal_of_the_next_segment_frees_nothing(rig: Rig) -> None:
    """Raised where the audio of this one is read, with a live fence and its text sent."""
    trial, wire, left = generous(rig.clock, synthesized_chars=100), Wire(), list[int]()
    rig.wires(wire)
    speech = MeteredSynthesizer(rig.tts, trial)

    async def work(fence: Fence) -> str:
        with pytest.raises(SpeechError):
            async with speech.speak(rig.run.session, fence, Segment(0, TEXT, True)):
                raise SpeechError("speech busy")
        assert rig.run.session.live(fence)
        left.append(trial.synthesized_chars_left)
        return "end"

    rig.run.session.start(1, work, "cancel")
    await settle()
    wire.reply(b"\1\2")
    await settle()
    assert left == [100 - SENDS * len(TEXT)]
