"""Provider sets of the PR-023 checks. No network, no key, no cost.

serving("tests.evidence.w1-dialogue.doubles:conversation")
"""

import sys
from asyncio import get_running_loop, wait
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.speech.trial import Trial
from addon.v1.providers import Chosen, Open, doubles
from mikrobi.dialogue.prompt import Prompt
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.tts.tone import ToneSynthesizer
from mikrobi.runtime.diagnostics import report
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from tests.integration.interop.scripted import LONG, SHORT, loopback_only, question
from tools.talk import live

STORY = "Volt egyszer egy kis robot. " * 4 + "Itt a vége!"
SILENT = Script(ending=None)  # The recognition service never answers.


def heard(text: str) -> Script:
    return Script((Event(Kind.FINAL, text, 1),))


def scripted(turns: tuple[Script, ...], answers: dict[str, tuple[Step, ...]]) -> Open:
    """One robot. Its turns hear these in order, and the last one repeats."""

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        sys.addaudithook(loopback_only)
        ahead = list(turns)

        def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
            script = ahead.pop(0) if len(ahead) > 1 else ahead[0]
            return ScriptedRecognizer(script, script)

        def answer(prompt: Prompt) -> tuple[Step, ...]:
            return answers[prompt.text]

        gateway = ScriptedGateway(clock, answer)
        yield Chosen(Providers(recognizer, gateway, ToneSynthesizer()), None)

    return opened


TELL = "Mesélj egy kis robotról!"
conversation = scripted(
    (
        heard(question(3)),
        heard(question(31)),
        heard(TELL),  # Cancelled before it is asked.
        heard(TELL),  # Cancelled while the answer plays.
        heard(question(3)),
        heard(TELL),  # Cancelled before it is asked.
        SILENT,
        heard("Jó éjszakát!"),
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
