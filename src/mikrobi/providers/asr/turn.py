"""One turn's recognition: bounded audio in, fenced text out."""

from asyncio import Event as Signal
from asyncio import Task, TaskGroup, sleep
from collections import deque
from threading import Lock

from mikrobi.identity.principals import DemoPrincipal
from mikrobi.providers.asr.phrases import PhraseSet
from mikrobi.providers.asr.ports import (
    BYTES_PER_MS,
    Event,
    Failure,
    Hypothesis,
    Kind,
    RecognitionError,
    Recognizer,
    Result,
)
from mikrobi.sessions.core.ports import Clock, Fence, wait_until
from mikrobi.sessions.core.session import Session

# The bridge, from docs/ARCHITECTURE.md#concurrency-and-pressure.
BRIDGE_US = 800_000
BRIDGE_BYTES = 800 * BYTES_PER_MS
ALARM_US = 500_000
# Windows granted to the recognizer. Timers fire at them, never earlier.
FINAL_US = 1_200_000  # Usually 0.1 to 0.25 s. At 0.4 s a question of the owner was dropped.
RETRY_US = 2_000_000
# From an answer that is ready on the socket to the pump that acts on it, with one to spare.
ANSWER_PASSES = 5
# The endpoint owner cuts a turn at about 30 s. This only bounds memory.
MAX_AUDIO_BYTES = 35_000 * BYTES_PER_MS
MAX_TEXT = 4_000
REPLAY_BYTES = 100 * BYTES_PER_MS
# Retry only what probably was speech to the robot, not a click or its own echo.
RETRY_BYTES = 1_500 * BYTES_PER_MS
RETRY_VOICED_US = 500_000
ECHO_GUARD_US = 2_000_000


class _Attempt:
    """Text of one attempt. Guarded by the lock of its turn."""

    def __init__(self) -> None:
        self.submitted = self.covered_us = 0
        self.finals_us = -1
        self.finals: list[str] = []
        self.partial = ""
        self.updated_us: int | None = None
        self.ending = False
        self.terminal: Kind | None = None

    def merge(self, event: Event, now: int) -> None:
        if event.kind in (Kind.ENDED, Kind.FAILED):
            # A stream that ends by itself has stopped listening to live audio.
            self.terminal = event.kind if self.ending else Kind.FAILED
            return
        text = " ".join(event.text.split())
        heard = self.submitted * 1_000 // BYTES_PER_MS
        covered = min(max(event.covered_us, 0), heard)
        if covered <= self.finals_us or (event.kind is Kind.PARTIAL and not text):
            return  # A repeat of a segment that is already final, or no news.
        self.updated_us = now
        self.covered_us = covered
        self.partial = text if event.kind is Kind.PARTIAL else ""
        if event.kind is Kind.FINAL:
            self.finals_us = covered
            if text:
                self.finals.append(text)
        if len(self.text) > MAX_TEXT:
            self.terminal = Kind.FAILED

    @property
    def text(self) -> str:
        return " ".join([*self.finals, self.partial]).strip()

    @property
    def understood(self) -> bool:
        return any(char.isalnum() for char in self.text)


class Recognition:
    """Pre: live turn work on the session loop, a fresh recognizer, phrases of this very scope.

    Post: exactly one of a Result, a failed turn or a fence. A failure closes
    the recognizer and fences the turn in the step that detects it.
    Inv: at most 800 ms of audio waits for the recognizer, including the chunk
    it has not taken yet. Only the current attempt can change the text, and
    nothing can after the outcome. The replay copy dies with the turn.
    """

    def __init__(
        self,
        session: Session,
        clock: Clock,
        fence: Fence,
        recognizer: Recognizer,
        phrases: PhraseSet,
    ) -> None:
        # Interface 3 has no public admission accessor. Take the identity from the session
        # itself, never from a second argument.
        principal = session._admission.principal
        scope = None if isinstance(principal, DemoPrincipal) else principal.scope
        if (
            not session.live(fence)
            or fence.stream is not None
            or (phrases.scope is not None and phrases.scope != scope)
            or session.trace.markers.get("server_asr_final") is not None
        ):
            raise RecognitionError(Failure.REFUSED)
        self._session = session
        self._clock = clock
        self._fence = fence
        self._recognizer = recognizer
        self._phrases = phrases.phrases
        self._trace = session.trace
        self._queue: deque[tuple[bytes, int]] = deque()
        self._pending = 0
        self._audio = bytearray()
        self._fed = Signal()
        self._ended = Signal()
        self._settled = Signal()
        self._finishing = self._retryable = self._retried = False
        self._result: Result | None = None
        self._failure: Failure | None = None
        self._timer: Task[None] | None = None
        self._group: TaskGroup | None = None
        self._lock = Lock()
        self._current: _Attempt | None = None
        self.alarmed = False
        """The recognizer once lagged by 500 ms. The turn still lost nothing."""
        # The session holds one hook per provider class, so a turn has one recognizer.
        hook = session.on_cancel(fence, "asr", lambda _: self._stop(Failure.FENCED))
        if hook is None:
            raise RecognitionError(Failure.REFUSED)
        self._hook = hook
        if not session.spawn(fence, self._run):
            hook.release()
            raise RecognitionError(Failure.REFUSED)

    def feed(self, pcm: bytes) -> bool:
        """Queue clean audio in order. False means that it was not taken.

        Overflow is loss and fails the turn. It is never treated as silence.
        """
        if type(pcm) is not bytes or not pcm or len(pcm) % 2:
            raise ValueError("invalid PCM")
        if self._finishing or self._settled.is_set():
            return False
        if self._pending + len(pcm) > BRIDGE_BYTES:
            self._trace.increment("drops")
            self._fail(Failure.LOST)
            return False
        if len(self._audio) + len(pcm) > MAX_AUDIO_BYTES:
            self._fail(Failure.LIMIT)
            return False
        self._audio += pcm
        self._pending += len(pcm)
        self._queue.append((pcm, self._clock.now))
        self._fed.set()
        return True

    @property
    def hypothesis(self) -> Hypothesis | None:
        """Text of the running attempt, or None before its first event and after the outcome."""
        with self._lock:
            attempt = self._current
            if attempt is None or attempt.updated_us is None:
                return None
            final = not attempt.partial
            return Hypothesis(attempt.text, final, attempt.covered_us, attempt.updated_us)

    async def finish(self, *, voiced_us: int, since_reply_us: int | None = None) -> Result:
        """End the audio once and wait for the outcome.

        `voiced_us` is the speech that VAD saw. `since_reply_us` is the time from the end of the
        robot's last output to the start of this speech. Both only decide about a retry.
        """
        if self._finishing:
            raise RuntimeError("recognition already finished")
        self._finishing = True
        self._retryable = (
            len(self._audio) >= RETRY_BYTES
            and voiced_us >= RETRY_VOICED_US
            and (since_reply_us is None or since_reply_us >= ECHO_GUARD_US)
        )
        self._fed.set()
        await self._settled.wait()
        if self._result is None or not self._session.live(self._fence):
            raise RecognitionError(self._failure or Failure.FENCED)
        return self._result

    async def _run(self, fence: Fence) -> None:
        try:
            async with TaskGroup() as group:
                self._group = group
                jobs = [group.create_task(self._pump()), group.create_task(self._watch_age())]
                await self._settled.wait()
                self._disarm()
                for job in jobs:
                    job.cancel()
        finally:
            self._stop(Failure.FENCED)

    async def _pump(self) -> None:
        """The only caller of the recognizer, apart from close."""
        try:
            self._arm(BRIDGE_US)
            await self._begin()
            self._disarm()
            await self._stream()
            self._arm(BRIDGE_US)
            await self._end()
            self._arm(FINAL_US)
            await self._ended.wait()
            if self._retryable and not self._running().understood:
                await self._replay()
            self._settle()
        except RecognitionError as error:
            self._fail(error.failure)
        except Exception:
            # Drop the details, which may quote text, phrases or the provider's request.
            self._fail(Failure.PROVIDER)

    async def _replay(self) -> None:
        """The single retry. One window covers all of it, because the user is waiting."""
        self._retried = True
        self._arm(RETRY_US)
        await self._begin()
        for start in range(0, len(self._audio), REPLAY_BYTES):
            await self._write(bytes(self._audio[start : start + REPLAY_BYTES]))
        await self._end()
        await self._ended.wait()

    async def _begin(self) -> None:
        attempt = _Attempt()
        with self._lock:
            if self._settled.is_set():
                raise RecognitionError(Failure.FENCED)
            self._current = attempt
        self._ended.clear()
        await self._recognizer.begin(self._phrases, lambda event: self._accept(attempt, event))

    async def _stream(self) -> None:
        while True:
            while self._queue:
                pcm, at = self._queue[0]
                await self._write(pcm)
                self._trace.queue(len(self._queue), self._clock.now - at)
                self._queue.popleft()
                self._pending -= len(pcm)
            if self._finishing:
                return
            self._fed.clear()
            await self._fed.wait()

    async def _write(self, pcm: bytes) -> None:
        # Count first. A result can overtake the return from write.
        self._running().submitted += len(pcm)
        await self._recognizer.write(pcm)
        self._running()

    async def _end(self) -> None:
        self._running().ending = True
        await self._recognizer.end()

    def _running(self) -> _Attempt:
        """Stop a pump that a call let go in the same pass as the outcome."""
        with self._lock:
            if self._current is None:
                raise RecognitionError(Failure.FENCED)
            return self._current

    def _accept(self, attempt: _Attempt, event: Event) -> None:
        """Runs on any thread. Text waits here for the next reader. Only the end needs a wake,
        and if the mailbox refuses it, the next timer of this turn observes the same state."""
        with self._lock:
            if attempt is not self._current or attempt.terminal is not None:
                self._fence.discarded()
                return
            attempt.merge(event, self._clock.now)
            ended = attempt.terminal is not None
        if ended:
            self._session.post(self._fence, self._observe)

    def _observe(self) -> None:
        with self._lock:
            terminal = self._current.terminal if self._current else None
        if terminal is Kind.FAILED:
            self._fail(Failure.PROVIDER)
        elif terminal is Kind.ENDED:
            self._ended.set()

    async def _watch_age(self) -> None:
        """Wake exactly when the oldest waiting chunk can reach the alarm or the horizon."""
        while True:
            now = self._clock.now
            oldest = self._queue[0][1] if self._queue else now
            if now - oldest >= BRIDGE_US:
                chunk = self._queue[0]
                await self._answers()
                if not self._queue or self._queue[0] is not chunk:
                    continue  # Taken in time, only the news of it was late.
                self._trace.increment("timeouts")
                self._fail(Failure.STALLED)
                return
            limit = ALARM_US
            if now - oldest >= ALARM_US:
                self.alarmed = True
                self._trace.queue(len(self._queue), now - oldest)
                limit = BRIDGE_US
            # An idle bridge cannot hold a chunk of the alarm age before this wake.
            await wait_until(self._clock, oldest + limit)
            self._observe()

    def _arm(self, window: int) -> None:
        self._disarm()
        assert self._group is not None
        self._timer = self._group.create_task(self._expire(self._clock.now + window))

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    async def _expire(self, at: int) -> None:
        await wait_until(self._clock, at)
        # An answer that arrived in time counts, even if its wake is still on the way. A pump
        # that can go on cancels this timer in these passes. Any other pump is stuck in a call,
        # also when the stream itself has already ended.
        self._observe()
        await self._answers()
        if self._settled.is_set():
            return
        attempt = self._running()
        with self._lock:
            usable = attempt.ending and attempt.understood
        self._trace.increment("timeouts")
        if usable:
            self._settle()
        else:
            self._fail(Failure.STALLED)

    async def _answers(self) -> None:
        for _ in range(ANSWER_PASSES):
            await sleep(0)

    def _settle(self) -> None:
        attempt = self._running()
        with self._lock:
            text = attempt.text if attempt.understood else ""
            closed = attempt.terminal is Kind.ENDED or bool(attempt.finals)
            final = closed and not attempt.partial
            self._result = Result(text, final, attempt.covered_us, self._retried)
        self._session.mark(self._fence, "server_asr_final")
        self._hook.release()
        self._seal()

    def _fail(self, failure: Failure) -> None:
        """Fence the turn at once. The session then records the provider dispatch on the hook."""
        if not self._settled.is_set():
            self._stop(failure)
            self._session._fail(self._fence)

    def _stop(self, failure: Failure) -> None:
        if not self._settled.is_set():
            self._failure = failure
            self._seal()

    def _seal(self) -> None:
        """No text, audio or provider work outlives this step."""
        with self._lock:
            self._current = None
        self._queue.clear()
        self._pending = 0
        self._audio = bytearray()
        self._settled.set()
        self._recognizer.close()
