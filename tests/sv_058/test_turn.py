from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.harness.turn import Turn


class Ownership(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.number = 0
        self.open_turn()

    def open_turn(self) -> None:
        self.number += 1
        self.owner = Turn(("sim", self.number))
        self.remaining = ["asr", "model", "tts", "ready"]

    @rule(
        stage=st.sampled_from(["asr", "model", "tts"]), age=st.integers(0, 2), foreign=st.booleans()
    )
    def callback(self, stage: str, age: int, foreign: bool) -> None:
        ticket = ("old" if foreign else "sim", self.number - age)
        expected = not foreign and not age and self.remaining[:1] == [stage]
        assert self.owner.complete(ticket, stage) == expected
        if expected:
            self.remaining.pop(0)

    @rule()
    def next_result(self) -> None:
        if len(self.remaining) > 1:
            self.callback(self.remaining[0], 0, False)

    @rule()
    def cancel_or_disconnect(self) -> None:
        self.owner.fence()
        self.remaining.clear()

    @rule()
    def replace(self) -> None:
        self.cancel_or_disconnect()
        self.open_turn()

    @invariant()
    def no_revival(self) -> None:
        assert self.owner.stage == (self.remaining[0] if self.remaining else "retired")


TestOwnership = Ownership.TestCase
TestOwnership.settings = settings(settings.get_profile("mikrobi"), max_examples=200)
