"""The double keeps the contract that the turn and the paced output rely on."""

from collections.abc import AsyncIterator
from hashlib import sha256

import pytest

from mikrobi.providers.tts.ports import Speech, SpeechError, Synthesizer
from mikrobi.providers.tts.text import Segment, Segmenter
from mikrobi.providers.tts.tone import CHAR_SAMPLES, ToneSynthesizer, tone
from mikrobi.sessions.core.ports import Fence
from tests.harness.clock import Clock, settle
from tests.sv_015.wire import HELLO, Run

pytestmark = pytest.mark.asyncio


async def test_tones_are_exact_and_deterministic() -> None:
    clock = Clock()
    run = Run(clock)
    async with run.session.open():
        run.begin(ToneSynthesizer(), HELLO, Segment(1, "a b", True))
        await settle()
    counts = [(p.segment, p.sample, p.final) for p in run.parts]
    assert counts == [
        *((0, n * CHAR_SAMPLES, n == 5) for n in range(6)),
        *((1, n * CHAR_SAMPLES, n == 3) for n in range(4)),
    ]
    assert run.pcm == b"".join(map(tone, "Szia.a b"))
    assert not any(tone(".")) and len(set(map(tone, "Szia"))) == 4
    assert (
        sha256(run.pcm).hexdigest()
        == "539e7f9de21cade4d7aa096b6eac7e3e91b6df2f7fc5b0dcecf7a9327901588b"
    )
    marks = run.marks()
    assert marks["requested"] == marks["pcm"] == 1 and run.peer.sent == ["end"]


async def test_filler_and_foreign_fence() -> None:
    clock, tts = Clock(), ToneSynthesizer()
    run, other = Run(clock), Run(clock)
    async with run.session.open():
        run.begin(tts, filler=True)
        with pytest.raises(SpeechError, match="^speech unavailable$"):
            async with tts.speak(other.session, run.fence, HELLO):
                pass
        await settle()
    assert run.pcm and run.marks()["requested"] is None and run.marks()["pcm"] is None


async def test_retired_stream_gets_no_tone() -> None:
    run = Run(Clock())

    async def work(fence: Fence) -> str:
        stream = run.session.stream(fence, 2)
        async with ToneSynthesizer().speak(run.session, stream, HELLO) as audio:
            await anext(audio)
            assert run.session.retire(stream)
            with pytest.raises(SpeechError, match="^speech expired$"):
                await anext(audio)
        return "end"

    async with run.session.open():
        run.session.start(1, work, "cancel")
        await settle()
    assert run.peer.sent == ["end"]


async def test_abort_and_exit_end_the_tones() -> None:
    clock, tts = Clock(), ToneSynthesizer()
    run = Run(clock)
    kept: list[AsyncIterator[object]] = []

    async def work(fence: Fence) -> str:
        speech: Speech = tts.speak(run.session, fence, HELLO)
        async with speech as audio:
            kept.append(audio)
            assert (await anext(audio)).sample == 0
        with pytest.raises(SpeechError, match="^speech expired$"):
            await anext(audio)
        return "end"

    async with run.session.open():
        run.session.start(1, work, "cancel")
        await settle()
        assert run.peer.sent == ["end"]
        run.gate.clear()
        fence = run.begin(tts, turn=2)
        await settle()
        assert run.session.peer_cancel(fence, "ack")
        await settle()
        assert len(run.parts) == 1 and run.peer.sent == ["end", "ack"]


async def test_reply_text_becomes_one_sample_stream() -> None:
    """The adapter that the turn will write: segments in, plain PCM chunks out."""
    run = Run(Clock())
    tts: Synthesizer = ToneSynthesizer()
    deltas = ["Ma 20", "26. dec", "ember 22. van. A", "z ára 3,", "5 euró. Jó?"]
    spoken: list[str] = []
    packets: list[bytes] = []

    async def pcm(fence: Fence) -> AsyncIterator[bytes]:
        segmenter = Segmenter()
        for delta in [*deltas, None]:
            for segment in segmenter.finish() if delta is None else segmenter.feed(delta):
                spoken.append(segment.text)
                async with tts.speak(run.session, fence, segment) as audio:
                    async for part in audio:
                        yield part.pcm

    async def work(fence: Fence) -> str:
        pending = b""
        async for chunk in pcm(fence):
            pending += chunk
            while len(pending) >= 2880:
                packets.append(pending[:2880])
                pending = pending[2880:]
        packets.append(pending)
        return "end"

    async with run.session.open():
        run.session.start(1, work, "cancel")
        await settle()
    assert spoken == ["Ma 2026. december 22. van.", "Az ára 3,5 euró.", "Jó?"]
    assert b"".join(packets) == b"".join(tone(char) for text in spoken for char in text)
