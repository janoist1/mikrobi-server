"""Record observations at their boundaries, retaining no wire contents."""

from dataclasses import dataclass, field

from tests.harness.contracts import Scheduler


@dataclass
class Trace:
    clock: Scheduler
    wire: list[str] = field(default_factory=list)
    server: dict[str, int] = field(default_factory=dict)
    device: dict[str, int] = field(default_factory=dict)
    queued: int = 0
    high_water: int = 0
    blocked_us: int = 0
    loss: bool = False
    played: int = 0
    shown: int = 0
    late: int = 0
    rejected_provider: bool = False
    ack_at: int = 0
    outcome: str = ""

    def mark(self, *names: str) -> None:
        for name in names:
            marks = self.device if name.startswith("device_") else self.server
            assert name not in marks, "repeated stage"
            marks[name] = self.clock.now + 1

    def first(self, name: str) -> None:
        if name not in self.server:
            self.mark(name)
