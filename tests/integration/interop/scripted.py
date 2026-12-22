"""Provider sets of the interop server, and the clips that the robots speak.

    serving("tests.integration.interop.scripted:varied")

The questions are prompts of the synthetic corpus. A clip has their rhythm and no speech: a
burst for each word group with the pauses of the fixture. The recognizer is a double, so it
answers with the text that belongs to the upload, whatever arrives.
"""

import json
import re
import struct
import sys
import wave
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.v1.providers import Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.principals import DevicePrincipal
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.tts.tone import CHAR_SAMPLES, ToneSynthesizer
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from tools.gates.network import require_address, require_loopback

CORPUS = Path(__file__).resolve().parents[3] / "contracts/metrics/corpus.v1.json"
FIXTURES = {entry["id"]: entry for entry in json.loads(CORPUS.read_text())["fixtures"]}
RATE = 16_000
LETTER_MS = 40


def question(fixture: int) -> str:
    return " ".join(FIXTURES[fixture]["prompt"])


def write_clip(path: Path, fixture: int) -> Path:
    entry = FIXTURES[fixture]
    samples: list[int] = []
    for index, words in enumerate(entry["prompt"]):
        if index:
            samples += [0] * (entry["pauses_ms"][index - 1] * RATE // 1000)
        count = len(words) * LETTER_MS * RATE // 1000
        samples += [8_000 if at // 20 % 2 else -8_000 for at in range(count)]  # 400 Hz
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, RATE, 0, "NONE", ""))
        file.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return path


def played(*answers: str) -> int:
    """The samples of these answers at 24 kHz. The tone voice knows nothing but the length of a
    sentence, and the space between two sentences is not spoken."""
    sentences = [part for text in answers for part in re.split(r"(?<=[.!?]) ", text)]
    return sum(map(len, sentences)) * CHAR_SAMPLES


def loopback_only(event: str, args: tuple[object, ...]) -> None:
    """The audit hook of the test run and of the server process."""
    if event in {"socket.connect", "socket.bind", "socket.sendto"}:
        require_address(args[1])
    elif event in {"socket.getaddrinfo", "socket.gethostbyname"}:
        require_loopback(args[0])


def script(*exchanges: tuple[str, tuple[Step, ...]]) -> Open:
    """Every robot goes through these questions and answers on its own. The last one repeats."""

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        sys.addaudithook(loopback_only)
        asked: Counter[str] = Counter()

        def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
            principal = session._admission.principal
            assert isinstance(principal, DevicePrincipal)
            turn = min(asked[principal.scope.household], len(exchanges) - 1)
            asked[principal.scope.household] += 1
            text = exchanges[turn][0]
            heard = Script((Event(Kind.FINAL, text, 1),) if text else ())
            return ScriptedRecognizer(heard, heard)

        def answer(prompt: Prompt) -> tuple[Step, ...]:
            return next(steps for text, steps in exchanges if text == prompt.text)

        gateway = ScriptedGateway(clock, answer)
        yield Chosen(Providers(recognizer, gateway, ToneSynthesizer()), None)

    return opened


# No comma, where the first sentence could be split for a faster start.
SHORT = "Dél van."
LONG = "A levegő a kék fényt szórja szét jobban. Este pirosabb az ég!"
varied = script((question(3), (SHORT,)), (question(31), (LONG,)), ("", ()))
SLOW_S = 6
slow = script((question(31), (SLOW_S * 1_000_000, LONG)), (question(3), (SHORT,)))
