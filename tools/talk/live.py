"""The real provider set of the owner's try-out (PR-023).

    python -m addon.v1 --providers tools.talk.live:live

Settings come from the environment only. All of these are needed:

    MIKROBI_TALK_SPEECH_KEY  MIKROBI_TALK_SPEECH_REGION
    MIKROBI_TALK_GATEWAY_URL     the base, for example https://gateway.example/v1
    MIKROBI_TALK_GATEWAY_KEY  MIKROBI_TALK_GATEWAY_MODEL

MIKROBI_TALK_GATEWAY_LOOPBACK_HTTP=1 also allows plain HTTP, and only to 127.0.0.1.
An error names variables and never quotes a value. The speech key reaches a recognizer
child only as a frame on its private link. The child has an empty environment.

What it reports on stdout, numbers and fixed words only:

    settings_rejected  missing="NAMES" unusable="NAMES"
    trial_over         reason=usage|limit and the counts. No turn starts any more.
    trial_closed       the counts at the end

Spend. The Trial and the gateway's reserve bound what is requested. The prices are list
prices as the author knew them on 2026-12-22, without VAT and not looked up again. The
owner checks them, and that of the chosen model, before the run. One USD counts as one EUR.

    Speech to text   1 USD an hour               300 s                    0.083
    Neural voice     16 USD a million characters 5,000                    0.080
    Model            at most 5 USD a million     10 requests of at most
                     tokens in and 25 out        7,168 in and 1,024 out   0.614
                                                 Together                 0.778 EUR

Each text is charged twice, because SV-015 may send it twice, so 2,500 characters are heard.

The reserve bounds money only while the gateway keeps to max_tokens and reports what it
used. So the first request without an accepted report inside the reserve ends the whole
run, also if a cancel or a failure cut the report off. Requests never overlap. What stays
open is that one request: it can cost more than its 0.061 EUR by an unknown amount. Here it
ends after 20 s at the latest, but nobody can prove that the provider stops then too.
"""

from asyncio import get_running_loop, wait
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from os import environ

from addon.speech.path import Providers
from addon.speech.trial import Trial
from addon.v1.providers import Chosen
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Redacted
from mikrobi.identity.quotas import Budget, Ledger, Quota, Reservation
from mikrobi.media.input.vad import WINDOW, EnergyVad
from mikrobi.providers.asr.azure import load_sdk, serve
from mikrobi.providers.asr.ports import (
    BYTES_PER_MS,
    Emit,
    Event,
    Failure,
    RecognitionError,
    Recognizer,
)
from mikrobi.providers.asr.worker import AzureConfig, WorkerRecognizer
from mikrobi.providers.gateway.client import Config as GatewayConfig
from mikrobi.providers.gateway.client import open_gateway
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS
from mikrobi.providers.tts.azure import Config as VoiceConfig
from mikrobi.providers.tts.azure import open_azure
from mikrobi.providers.tts.text import Voice
from mikrobi.runtime.diagnostics import report
from mikrobi.runtime_workers.pool import Workers
from mikrobi.sessions.core.ports import Clock, Fence
from mikrobi.sessions.core.session import Session

SPEECH = ("MIKROBI_TALK_SPEECH_KEY", "MIKROBI_TALK_SPEECH_REGION")
GATEWAY = ("MIKROBI_TALK_GATEWAY_URL", "MIKROBI_TALK_GATEWAY_MODEL", "MIKROBI_TALK_GATEWAY_KEY")
LOOPBACK_HTTP = "MIKROBI_TALK_GATEWAY_LOOPBACK_HTTP"

TURNS = 10
LENGTH_US = 15 * 60_000_000
RECOGNIZED_US = 5 * 60_000_000
SYNTHESIZED_CHARS = 5_000

VOICE = Voice("hu-HU-NoemiNeural")
# One child serves one turn. The second is ready while the first is being replaced.
CHILDREN = 2
# Voiced audio that the recognizer may take without a sign of life from the service. The SDK
# hides a stalled connection, because it keeps the audio in memory. A guess on the safe side,
# to be tuned with the owner's live run.
STALL_US = 3_000_000
WINDOW_BYTES = 2 * WINDOW
LOOK_US = 1_000_000


class SettingsError(ValueError):
    """Names variables only."""


@dataclass(frozen=True, slots=True, repr=False)
class Settings(Redacted):
    recognition: AzureConfig
    synthesis: VoiceConfig
    gateway: GatewayConfig


def settings(source: Mapping[str, str]) -> Settings:
    missing = " ".join(name for name in (*SPEECH, *GATEWAY) if not source.get(name))
    unusable = ""
    if not missing:
        key, region = (source[name] for name in SPEECH)
        base, model, secret = (source[name] for name in GATEWAY)
        endpoint = base.rstrip("/") + "/chat/completions"
        plain = source.get(LOOPBACK_HTTP) == "1"
        try:
            speech = AzureConfig(key, region), VoiceConfig(region, key)
        except ValueError:
            unusable = " ".join(SPEECH)
        try:
            gateway = GatewayConfig(endpoint, model, secret, plain)
        except ValueError:
            unusable = f"{unusable} {' '.join(GATEWAY)}".strip()
        if not unusable:
            return Settings(*speech, gateway)
    report("settings_rejected", missing=missing, unusable=unusable)
    raise SettingsError(f"missing: {missing or 'none'}, unusable: {unusable or 'none'}")


class Purse:
    """What the model may cost, as the gateway's Account. See the package text.

    Inv: at most one open request. After one without an accepted report no other is sent
    and no turn starts. The gateway books the whole reserve for such a request, so a report
    of exactly the reserve counts as none.
    """

    def __init__(self, clock: Clock, trial: Trial) -> None:
        self._trial = trial
        self._ledger = Ledger(lambda: clock.now // 1_000)
        self._budget = Budget(Quota(TURNS * ATTEMPT_UNITS))
        self._unused = 0
        self.stopped = False

    def is_current(self, admission: Admission) -> bool:
        """The client asks this for its own bookkeeping only. The fence ends a void session."""
        return True

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        if self.stopped or self._budget.reserved:
            return None
        return self._ledger.reserve(units, self._budget)

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        if used >= reservation.units and not self.stopped:
            self.stopped = True
            self._unused, self._trial.turns_left = self._trial.turns_left, 0
        return self._ledger.commit(reservation, used)

    def report(self, event: str, **fields: str) -> None:
        trial = self._trial
        report(
            event,
            **fields,
            turns=TURNS - trial.turns_left - self._unused,
            recognized_ms=(RECOGNIZED_US - trial.recognized_us_left) // 1_000,
            synthesized_chars=SYNTHESIZED_CHARS - trial.synthesized_chars_left,
            model_units=self._budget.used,
        )


class Watched:
    """Fails a turn whose recognizer takes speech but gives no sign of life.

    The first event of any kind ends the watch. A partial also proves that the service
    session has started, so its start needs no limit of its own. Only voiced audio counts,
    so that a silent or thinking speaker is not an error. A retry has its own window.
    """

    def __init__(self, session: Session, recognizer: Recognizer) -> None:
        self._session = session
        self._recognizer = recognizer
        self._vad = EnergyVad()
        self._rest = b""
        self._voiced_us = 0
        self._answered = False

    async def begin(self, phrases: tuple[str, ...], emit: Emit) -> None:
        def heard(event: Event) -> None:
            self._answered = True
            emit(event)

        await self._recognizer.begin(phrases, heard)

    async def write(self, pcm: bytes) -> None:
        if not self._answered:
            self._listen(pcm)
        if not self._answered and self._voiced_us > STALL_US:
            self._session.trace.increment("timeouts")
            raise RecognitionError(Failure.STALLED)
        await self._recognizer.write(pcm)

    def _listen(self, pcm: bytes) -> None:
        self._rest += pcm
        while len(self._rest) >= WINDOW_BYTES:
            samples = memoryview(self._rest[:WINDOW_BYTES]).cast("h")
            if self._vad.voiced(tuple(sample / 32_768 for sample in samples)):
                self._voiced_us += WINDOW_BYTES * 1_000 // BYTES_PER_MS
            self._rest = self._rest[WINDOW_BYTES:]

    async def end(self) -> None:
        await self._recognizer.end()

    def close(self) -> None:
        self._recognizer.close()


async def _announce(clock: Clock, trial: Trial, purse: Purse) -> None:
    while not trial.over:
        await clock.delay(LOOK_US)
    purse.report("trial_over", reason="usage" if purse.stopped else "limit")


@asynccontextmanager
async def live(clock: Clock) -> AsyncIterator[Chosen]:
    chosen = settings(environ)
    trial = Trial(
        clock,
        turns=TURNS,
        length_us=LENGTH_US,
        recognized_us=RECOGNIZED_US,
        synthesized_chars=SYNTHESIZED_CHARS,
    )
    purse = Purse(clock, trial)
    async with (
        Workers(clock, linked=serve, warm=load_sdk, child_slots=CHILDREN) as workers,
        open_azure(chosen.synthesis, VOICE, clock) as synthesizer,
        open_gateway(chosen.gateway, purse, clock) as gateway,
    ):

        def recognizer(session: Session, clock: Clock, fence: Fence) -> Recognizer:
            port = workers.bind_linked(session, clock)
            return Watched(
                session, WorkerRecognizer(session, clock, fence, port, chosen.recognition)
            )

        announcing = get_running_loop().create_task(_announce(clock, trial, purse))
        try:
            yield Chosen(Providers(recognizer, gateway, synthesizer), trial)
        finally:
            announcing.cancel()
            await wait({announcing})
            purse.report("trial_closed")
