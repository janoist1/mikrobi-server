"""Provider sets of the PR-023 checks. No network, no key, no cost.

serving("tests.evidence.w1-dialogue.doubles:conversation")

The recognizer gives the text of a turn only if the clip of that turn arrived. A clip of
write_clip() is known by its rhythm: the length of each burst and of each pause.
"""

import sys
from array import array
from asyncio import get_running_loop, wait
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from itertools import groupby

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.speech.trial import Trial
from addon.v1.providers import Chosen, Open, doubles
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import BYTES_PER_MS, ENDED, Emit, Event, Kind, Recognizer
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.runtime.diagnostics import report
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from tests.integration.interop.scripted import (
    FIXTURES,
    LETTER_MS,
    LONG,
    RATE,
    SHORT,
    loopback_only,
    question,
)
from tools.talk import live

STORY = "Volt egyszer egy kis robot. " * 4 + "Itt a vége!"


WINDOW_MS = 10
QUIET_MS = 60  # After the last burst. Shorter than any pause.
LOUD = 2_000  # The clip has 8,000.


def rhythm(fixture: int) -> list[int]:
    """Milliseconds of burst, pause, burst and so on, as write_clip() makes them."""
    entry = FIXTURES[fixture]
    bursts = [len(words) * LETTER_MS for words in entry["prompt"]]
    pairs = zip(bursts, [*entry["pauses_ms"], 0], strict=True)
    return [length for pair in pairs for length in pair][:-1]


def measured(pcm: bytes) -> list[int]:
    """The same of an upload, without the silence before and after it."""
    samples, size = array("h", pcm), RATE * WINDOW_MS // 1_000
    windows = [samples[at : at + size] for at in range(0, len(samples) - size + 1, size)]
    loud = [sum(map(abs, window)) > LOUD * size for window in windows]
    runs = [(voiced, sum(WINDOW_MS for _ in run)) for voiced, run in groupby(loud)]
    lengths = [length for _, length in runs]
    return lengths[not (runs and runs[0][0]) : len(runs) - (not (runs and runs[-1][0]))]


class Listener:
    """A Recognizer. `cut` is for an upload that the button ends within the clip."""

    def __init__(self, text: str, fixture: int, *, cut: bool = False) -> None:
        self._text, self._expected, self._cut = text, rhythm(fixture), cut
        self._emit: Emit | None = None
        self._pcm = b""
        self._said = False

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        self._emit, self._pcm, self._said = emit, b"", False

    async def write(self, pcm: bytes) -> None:
        self._pcm += pcm
        quiet = not measured(self._pcm[-QUIET_MS * BYTES_PER_MS :])
        if quiet and not self._cut:
            self._answer()

    async def end(self) -> None:
        self._answer()
        if self._emit is not None:
            self._emit(ENDED)

    def close(self) -> None:
        self._emit = None

    def _answer(self) -> None:
        if self._emit is not None and not self._said and self._fits(measured(self._pcm)):
            self._said = True
            reached_ms = len(self._pcm) // BYTES_PER_MS - (0 if self._cut else QUIET_MS)
            self._emit(Event(Kind.FINAL, self._text, reached_ms * 1_000))

    def _fits(self, found: list[int]) -> bool:
        """Within one letter, because the codec smears the edges."""
        expected = self._expected[: len(found)] if self._cut else self._expected
        return (
            bool(found)
            and len(found) == len(expected)
            and all(abs(a - b) <= LETTER_MS for a, b in zip(found, expected, strict=True))
        )


type Turn = Callable[[], Recognizer]


def heard(text: str, fixture: int, *, cut: bool = False) -> Turn:
    return lambda: Listener(text, fixture, cut=cut)


def scripted(turns: tuple[Turn, ...], answers: dict[str, tuple[Step, ...]]) -> Open:
    """One robot. Its turns hear these in order, and the last one repeats."""

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        sys.addaudithook(loopback_only)
        ahead = list(turns)

        def recognizer(session: Session, clock: Clock, fence: Fence) -> Recognizer:
            return (ahead.pop(0) if len(ahead) > 1 else ahead[0])()

        def answer(prompt: Prompt) -> tuple[Step, ...]:
            return answers[prompt.text]

        gateway = ScriptedGateway(clock, answer)
        yield Chosen(Providers(recognizer, gateway, ToneSynthesizer()), None)

    return opened


def unanswered() -> Recognizer:
    """The recognition service never answers."""
    return ScriptedRecognizer(Script(ending=None))


TELL = "Mesélj egy kis robotról!"
conversation = scripted(
    (
        heard(question(3), 3),
        heard(question(31), 31),
        unanswered,  # Cancelled before anything is said.
        heard(TELL, 31, cut=True),  # The button ends it. Cancelled while the answer plays.
        heard(question(3), 3),
        unanswered,  # Cancelled before anything is said.
        unanswered,
        heard("Jó éjszakát!", 3),
    ),
    {question(3): (SHORT,), question(31): (LONG,), TELL: (STORY,)},
)


@asynccontextmanager
async def capped(clock: Clock) -> AsyncIterator[Chosen]:
    """The doubles inside a trial of one turn, with the report lines of the live set."""
    sys.addaudithook(loopback_only)
    trial = Trial(
        clock,
        turns=1,
        length_us=60_000_000,
        recognized_us=60_000_000,
        synthesized_chars=1_000,
    )
    announcing = get_running_loop().create_task(live._announce(clock, trial))
    async with doubles(clock) as chosen:
        try:
            yield Chosen(chosen.providers, trial)
        finally:
            announcing.cancel()
            await wait({announcing})
            counts = {"turns": 1, "recognized_ms": 36_000, "synthesized_chars": 1_000}
            report("trial_closed", reason="limit", model_units="unknown", **counts)
