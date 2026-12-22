"""Synthetic speech on one media timeline, with a lagging recognizer. No audio."""

from dataclasses import dataclass
from pathlib import Path

from mikrobi.media.endpoint.decide import Endpoint, Endpointer, Heard, Policy
from tools.metrics.contract import load_object

MS = 16
WINDOW = 512
CORPUS = Path(__file__).resolve().parents[2] / "contracts/metrics/corpus.v1.json"


@dataclass(frozen=True)
class Case:
    cohort: str
    parts: tuple[str, ...]
    pauses_ms: tuple[int, ...] = ()


@dataclass(frozen=True)
class Outcome:
    endpoint: Endpoint
    speech_end: int

    @property
    def split(self) -> bool:
        return self.endpoint.sample < self.speech_end

    @property
    def wait_ms(self) -> float:
        return (self.endpoint.sample - self.speech_end) / MS


# A listed command and the same words inside a longer request, or an opener kept off the list.
PAIRS = [
    Case("short_command", ("Mondd újra.",)),
    Case("short_command", ("Csend!",)),
    Case("short_command", ("Robi, állj!",)),
    Case("short_command", ("Jó éjt, Mikrobi.",)),
    Case("hesitation", ("Mondd", "újra a sárkányos részt."), (900,)),
    Case("hesitation", ("Igen", "mesélj még egyet."), (500,)),
    Case("hesitation", ("Nem", "a másikat kérem."), (650,)),
    Case("hesitation", ("Szia", "hogy vagy ma?"), (480,)),
    Case("hesitation", ("Mikor jön a busz", "a Holdvirág térre?"), (900,)),
    Case("hesitation", ("Mesélj egy", "nagyon hosszú mesét."), (1700,)),
    Case("hesitation", ("Mondd meg, mikor", "indul a Felhőjárat."), (1500,)),
    Case("hesitation", ("Kapcsold fel a lámpát és", "az", "izé", "a tévét."), (900, 700, 1200)),
    Case("hesitation", ("Robi", "mesélj Csillag Bendegúzról."), (1800,)),
    Case("named_entity", ("Keresd meg Bodza", "Annát."), (900,)),
    Case("named_entity", ("Hol van a Holdvirág", "tér?"), (850,)),
]


def corpus() -> list[Case]:
    cohorts = {"short_command", "hesitation", "named_entity", "on_off_confusion"}
    return [
        Case(f["cohort"], tuple(f["prompt"]), tuple(f["pauses_ms"]))
        for f in load_object(CORPUS)["fixtures"]
        if f["cohort"] in cohorts
    ]


def spoken_ranges(case: Case, start: int) -> list[tuple[int, int]]:
    """300 ms per word, one sample range per part."""
    ranges = []
    for part, pause in zip(case.parts, (*case.pauses_ms, 0), strict=True):
        end = start + 300 * MS * len(part.split())
        ranges.append((start, end))
        start = end + pause * MS
    return ranges


def recognized(case: Case, ranges: list[tuple[int, int]], lag_ms: int) -> list[tuple[int, Heard]]:
    """Unpunctuated partials per word. 600 ms of silence closes a segment with a full stop."""
    events: list[tuple[int, Heard]] = []
    segment: list[str] = []
    for part, (start, end), pause in zip(
        case.parts, ranges, (*case.pauses_ms, 10_000), strict=True
    ):
        for i, word in enumerate(part.split(), 1):
            segment.append(word.rstrip(".?!"))
            at = start + 300 * MS * i
            events.append((at + lag_ms * MS, Heard(" ".join(segment), at)))
        if pause >= 600:
            text = " ".join(segment).rstrip(",") + (part[-1] if part[-1] in ".?!" else ".")
            events.append((end + max(600, lag_ms) * MS, Heard(text, end, final=True)))
            segment = []
    return events


def play(
    case: Case,
    policy: Policy | None = None,
    *,
    phase: int = 0,
    lag_ms: int = 640,
    missed_ms: int = 0,
) -> Outcome:
    """The VAD hears every window that touches speech, less missed_ms at each part's edges."""
    ranges = spoken_ranges(case, 320 * MS + phase)
    events = recognized(case, ranges, lag_ms)
    missed = missed_ms * MS
    endpointer = Endpointer(policy or Policy())
    for start in range(0, 40_000 * MS, WINDOW):
        end = start + WINDOW
        voiced = any(start < b - missed and end > a + missed for a, b in ranges)
        decided = endpointer.vad(start, end, voiced)
        while decided is None and events and events[0][0] <= end:
            decided = endpointer.heard(events.pop(0)[1])
        if decided:
            return Outcome(decided, ranges[-1][1])
    raise AssertionError("no decision")
