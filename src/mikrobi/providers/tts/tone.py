"""Offline synthesizer double: each letter or digit is a tone, everything else silence."""

from asyncio import sleep
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import numpy as np

from mikrobi.providers.tts.ports import PLAIN, Audio, SpeechError
from mikrobi.providers.tts.text import Segment, Style
from mikrobi.sessions.core.ports import Fence
from mikrobi.sessions.core.session import Session

# 50 ms, so that parts do not line up with 20 or 60 ms packets.
CHAR_SAMPLES = 1200


def tone(char: str) -> bytes:
    """An integer triangle wave from 200 to 600 Hz. Identical on every platform."""
    if not char.isalnum():
        return bytes(2 * CHAR_SAMPLES)
    period = 40 + ord(char) % 80
    phase = np.arange(CHAR_SAMPLES) % period
    wave = np.abs(2 * phase - period) * 16_000 // period - 8_000
    return wave.astype("<i2").tobytes()


class ToneSynthesizer:
    """Follow the Synthesizer contract with no request, slot or cancel dispatch. Ignore style."""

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
        if not session.live(fence):
            raise SpeechError("speech unavailable")
        entered = True

        async def audio() -> AsyncIterator[Audio]:
            for at in range(len(segment.text) + 1):
                await sleep(0)
                if not entered or not session.live(fence):
                    raise SpeechError("speech expired")
                start = at * CHAR_SAMPLES
                if at == len(segment.text):
                    yield Audio(segment.index, start, b"", final=True)
                    return
                if not filler:
                    session.mark(fence, "server_first_synthesis_pcm")
                yield Audio(segment.index, start, tone(segment.text[at]))

        if not filler:
            session.mark(fence, "server_synthesis_requested")
        try:
            yield audio()
        finally:
            entered = False
