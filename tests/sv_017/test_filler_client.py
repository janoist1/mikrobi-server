"""Withdrawing a filler from the real SV-015 client costs neither the turn nor the slot."""

import pytest

from mikrobi.dialogue.turn.ports import Voice
from mikrobi.dialogue.turn.speech import Filler, Line, Signal, Speaker
from mikrobi.providers.tts.ports import PLAIN, SpeechError
from mikrobi.providers.tts.text import Segment, Segmenter
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import settle
from tests.sv_015.test_azure import Rig, rig
from tests.sv_015.wire import HELLO, Wire, idle
from tests.sv_017.rig import SECOND, V1
from tests.sv_017.rig import Rig as Conversation

pytestmark = pytest.mark.asyncio
__all__ = ["rig"]


@pytest.mark.parametrize("stage", ["connect", "headers", "first", "body"])
async def test_withdrawn_filler(rig: Rig, stage: str) -> None:
    stalled, answer = Wire(), Wire()
    rig.wires(None if stage == "connect" else stalled, answer)
    signal, heard = Signal(), bytearray()
    phrase = Segment(0, "Várj.", True)
    filler = Filler([phrase], V1(Conversation(), 1), signal)
    line = Line(HELLO)

    async def work(fence: Fence) -> str:
        voice = Voice(Segmenter, rig.tts, SpeechError)
        speaker = Speaker(rig.run.session, rig.clock, fence, voice, signal, PLAIN)
        speaker.fill(filler)
        await signal.until(lambda: filler.over)
        speaker.request(line)
        await signal.until(line.answered)
        assert line.parts is not None
        while not (part := await anext(line.parts)).final:
            heard.extend(part.pcm)
        line.done = True
        signal.notify()
        return "end"

    rig.run.session.start(1, work, "cancel")
    await rig.clock.advance(1_000)
    if stage in ("first", "body"):
        stalled.headers()
        if stage == "body":
            stalled.body(b"\1\2\3\4")
        await settle()
    filler.withdraw()
    await settle()
    answer.reply(b"\6\7")
    await rig.clock.advance(20 * SECOND)  # Past every window of the client.
    assert heard == b"\6\7" and rig.run.peer.sent == ["end"]
    assert idle(rig.tts) and stalled.aborts == (stage != "connect")
