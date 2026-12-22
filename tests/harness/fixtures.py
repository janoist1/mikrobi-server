"""Resolve shared pins on each run. Only read the two synthetic media vectors."""

from hashlib import sha256
from pathlib import Path

from tests.harness.clock import Clock
from tests.harness.contracts import Services
from tests.harness.doubles import Fault, Journal, Provider
from tests.harness.trace import Trace
from tools.metrics.contract import load_object
from tools.schema.validator import document


class Vectors:
    def __init__(self) -> None:
        root = Path(__file__).resolve().parents[2] / "contracts"
        manifest = load_object(root / "v1/manifest.json")
        schema = load_object(root / "schema/lock.json")
        services = load_object(root / "services/lock.json")
        if any(manifest[k] != schema[k] for k in ("contract_revision", "vector_revision")) or (
            services["voice_digest"] != schema["digest"]
        ):
            raise ValueError("inconsistent contract revisions")
        self.pins = {
            "contract_revision": manifest["contract_revision"],
            "vector_revision": manifest["vector_revision"],
            "vector_digest": manifest["digest"],
            "schema_revision": schema["schema_revision"],
            "schema_digest": schema["digest"],
            "service_revision": services["service_revision"],
            "service_digest": services["digest"],
        }
        self.packets: dict[str, bytes] = {}
        for direction in ("up", "down"):
            name = f"vectors/media_{direction}.json"
            data = (root / "v1" / name).read_bytes()
            if sha256(data).hexdigest() != manifest["files"][name]:
                raise ValueError("media vector digest mismatch")
            vectors = document(data)["vectors"]
            first = next(v for v in vectors if v["id"] == f"{direction}-20-first")
            self.packets[direction] = bytes.fromhex(first["input"][0]["hex"])


SCENARIOS = ("normal", "timed-out", "backpressured", "disconnected", "cancelled", "ambiguous-ha")


class Run:
    """One seed identifies a synthetic scope. No shared workers, state or clock."""

    def __init__(self, scenario: str, *, seed: int):
        if scenario not in SCENARIOS or type(seed) is not int or not 1 <= seed < 2**31:
            raise ValueError("invalid scenario or seed")
        self.scenario, self.seed = scenario, seed
        self.vectors = Vectors()
        self.clock = Clock()
        self.trace = Trace(self.clock)
        self.followup = Trace(self.clock)
        self.cohort = (
            "abort" if scenario in ("cancelled", "disconnected", "backpressured") else "button"
        )
        self.reports: dict[tuple[int, str], int] = {}
        fault = {"timed-out": Fault.STALL, "cancelled": Fault.LATE}.get(scenario, Fault.OK)
        self.asr = Provider(self.clock, 3000, fault)
        self.model = Provider(self.clock, 5000)
        self.tts = Provider(self.clock, 7000, audio=self.vectors.packets["down"][16:])
        self.ha = Journal(seed, ambiguous=True if scenario == "ambiguous-ha" else None)
        self.storage = Journal(seed)

    @property
    def active(self) -> int:
        return self.asr.active + self.model.active + self.tts.active

    def services(self) -> Services:
        for provider in (self.asr, self.model, self.tts):
            provider.trace = self.trace
        return Services(
            self.seed, self.asr, self.model, self.tts, self.storage, self.ha, self.report
        )

    def report(self, turn: int, stage: str, value: int) -> None:
        assert (turn, stage) not in self.reports, "duplicate server stage"
        self.reports[turn, stage] = value

    def next_turn(self) -> None:
        assert not self.active, "FEN-6: old worker still active"
        for provider, latency in zip(
            (self.asr, self.model, self.tts), (3000, 5000, 7000), strict=True
        ):
            provider.trace = self.followup
            provider.latency = latency
            provider.fault = Fault.OK
