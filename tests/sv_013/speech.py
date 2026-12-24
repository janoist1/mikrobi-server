"""Synthetic speech on one media timeline, with a lagging recognizer. No audio."""

from dataclasses import dataclass
from pathlib import Path

from mikrobi.media.endpoint.decide import Endpoint, Endpointer, Heard, Policy
from mikrobi.media.endpoint.policy import Moment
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


# Listed commands, and requests that go on after words that could have ended one.
PAIRS = [
    Case("short_command", ("Csend!",)),
    Case("short_command", ("Stop.",)),
    Case("short_command", ("Viszlát!",)),
    Case("hesitation", ("Csend a", "nappaliban is kell."), (700,)),
    Case("hesitation", ("Hány óra van", "Tokióban?"), (700,)),
    Case("hesitation", ("Mondd még egyszer", "a sárkányos mesét."), (750,)),
    Case("hesitation", ("Állj meg", "a konyha előtt."), (600,)),
    Case("hesitation", ("Beszélj halkabban", "mert alszik a baba."), (900,)),
    Case("hesitation", ("Beszélj hangosabban", "kérlek szépen."), (450,)),
    Case("hesitation", ("Most pihenj", "egy kicsit."), (650,)),
    Case("hesitation", ("Oké", "akkor mesélj még egyet."), (500,)),
    Case("hesitation", ("Nem", "a másikat kérem."), (650,)),
    Case("hesitation", ("Helló", "milyen napod volt?"), (480,)),
    Case("hesitation", ("Mikor indul a hajó", "a Holdvirág térre?"), (900,)),
    Case("hesitation", ("Rajzolj egy", "nagyon hosszú hajót."), (1700,)),
    Case("hesitation", ("Mondd meg, mikor", "indul a Felhőjárat."), (1500,)),
    Case(
        "hesitation", ("Kapcsold fel a lámpát és", "valamint", "izé", "a tévét."), (900, 700, 1200)
    ),
    Case("hesitation", ("Mikrobi", "mesélj Csillag Bendegúzról."), (1800,)),
    Case("named_entity", ("Keresd meg Bodza", "Annát."), (900,)),
    Case("named_entity", ("Hol van a Holdvirág", "tér?"), (850,)),
]


def word_ends(part: str, start: int) -> list[int]:
    """300 ms per word, 60 ms for a single letter such as the article "a"."""
    ends = []
    for word in part.split():
        start += (60 if len(word) == 1 else 300) * MS
        ends.append(start)
    return ends


def corpus() -> list[Case]:
    cohorts = {"short_command", "hesitation", "named_entity", "on_off_confusion"}
    return [
        Case(f["cohort"], tuple(f["prompt"]), tuple(f["pauses_ms"]))
        for f in load_object(CORPUS)["fixtures"]
        if f["cohort"] in cohorts
    ]


def spoken_ranges(case: Case, start: int) -> list[tuple[int, int]]:
    """One sample range per part."""
    ranges = []
    for part, pause in zip(case.parts, (*case.pauses_ms, 0), strict=True):
        end = word_ends(part, start)[-1]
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
        for word, at in zip(part.split(), word_ends(part, start), strict=True):
            segment.append(word.rstrip(".?!"))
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
    moment: Moment | None = None,
) -> Outcome:
    """The VAD hears every window that touches speech, less missed_ms at each part's edges."""
    ranges = spoken_ranges(case, 320 * MS + phase)
    events = recognized(case, ranges, lag_ms)
    missed = missed_ms * MS
    endpointer = Endpointer(policy or Policy(), moment=moment or Moment())
    for start in range(0, 40_000 * MS, WINDOW):
        end = start + WINDOW
        voiced = any(start < b - missed and end > a + missed for a, b in ranges)
        decided = endpointer.vad(start, end, voiced)
        while decided is None and events and events[0][0] <= end:
            decided = endpointer.heard(events.pop(0)[1])
        if decided:
            return Outcome(decided, ranges[-1][1])
    raise AssertionError("no decision")
