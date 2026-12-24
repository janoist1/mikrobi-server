"""One end-of-turn decision per upload, in media time only."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from mikrobi.language.text import words
from mikrobi.media.endpoint.kind import Kind, classify
from mikrobi.media.endpoint.policy import DEFAULT_POLICY as DEFAULT_POLICY
from mikrobi.media.endpoint.policy import Moment
from mikrobi.media.endpoint.policy import Policy as Policy

SAMPLES_PER_MS = 16
# Consecutive voiced windows that open the speech. A click touches at most two.
ONSET_WINDOWS = 3
NOW = Moment()
# Nothing follows these words, but one that is still unheard would.
SHORT = frozenset({Kind.QUICK, Kind.SURE, Kind.YES})


class Reason(StrEnum):
    SILENCE = "silence"
    STOP = "stop"
    LIMIT = "limit"
    GAP = "gap"


@dataclass(frozen=True, slots=True, repr=False)
class Heard:
    """Recognized text of the open segment.

    end is the sample where the last recognized word ends, for partials and
    finals, and 0 without words. It is never the position fed so far.
    """

    text: str
    end: int
    final: bool = False


class Window(Protocol):
    """A VAD decision over [start, end), such as SV-011's Decision."""

    @property
    def start(self) -> int: ...
    @property
    def end(self) -> int: ...
    @property
    def voiced(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class Endpoint:
    """sample is where the decision fell, speech_end the last speech or None."""

    reason: Reason
    kind: Kind
    sample: int
    speech_end: int | None


class Endpointer:
    """Pre: one upload in order, results of this upload only.

    Post: at most one Endpoint, returned by the input that caused it.
    Inv: only received VAD windows add silence. Missing media, late results
    and elapsed wall time add none. New words can move the end of speech
    later, never earlier. Text that does not yet cover the speech never earns
    a short hold and waits until the recognizer settled or the text is stale.
    Speech opens with ONSET_WINDOWS voiced windows in a row or with words.
    Windows that the device's close releases go to stop() and cannot decide.
    """

    def __init__(
        self, policy: Policy = DEFAULT_POLICY, *, manual: bool = False, moment: Moment = NOW
    ) -> None:
        self._policy = policy
        self._moment = moment
        self._manual = manual
        self._position = 0
        self._speech_end: int | None = None
        self._longest_pause = 0
        self._closed_text = ""
        self._open_text = ""
        self._kind = Kind.EMPTY
        self._covered = 0
        self._changed_at = 0
        self._voiced_run = 0
        self._voiced_end = 0
        self._decided = False

    def vad(self, start: int, end: int, voiced: bool) -> Endpoint | None:
        if self._decided:
            return None
        return self._evaluate() if self._advance(start, end, voiced) else self.gap()

    def _advance(self, start: int, end: int, voiced: bool) -> bool:
        """Add one window. False means that media before it is missing."""
        if end <= start or start < self._position:
            raise ValueError("VAD window out of order")
        if start > self._position:
            return False
        self._position = end
        self._voiced_run = self._voiced_run + 1 if voiced else 0
        if voiced:
            self._voiced_end = end
        if self._speech_end is not None and voiced:
            self._longest_pause = max(self._longest_pause, start - self._speech_end)
            self._speech_end = end
        elif self._voiced_run >= ONSET_WINDOWS:
            self._speech_end = end
        return True

    def heard(self, result: Heard) -> Endpoint | None:
        if self._decided:
            return None
        if result.end < 0:
            raise ValueError("invalid recognition position")
        # The recognizer gets samples before the VAD completes their window.
        end = min(result.end, self._position)
        self._covered = max(self._covered, end)
        spoken = words(result.text)
        if spoken != words(self._open_text):
            self._changed_at = self._position
            if spoken:
                # Words confirm voice that was too short to open the speech by itself.
                self._speech_end = max(self._speech_end or self._voiced_end, end)
        self._open_text = result.text
        self._kind = self._judge(self._text)
        if result.final:
            self._closed_text, self._open_text = self._text, ""
        return self._evaluate()

    def stop(self, windows: Iterable[Window] = ()) -> Endpoint | None:
        """The device closed. windows are those that its close released, in order."""
        if self._decided:
            return None
        complete = all(self._advance(w.start, w.end, w.voiced) for w in windows)
        return self._decide(Reason.STOP if complete else Reason.GAP)

    def gap(self) -> Endpoint | None:
        return self._decide(Reason.GAP)

    @property
    def _text(self) -> str:
        return f"{self._closed_text} {self._open_text}".strip()

    def _evaluate(self) -> Endpoint | None:
        policy = self._policy
        if self._position >= policy.capture_ms * SAMPLES_PER_MS:
            return self._decide(Reason.LIMIT)
        if self._manual or self._speech_end is None:
            return None
        silence = self._position - self._speech_end
        unheard = self._speech_end - self._covered
        covered = unheard <= policy.tolerance_ms * SAMPLES_PER_MS
        hold = self._hold(unheard)
        if silence < hold:
            return None
        stale = max(policy.stale_ms * SAMPLES_PER_MS, hold + policy.fresh_ms * SAMPLES_PER_MS)
        settled = min(silence, self._position - self._changed_at)
        if covered or settled >= policy.settle_ms * SAMPLES_PER_MS or silence >= stale:
            return self._decide(Reason.SILENCE)
        return None

    def _judge(self, text: str) -> Kind:
        kind = classify(text, self._policy.names, self._policy.quick_phrases)
        meant = self._moment.meaning(text)
        if meant is Kind.THINKING or (meant is not None and kind is Kind.COMPLETE):
            return meant
        return kind

    def _hold(self, unheard: int) -> int:
        kind = self._kind
        if kind in SHORT and unheard > self._policy.quick_tolerance_ms * SAMPLES_PER_MS:
            kind = Kind.MOVE
        if kind is Kind.MOVE and unheard > self._policy.tolerance_ms * SAMPLES_PER_MS:
            kind = Kind.COMPLETE
        hold = self._policy.hold_ms(kind, self._moment.situation) * SAMPLES_PER_MS
        if kind not in (Kind.COMPLETE, Kind.MOVE):
            return hold
        # A speaker who already paused longer in this turn gets more time.
        seen = self._longest_pause + self._policy.adaptive_margin_ms * SAMPLES_PER_MS
        return max(hold, min(seen, self._policy.adaptive_max_ms * SAMPLES_PER_MS))

    def _decide(self, reason: Reason) -> Endpoint | None:
        if self._decided:
            return None
        self._decided = True
        return Endpoint(reason, self._kind, self._position, self._speech_end)
