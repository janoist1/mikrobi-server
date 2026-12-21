"""Run the lifecycle contract against the reference model and against deliberate mutants of it.

A later task replaces `World(Device(), Server())` with adapters for a real implementation that
satisfy `harness.Subject`. The rules, the judgement and the mutants stay the same.
"""

import random
from collections.abc import Callable

import pytest
from hypothesis import event, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from tests.pr_005 import mutants
from tests.pr_005.harness import TURN, World
from tests.pr_005.roles import Device, Server

DURATIONS = [(20, 20), (60, 60), (60, 20), (20, 60)]
RECONNECTS = [
    *["resume", "fresh", "expired", "future", "foreign", "rebound", "lost_ack", "spent", "revoked"]
]


class Lifecycle(RuleBasedStateMachine):
    world: World

    @initialize(durations=st.sampled_from(DURATIONS))
    def connect(self, durations: tuple[int, int]) -> None:
        up, down = durations
        self.world = World(Device((up,), (down,)), Server())

    @precondition(lambda self: self.world.allowed("D"))
    @rule(data=st.data())
    def device_acts(self, data: st.DataObject) -> None:
        self.world.act(data.draw(st.sampled_from(self.world.allowed("D"))))

    @precondition(lambda self: self.world.allowed("S"))
    @rule(data=st.data())
    def server_acts(self, data: st.DataObject) -> None:
        self.world.act(data.draw(st.sampled_from(self.world.allowed("S"))))

    @rule(steps=st.integers(1, len(TURN)))
    def start_turn(self, steps: int) -> None:
        self.world.start_turn(steps)

    @precondition(lambda self: any(self.world.wire.values()))
    @rule(sender=st.sampled_from("DS"), count=st.integers(1, 4))
    def deliver(self, sender: str, count: int) -> None:
        for _ in range(count):
            self.world.deliver(sender)

    @precondition(lambda self: self.world.late_callbacks())
    @rule(data=st.data())
    def late_callback(self, data: st.DataObject) -> None:
        self.world.attempt(data.draw(st.sampled_from(self.world.late_callbacks())))

    @precondition(lambda self: self.world.early_starts())
    @rule()
    def early_starts(self) -> None:
        for action in self.world.early_starts():
            self.world.attempt(action)

    @rule(role=st.sampled_from("DS"))
    def cancel(self, role: str) -> None:
        self.world.cancel(role)

    @rule(kind=st.sampled_from(RECONNECTS), chance=st.integers(0, 3))
    def reconnect(self, kind: str, chance: int) -> None:
        if chance == 3:
            self.world.reconnect(kind)

    @invariant()
    def converged_at_rest(self) -> None:
        if hasattr(self, "world"):
            self.world.check()

    def teardown(self) -> None:
        if hasattr(self, "world"):
            self.world.settle()
            for situation in self.world.reached:
                event(situation)


TestLifecycle = Lifecycle.TestCase
TestLifecycle.settings = settings(
    settings.get_profile("mikrobi"), max_examples=300, stateful_step_count=80
)


def walk(seed: int, make_device: Callable[..., Device], make_server: Callable[[], Server]) -> World:
    """The same actions and judgement on a fixed seed, usable where a failure is expected."""
    rng = random.Random(seed)
    up, down = rng.choice(DURATIONS)
    world = World(make_device((up,), (down,)), make_server())
    for _ in range(120):
        role, choice = rng.choice("DS"), rng.random()
        if choice < 0.3:
            world.deliver(role)
        elif choice < 0.65 and (actions := world.allowed(role)):
            world.act(rng.choice(actions))
        elif choice < 0.8 and (illegal := world.late_callbacks() + world.early_starts()):
            world.attempt(rng.choice(illegal))
        elif choice < 0.88:
            world.cancel(role)
        elif choice < 0.98:
            world.start_turn(rng.randint(1, len(TURN)))
        else:
            world.reconnect(rng.choice(RECONNECTS))
        world.check()
    world.settle()
    return world


SEEDS = range(200)
SITUATIONS = {
    "spoken turn",
    "crossed cancel",
    "S discards media",
    "S discards listen_open",
    "S discards listen_close",
    "D discards listen_close",
    "D discards media_begin",
    "D discards media",
    "D discards turn_end",
    "D discards call",
    "future offer names an unfinished turn",
    "spent offer",
    *(f"reconnect {kind}" for kind in RECONNECTS),
}


def test_reference_passes_the_walks_and_they_reach_every_crossing() -> None:
    reached = set().union(*(walk(seed, Device, Server).reached for seed in SEEDS))
    assert reached >= SITUATIONS


@pytest.mark.parametrize("mutant", mutants.ALL, ids=lambda mutant: mutant.name)
def test_mutant_is_caught_by_its_rule(mutant: mutants.Mutant) -> None:
    with pytest.raises(AssertionError, match=mutant.rule):
        for seed in SEEDS:
            walk(seed, mutant.device, mutant.server)
