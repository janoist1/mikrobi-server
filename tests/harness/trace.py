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
    played: int = 0
    shown: int = 0
    late: int = 0
    ack_at: int = 0
    outcome: str = ""

    def mark(self, *names: str) -> None:
        for name in names:
            marks = self.device if name.startswith("device_") else self.server
            assert name not in marks, "repeated stage"
            marks[name] = self.clock.now + 1

    def abort(self, side: str) -> None:
        self.mark(
            f"{side}_abort_received",
            f"{side}_abort_turn_fenced",
            f"{side}_abort_output_dropped",
            f"{side}_abort_local_work_stopped",
        )
