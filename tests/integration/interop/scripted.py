"""Provider sets of the interop server, and the clips that the robots speak.

    serving("tests.integration.interop.scripted:varied")

The questions are prompts of the synthetic corpus. A clip has their rhythm and no speech: a
burst for each word group with the pauses of the fixture. The recognizer is a double, so it
answers with the text that belongs to the upload, whatever arrives.
"""

import json
import re
import socket
import struct
import sys
import wave
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from addon.speech.doubles import ScriptedGateway, Step
from addon.speech.path import Providers
from addon.v1 import providers
from addon.v1.providers import Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.principals import DevicePrincipal
from mikrobi.providers.asr.double import Script, ScriptedRecognizer
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.providers.tts.tone import CHAR_SAMPLES, ToneSynthesizer
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session
from tools.gates.network import NetworkBlocked, require_address, require_loopback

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


def on_loopback(chosen: Open) -> Open:
    """The set, in a server that has the audit hook from its first moment."""

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        sys.addaudithook(loopback_only)
        async with chosen(clock) as found:
            yield found

    return opened


def probed(chosen: Open) -> Open:
    """The set, in a server that starts only if it cannot reach another address."""

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        async with chosen(clock) as found:
            with socket.socket(type=socket.SOCK_DGRAM) as probe:  # Its connect sends nothing.
                try:
                    probe.connect(("192.0.2.1", 9))
                except NetworkBlocked:
                    yield found
                else:
                    raise RuntimeError("the server can leave loopback")

    return opened


# The last sentence of each household, in its questions and answers. All have another length, so
# the robot's sample count tells whose answer it played.
OWN = ("Ló!", "Cica!", "Kutya!", "Elefánt!")


def script(*exchanges: tuple[str, tuple[Step, ...]]) -> Open:
    """Every robot goes through these questions and answers on its own. The last one repeats.

    The text of its household comes behind each. An answer belongs to the question it was asked.
    """
    answers = {f"{text} {own}": (*steps, f" {own}") for text, steps in exchanges for own in OWN}

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        asked: Counter[str] = Counter()

        def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
            principal = session._admission.principal
            assert isinstance(principal, DevicePrincipal)
            turn = min(asked[principal.scope.household], len(exchanges) - 1)
            asked[principal.scope.household] += 1
            text, own = exchanges[turn][0], OWN[int(principal.scope.household[1:]) - 1]
            heard = Script((Event(Kind.FINAL, f"{text} {own}", 1),) if text else ())
            return ScriptedRecognizer(heard, heard)

        def answer(prompt: Prompt) -> tuple[Step, ...]:
            return answers[prompt.text]

        gateway = ScriptedGateway(clock, answer)
        yield Chosen(Providers(recognizer, gateway, ToneSynthesizer()), None)

    return on_loopback(opened)


ORDERS = ("hangosabban", "hány százalékon az akkud", "vedd le a hangerőt a felére")


@asynccontextmanager
async def _orders(clock: Clock) -> AsyncIterator[Chosen]:
    """One robot says these and nothing for a model. A prompt fails the server."""
    said = iter(ORDERS)

    def recognizer(session: Session, clock: Clock, fence: Fence) -> ScriptedRecognizer:
        heard = Script((Event(Kind.FINAL, next(said), 1),))
        return ScriptedRecognizer(heard, heard)

    def answer(prompt: Prompt) -> tuple[Step, ...]:
        raise AssertionError("an order reached the model")

    yield Chosen(Providers(recognizer, ScriptedGateway(clock, answer), ToneSynthesizer()), None)


orders = on_loopback(_orders)
doubles = on_loopback(providers.doubles)
# No comma, where the first sentence could be split for a faster start.
SHORT = "Dél van."
LONG = "A levegő a kék fényt szórja szét jobban. Este pirosabb az ég!"
varied = script((question(3), (SHORT,)), (question(31), (LONG,)), ("", ()))
SLOW_S = 6
slow = script((question(31), (SLOW_S * 1_000_000, LONG)), (question(3), (SHORT,)))
probed_doubles, probed_script = probed(doubles), probed(varied)
