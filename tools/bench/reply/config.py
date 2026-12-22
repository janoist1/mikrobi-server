"""Candidates, injected delays and labeled requests. Every number here is an input, not a result."""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from hashlib import sha256
from pathlib import Path
from random import Random

from mikrobi.media.endpoint.decide import DEFAULT_POLICY, Policy
from mikrobi.media.endpoint.hungarian import words
from mikrobi.providers.tts.text import MAX_CHARS
from tools.compare.join import CORPUS
from tools.metrics.contract import JsonObject, unique_fields

HERE = Path(__file__).resolve().parent
REFERENCE = "reference"
STAGES = ("partial", "asr_final", "synthesis", "connect", "opus", "send")
# done: a [DONE] split across two chunks holds back the end of the stream for this long.
MODEL_STAGES = ("dispatch", "first_text", "chunk", "done")
# SV-013 clears only the hold of listed commands for a sweep. The others protect hesitations.
QUICK_MS = range(350, 751)
MAX_DELAY_US = 60_000_000


@dataclass(frozen=True, slots=True)
class Delay:
    """Uniform in base_us to base_us + jitter_us."""

    base_us: int
    jitter_us: int = 0

    def __post_init__(self) -> None:
        for value in (self.base_us, self.jitter_us):
            if type(value) is not int or not 0 <= value <= MAX_DELAY_US:
                raise ValueError("invalid delay")


@dataclass(frozen=True, slots=True)
class Call:
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True, slots=True)
class Answer:
    """What the model double says or proposes. A label holds the correct one."""

    reply: str
    call: Call | None = None


@dataclass(frozen=True, slots=True)
class Request:
    """One corpus fixture. Lowercase stems in must_include have to occur in a spoken answer."""

    fixture: int
    cohort: str
    parts: tuple[str, ...]
    pauses_ms: tuple[int, ...]
    tool: bool
    fast: bool
    answer: Answer
    must_include: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Candidate:
    """The switches of one configuration. policy, segmentation and model belong to their owners."""

    name: str
    model: str
    policy: Policy
    first_min: int
    first_force: int
    pooled: bool
    fast_phrases: tuple[str, ...]
    delays: Mapping[str, Delay]
    # Scripted deviations from the labels, to prove that a wrong answer is counted.
    answers: Mapping[int, Answer] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.delays.keys() != {*STAGES, *MODEL_STAGES}:
            raise ValueError("a candidate needs every delay")
        # The limits of SV-015's Segmenter, which refuses equal ones.
        if any(type(limit) is not int for limit in (self.first_min, self.first_force)):
            raise ValueError("invalid candidate")
        if not 1 <= self.first_min < self.first_force <= MAX_CHARS or type(self.pooled) is not bool:
            raise ValueError("invalid candidate")

    def fast(self, text: str) -> bool:
        return words(text) in {words(phrase) for phrase in self.fast_phrases}

    def changed(self, other: "Candidate") -> list[str]:
        switches = [f.name for f in fields(self) if f.name not in ("name", "delays", "answers")]
        return [name for name in switches if getattr(self, name) != getattr(other, name)]


@dataclass(frozen=True, slots=True)
class Attempt:
    """Pre: seed, fixture and repeat name it. Post: every candidate meets the same draws,
    so a difference between two candidates comes from their switches alone."""

    request: Request
    repeat: int
    seed: int

    def _random(self, stage: str) -> Random:
        return Random(f"{self.seed}/{self.request.fixture}/{self.repeat}/{stage}")

    @property
    def phase(self) -> int:
        """Where the speech starts inside a 512-sample VAD window."""
        return self._random("phase").randrange(512)

    def draw(self, delays: Mapping[str, Delay]) -> dict[str, int]:
        return {
            stage: delay.base_us + int(self._random(stage).random() * delay.jitter_us)
            for stage, delay in delays.items()
        }


def _load(path: Path) -> JsonObject:
    value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _delays(source: JsonObject, stages: tuple[str, ...]) -> dict[str, Delay]:
    if source.keys() != set(stages):
        raise ValueError("unknown or missing delay")
    return {stage: Delay(*source[stage]) for stage in stages}


def load_candidates(path: Path = HERE / "candidates.json") -> list[Candidate]:
    """The first candidate is the reference. Unknown switches are refused, not ignored."""
    source = _load(path)
    if source.keys() != {"delays_us", "models", "candidates"}:
        raise ValueError("unknown or missing section")
    shared = _delays(source["delays_us"], STAGES)
    models = {name: _delays(spec, MODEL_STAGES) for name, spec in source["models"].items()}
    switches = {"model", "quick_ms", "first_min", "first_force", "pooled", "fast_phrases"}
    candidates = []
    for name, spec in source["candidates"].items():
        if spec.keys() != switches or type(spec["quick_ms"]) is not int:
            raise ValueError("unknown or missing switch")
        phrases = spec["fast_phrases"]
        if type(phrases) is not list or not all(type(phrase) is str for phrase in phrases):
            raise ValueError("fast phrases are a list of strings")
        if spec["quick_ms"] not in QUICK_MS:
            raise ValueError("endpoint hold is outside the sweep")
        candidates.append(
            Candidate(
                name,
                spec["model"],
                Policy(quick_ms=spec["quick_ms"]),
                spec["first_min"],
                spec["first_force"],
                spec["pooled"],
                tuple(phrases),
                shared | models[spec["model"]],
            )
        )
    if not candidates or candidates[0].name != REFERENCE:
        raise ValueError("the reference comes first")
    assert DEFAULT_POLICY.quick_ms in QUICK_MS
    return candidates


@dataclass(frozen=True, slots=True)
class Requests:
    """Synthetic only. home_functions are offered on every turn, so that a wrong action can occur."""

    context: str
    functions: dict[str, dict[str, object]]
    home_functions: tuple[str, ...]
    requests: tuple[Request, ...]

    def offered(self, request: Request) -> tuple[dict[str, object], ...]:
        names = dict.fromkeys(self.home_functions)
        if request.answer.call is not None:
            names[request.answer.call.name] = None
        return tuple({"name": name, **self.functions[name]} for name in names)


def load_requests(path: Path = HERE / "requests.json") -> Requests:
    """Join the labels to the frozen corpus. Prompts and tool classes come only from there."""
    source = _load(path)
    fixtures = {fixture["id"]: fixture for fixture in CORPUS["fixtures"]}
    requests = []
    for key, label in source["requests"].items():
        fixture = fixtures[int(key)]
        if label.keys() - {"reply", "call", "must_include", "fast"}:
            raise ValueError("unknown label")
        tool = fixture["id"] in CORPUS["tool_fixture_ids"]
        if tool != ("call" in label):
            raise ValueError("label disagrees with the corpus on tools")
        requests.append(
            Request(
                fixture["id"],
                fixture["cohort"],
                tuple(fixture["prompt"]),
                tuple(fixture["pauses_ms"]),
                tool,
                label.get("fast", False),
                Answer(label["reply"], Call(*label["call"]) if tool else None),
                tuple(label.get("must_include", ())),
            )
        )
    return Requests(
        source["context"], source["functions"], tuple(source["home_functions"]), tuple(requests)
    )


def digest(*paths: Path) -> str:
    """Name the exact inputs of a run."""
    return sha256(b"\0".join(path.read_bytes() for path in paths)).hexdigest()
