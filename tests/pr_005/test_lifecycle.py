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

from tests.pr_005.harness import World
from tests.pr_005.mutants import ALL, Mutant
from tests.pr_005.roles import Device, Server
from tests.pr_005.scripts import ANSWER, TURNS
from tests.pr_005.writer_mutants import WRITER

DURATIONS = [(20, 20), (60, 60), (60, 20), (20, 60)]
RECONNECTS = [
    *["resume", "fresh", "expired", "future", "foreign", "rebound", "lost_ack", "spent", "revoked"]
]


class Lifecycle(RuleBasedStateMachine):
    """One class per pair of packet durations, so that no single test needs a long budget."""

    world: World
    up = 20
    down = 20

    @initialize()
    def connect(self) -> None:
        self.world = World(Device((self.up,), (self.down,)), Server())

    @precondition(lambda self: self.world.allowed("D"))
    @rule(data=st.data())
    def device_acts(self, data: st.DataObject) -> None:
        self.world.act(data.draw(st.sampled_from(self.world.allowed("D"))))

    @precondition(lambda self: self.world.allowed("S"))
    @rule(data=st.data())
    def server_acts(self, data: st.DataObject) -> None:
        self.world.act(data.draw(st.sampled_from(self.world.allowed("S"))))

    @rule(script=st.sampled_from([*TURNS]), steps=st.integers(1, len(ANSWER)))
    def start_turn(self, script: str, steps: int) -> None:
        self.world.start_turn(script, steps)

    @precondition(lambda self: any(self.world.wire.values()))
    @rule(sender=st.sampled_from("DS"), count=st.integers(1, 4))
    def deliver(self, sender: str, count: int) -> None:
        for _ in range(count):
            self.world.deliver(sender)

    @rule()
    def attempt_illegal(self) -> None:
        self.world.attempt_illegal()

    @rule(blocked=st.sampled_from(["", "D", "S"]), forged=st.integers(0, 3))
    def cross_close(self, blocked: str, forged: int) -> None:
        self.world.cross_close(blocked, forged)

    @rule(role=st.sampled_from("DS"))
    def block(self, role: str) -> None:
        if role in self.world.blocked:
            self.world.unblock(role)
        else:
            self.world.block(role)

    @rule(
        role=st.sampled_from("DS"),
        script=st.sampled_from([*TURNS]),
        steps=st.integers(0, len(ANSWER) - 1),
        count=st.integers(1, 4),
        cancel=st.sampled_from(["", "D", "S"]),
        forged=st.integers(0, 3),
    )
    def stall(
        self, role: str, script: str, steps: int, count: int, cancel: str, forged: int
    ) -> None:
        self.world.stall(role, script, steps, count, cancel, forged)

    @rule(opener=st.sampled_from("DS"))
    def cross_open(self, opener: str) -> None:
        self.world.cross_open(opener)

    @rule()
    def reopen(self) -> None:
        self.world.reopen()

    @rule(role=st.sampled_from("DS"), choice=st.integers(0, 3))
    def forge(self, role: str, choice: int) -> None:
        self.world.forge(role, choice)

    @rule(role=st.sampled_from("DS"), heard=st.booleans())
    def cancel(self, role: str, heard: bool) -> None:
        self.world.cancel(role, heard)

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


class LongUp(Lifecycle):
    up = 60


class LongDown(Lifecycle):
    down = 60


class LongBoth(Lifecycle):
    up = 60
    down = 60


# Up to 40,000 steps in all. Hypothesis seeds each class from its own digest.
SHARD = settings(settings.get_profile("mikrobi"), max_examples=200, stateful_step_count=50)
TestLifecycle = Lifecycle.TestCase
TestLifecycleLongUp = LongUp.TestCase
TestLifecycleLongDown = LongDown.TestCase
TestLifecycleLongBoth = LongBoth.TestCase
TestLifecycle.settings = SHARD
TestLifecycleLongUp.settings = SHARD
TestLifecycleLongDown.settings = SHARD
TestLifecycleLongBoth.settings = SHARD


def walk(
    seed: int,
    make_device: Callable[..., Device],
    make_server: Callable[[], Server],
    one_session: tuple[int, int] | None = None,
) -> World:
    """The same actions and judgement on a fixed seed, usable where a failure is expected.

    With the durations of one session it is longer and never leaves that session, so IDs get high.
    """
    rng = random.Random(seed)
    up, down = one_session or rng.choice(DURATIONS)
    world = World(make_device((up,), (down,)), make_server())
    for _ in range(400 if one_session else 120):
        role, choice = rng.choice("DS"), rng.random()
        leaves = 0.4 <= choice < 0.42 or 0.75 <= choice < 0.8 or choice >= 0.98
        if choice < 0.25 or (one_session and leaves):
            world.deliver(role)
        elif choice < 0.32:
            (world.unblock if role in world.blocked else world.block)(role)
        elif choice < 0.4:
            script = rng.choice([*TURNS])
            steps, count = rng.randrange(len(TURNS[script])), rng.randint(1, 4)
            cancel, forged = rng.choice(["", "D", "S"]), rng.randrange(4)
            world.stall(role, script, steps, count, cancel, 0 if one_session else forged)
        elif choice < 0.42:
            world.forge(role, rng.randrange(4))
        elif choice < 0.65 and (actions := world.allowed(role)):
            world.act(rng.choice(actions))
        elif choice < 0.75:
            world.attempt_illegal()
        elif choice < 0.76:
            world.reopen()
        elif choice < 0.77:
            world.cross_open(role)
        elif choice < 0.8:
            world.cross_close(rng.choice(["", "D", "S"]), rng.randrange(4))
        elif choice < 0.88:
            world.cancel(role, rng.random() < 0.5)
        elif choice < 0.98:
            script = rng.choice([*TURNS])
            world.start_turn(script, rng.randint(1, len(TURNS[script])))
        else:
            world.reconnect(rng.choice(RECONNECTS))
        world.check()
    world.settle()
    return world


SEEDS = range(200)
SITUATIONS = {
    *(f"spoken {opener}" for opener in ("answer", "greeting", "notice")),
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
    "D reuses withdrawn IDs",
    *(f"offer after an unwritten {terminal}" for terminal in ("turn_end", "cancel", "cancelled")),
    *(f"D withdraws {kind}" for kind in ("wake_event", "listen_open", "media", "listen_close")),
    *("D withdraws playout", "D ends with cancel waiting", "S ends with cancelled waiting"),
    *(f"S withdraws {kind}" for kind in ("listen_close", "media_begin", "media", "media_end")),
    *(f"D rejects {kind}" for kind in ("listen_close", "media_begin", "reply_begin")),
    *("D rejects transcript", "S rejects playout", "S rejects wake_event"),
    *(f"reconnect {kind}" for kind in RECONNECTS),
}


def test_reference_passes_the_walks_and_they_reach_every_crossing() -> None:
    reached = set().union(*(walk(seed, Device, Server).reached for seed in SEEDS))
    assert reached >= SITUATIONS


@pytest.mark.parametrize("durations", DURATIONS)
def test_deep_walks_reach_high_stream_ids(durations: tuple[int, int]) -> None:
    for seed in range(8):
        world = walk(seed, Device, Server, durations)
        assert max(stream for _, _, stream in world.streams) >= 40


@pytest.mark.parametrize("mutant", ALL + WRITER, ids=lambda mutant: mutant.name)
def test_mutant_is_caught_by_its_rule(mutant: Mutant) -> None:
    with pytest.raises(AssertionError, match=mutant.rule):
        for seed in SEEDS:
            walk(seed, mutant.device, mutant.server)
