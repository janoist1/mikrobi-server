"""The real provider set of the owner's try-out (PR-023).

    python -m addon.v1 --providers tools.talk.live:live

Settings come from the environment only. All of these are needed:

    MIKROBI_TALK_SPEECH_KEY  MIKROBI_TALK_SPEECH_REGION
    MIKROBI_TALK_GATEWAY_URL     the base, for example https://gateway.example/v1
    MIKROBI_TALK_GATEWAY_KEY  MIKROBI_TALK_GATEWAY_MODEL

MIKROBI_TALK_GATEWAY_LOOPBACK_HTTP=1 also allows plain HTTP, and only to 127.0.0.1.
MIKROBI_TALK_GATEWAY_LOOPBACK_UNMETERED=1 lets a gateway on this machine answer without a
usage report. It has no effect unless the host of the URL is literally 127.0.0.1 or ::1.
An error names variables and never quotes a value. The speech key reaches a recognizer
child only as a frame on its private link. The child has an empty environment.

What it reports on stdout, numbers and fixed words only:

    settings_rejected  missing="NAMES" unusable="NAMES"
    trial_over         no turn starts any more, the last one may still run
    trial_closed       reason=usage|limit|stopped and the counts at the end

model_units is "unknown" as soon as one request had no accepted usage report, or still runs.

Spend. The Trial and the gateway's reserve bound what is requested. The prices are list
prices as the author knew them on 2026-12-22, without VAT. The public Azure price list for
western Europe was below them that day (0.9115 EUR an hour, 13.673 EUR a million characters).
The owner checks the price of the chosen model before the run. One USD counts as one EUR.

    Speech to text   1 USD an hour               300 s                    0.083
    Neural voice     16 USD a million characters 10,000                   0.160
    Model            at most 5 USD a million     65,536 tokens, of them at most
                     tokens in and 25 out        10 tales of 2,048 out    0.737
                                                 Together                 0.981 EUR

The notes on a finished day (SV-060) are at most DIGESTS more requests. Each takes the place of a
turn, so the table holds for them too, and one may run beside the request of a turn.

Each text is charged twice, because SV-015 may send it twice, so 5,000 characters are heard. A
tale of four minutes has about 2,200.

Before a request the largest reserve must still be free, so MODEL_UNITS are never exceeded. The
run ends when it is not.

The reserve bounds money only while the gateway keeps to max_tokens and reports what it
used. So the first request of a turn without an accepted report inside the reserve ends the whole
run, also if a cancel or a failure cut the report off. One for notes books its whole reserve and
ends only the notes. The turns go on as long as the rest can pay for them. The requests of turns
never overlap, so the run is for one talking robot at a time. What stays open is that one request, or two if one
for notes ran beside it: each can cost more than its 0.108 EUR by an unknown amount. Here it
ends after 60 s at the latest, but nobody can prove that the provider stops then too.

An unmetered gateway is the owner's exception. The cost of its requests is not known here, so
the table says nothing about its model line. What bounds it is their number: the run ends
after REQUESTS requests without a report, and earlier by its turns or its time.
"""

from asyncio import get_running_loop, wait
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import ip_address
from os import environ
from re import ASCII, fullmatch

from addon.speech.path import Providers
from addon.speech.trial import Trial
from addon.v1.errand import errands
from addon.v1.providers import Chosen
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import Redacted
from mikrobi.identity.quotas import Budget, Ledger, Quota, Reservation
from mikrobi.media.input.vad import WINDOW, EnergyVad
from mikrobi.memory.context.digest import Ask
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
from mikrobi.providers.gateway.client import Account, Answered, open_gateway
from mikrobi.providers.gateway.client import Config as GatewayConfig
from mikrobi.providers.gateway.stream import TALE_UNITS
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
UNMETERED = "MIKROBI_TALK_GATEWAY_LOOPBACK_UNMETERED"

TURNS = 10
REQUESTS = TURNS  # Without a usage report, for an unmetered gateway.
DIGESTS = 2  # Each in the place of a turn.
KEPT = 3  # Turns that a digest leaves, each of them a tale.
LENGTH_US = 15 * 60_000_000
RECOGNIZED_US = 5 * 60_000_000
SYNTHESIZED_CHARS = 10_000
MODEL_UNITS = 65_536  # Of a gateway that reports what it used.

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

    def __init__(self, missing: str, unusable: str) -> None:
        super().__init__(f"missing: {missing or 'none'}, unusable: {unusable or 'none'}")
        self.missing, self.unusable = missing, unusable


@dataclass(frozen=True, slots=True, repr=False)
class Settings(Redacted):
    recognition: AzureConfig
    synthesis: VoiceConfig
    gateway: GatewayConfig
    unmetered: bool = False


def _host(base: str) -> str:
    """The host of the URL as it is written. The address decides what is this machine: a name,
    also localhost, can lead to another one."""
    found = fullmatch(r"https?://([\w.-]+|\[[\da-fA-F:]+\])(?::(\d{1,5}))?(?:/.*)?", base, ASCII)
    if found is None or not 0 < int(found[2] or 443) < 65_536:
        raise ValueError
    if found[1].startswith("["):
        ip_address(found[1][1:-1])
    return found[1]


def settings(source: Mapping[str, str], *, container_http: bool = False) -> Settings:
    """`container_http` is for the add-on only, see the gateway's Config."""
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
            here = _host(base) in ("127.0.0.1", "[::1]")
            gateway = GatewayConfig(endpoint, model, secret, plain, container_http)
        except ValueError:
            unusable = f"{unusable} {' '.join(GATEWAY)}".strip()
        if not unusable:
            return Settings(*speech, gateway, source.get(UNMETERED) == "1" and here)
    raise SettingsError(missing, unusable)


class Purse:
    """What the model may cost, as the gateway's Account. See the package text.

    Inv: at most one open request of a turn, and one aside. After one of a turn without
    an accepted report no other is sent and no turn starts. After such an aside there is no other
    aside. The gateway books the whole reserve for such a request, so a report of exactly the
    reserve counts as none. It stands beside the household and device quotas
    of SV-005 and not on top of them: every household of addon/v1 is synthetic and made for the
    one run, with quotas far above this budget.
    Unmetered: such a request only counts towards REQUESTS. A report above the reserve looks
    the same here, its turn fails in the client.
    """

    def __init__(self, clock: Clock, trial: Trial, *, unmetered: bool = False) -> None:
        self._trial = trial
        self._ledger = Ledger(lambda: clock.now // 1_000)
        # Without reports each request books its whole reserve, and only their number counts.
        self._budget = Budget(Quota(REQUESTS * TALE_UNITS if unmetered else MODEL_UNITS))
        self._unused = 0
        self._allowed = REQUESTS if unmetered else 1
        self._unreported = 0
        self.stopped = False
        self.reason = "limit"
        self._aside = 0
        """Units of an open request that is not part of a turn."""
        self._noted = 0
        self._notes_over = self._unknown = False

    def is_current(self, admission: Admission) -> bool:
        """The client asks this for its own bookkeeping only. The fence ends a void session."""
        return True

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        if self.stopped or self._budget.reserved != self._aside:
            return None
        return self._ledger.reserve(units, self._budget)

    def reserve_aside(self, units: int) -> Reservation | None:
        """In the place of a turn. Post: KEPT turns are left and can pay for a tale each."""
        if self.stopped or self._notes_over or self._aside or self._trial.turns_left <= KEPT:
            return None
        if self._budget.free < units + KEPT * TALE_UNITS:
            return None
        reservation = self._ledger.reserve(units, self._budget)
        if reservation is not None:
            self._aside = units
            self._noted += 1
            self._trial.turns_left -= 1
        return reservation

    def settle_aside(self, reservation: Reservation, used: int) -> bool:
        """A request that was never sent gives its turn back.

        One without a report ends further notes, and no turn while there is money for it.
        """
        self._aside = 0
        if not used and not self.stopped:
            self._noted -= 1
            self._trial.turns_left += 1
        if used >= reservation.units:
            self._unknown = True
            self._notes_over = self._allowed == 1
        return self._settle(reservation, used)

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        if used >= reservation.units:
            self._unknown = True
            self._unreported += 1
            if self._unreported >= self._allowed:
                self._stop("usage" if self._allowed == 1 else "limit")
        return self._settle(reservation, used)

    def _settle(self, reservation: Reservation, used: int) -> bool:
        settled = self._ledger.commit(reservation, used)
        if self._budget.free < TALE_UNITS:
            self._stop("limit")  # Or a turn would start that cannot ask any more.
        return settled

    def _stop(self, reason: str) -> None:
        if not self.stopped:
            self.stopped, self.reason = True, reason
            self._unused, self._trial.turns_left = self._trial.turns_left, 0

    def report(self, event: str, **fields: str) -> None:
        trial, used = self._trial, self._budget.used
        report(
            event,
            **fields,
            turns=TURNS - trial.turns_left - self._unused - self._noted,
            recognized_ms=(RECOGNIZED_US - trial.recognized_us_left) // 1_000,
            synthesized_chars=SYNTHESIZED_CHARS - trial.synthesized_chars_left,
            # The reserve of a request without a report is no upper bound of what it cost.
            model_units="unknown" if self._unknown or self._budget.reserved else used,
        )


class Aside:
    """The purse as the Account of the requests for digests (SV-060), at most DIGESTS in a run."""

    def __init__(self, purse: Purse) -> None:
        self._purse = purse
        self._left = DIGESTS

    def is_current(self, admission: Admission) -> bool:
        return True

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        reservation = self._purse.reserve_aside(units) if self._left else None
        self._left -= reservation is not None
        return reservation

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        return self._purse.settle_aside(reservation, used)


class Watched:
    """Fails a turn whose recognizer takes speech but gives no sign of life.

    The first event of any kind ends the watch. A partial also proves that the service
    session has started, so its start needs no limit of its own. Only voiced audio counts,
    so that a silent or thinking speaker is not an error. The replay of a retry is not watched.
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


async def _announce(clock: Clock, trial: Trial) -> None:
    while not trial.over:
        await clock.delay(LOOK_US)
    report("trial_over")  # The last turn may still run. Its counts and the reason come later.


@asynccontextmanager
async def live(clock: Clock) -> AsyncIterator[Chosen]:
    try:
        chosen = settings(environ)
    except SettingsError as error:
        report("settings_rejected", missing=error.missing, unusable=error.unusable)
        raise
    trial = Trial(
        clock,
        turns=TURNS,
        length_us=LENGTH_US,
        recognized_us=RECOGNIZED_US,
        synthesized_chars=SYNTHESIZED_CHARS,
    )
    purse = Purse(clock, trial, unmetered=chosen.unmetered)
    async with opened(clock, chosen, purse, Aside(purse)) as (providers, digest):
        announcing = get_running_loop().create_task(_announce(clock, trial))
        try:
            yield Chosen(providers, trial, digest)
        finally:
            announcing.cancel()
            await wait({announcing})
            purse.report("trial_closed", reason=purse.reason if trial.over else "stopped")


@asynccontextmanager
async def opened(
    clock: Clock,
    chosen: Settings,
    turns: Account,
    notes: Account,
    answered: Answered = lambda _: None,
) -> AsyncIterator[tuple[Providers, Ask]]:
    """The providers themselves. The two accounts pay for the requests to the model.
    `answered` hears how those of turns went."""
    async with (
        Workers(clock, linked=serve, warm=load_sdk, child_slots=CHILDREN) as workers,
        open_azure(chosen.synthesis, VOICE, clock) as synthesizer,
        open_gateway(chosen.gateway, turns, clock, answered) as gateway,
        # Its own connections, so that no turn ever finds the gateway busy with a digest.
        open_gateway(chosen.gateway, notes, clock) as background,
    ):

        def recognizer(session: Session, clock: Clock, fence: Fence) -> Recognizer:
            port = workers.bind_linked(session, clock)
            return Watched(
                session, WorkerRecognizer(session, clock, fence, port, chosen.recognition)
            )

        yield Providers(recognizer, gateway, synthesizer), errands(background, clock)
