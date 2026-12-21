"""Compare the package with the reference model, and prove that the comparison catches real bugs."""

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from tests.sv_005.model import DEMO_SITES, FOREVER, LISTENERS, SHAPES, Diverged, World, package
from tests.sv_005.mutants import MUTANTS, Mutant, rebuild
from tests.sv_005.walks import ADJUSTMENTS, PRINCIPALS, TICKS, WINDOWS, walk

SEEDS = range(80)
INDEX = st.integers(-4, -1)
HOMES = st.sampled_from(["north", "south"])
SITES = st.integers(0, len(DEMO_SITES) - 1)


class AccessMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.world = World(package())

    @invariant()
    def matches_the_model(self) -> None:
        self.world.check()

    @rule(ms=st.sampled_from(TICKS))
    def tick(self, ms: int) -> None:
        self.world.tick(ms)

    @rule(ms=st.sampled_from(ADJUSTMENTS))
    def adjust_utc(self, ms: int) -> None:
        self.world.adjust_utc(ms)

    @rule(owner=st.sampled_from(PRINCIPALS), ahead=st.integers(0, 1), back=st.integers(1, 500))
    def roll_back_over_an_expiry(self, owner: str, ahead: int, back: int) -> None:
        self.world.roll_back_over_an_expiry(owner, ahead, back)

    @rule(owner=st.sampled_from(PRINCIPALS), home=HOMES)
    def rebind_under_a_kept_identity(self, owner: str, home: str) -> None:
        tokens = [t for t, v in self.world.model.tokens.items() if v.principal == owner]
        self.world.keep(tokens[-1])
        household, principal, board, _ = self.world.model.devices[f"device-{owner[-1]}"]
        self.world.device(f"device-{owner[-1]}", home, principal, board, True)
        self.world.check()
        self.world.device(f"device-{owner[-1]}", household, principal, board, True)

    @rule(name=st.sampled_from(["device device-a", "household north"]), w=st.sampled_from(WINDOWS))
    def window(self, name: str, w: int | None) -> None:
        self.world.window(name, w)

    @rule(
        owner=st.sampled_from(PRINCIPALS),
        back=st.integers(0, 2),
        listener=st.sampled_from(["both", *LISTENERS]),
        shape=st.sampled_from(["good"] * 9 + list(SHAPES)),
        lies=st.booleans(),
    )
    def connect(self, owner: str, back: int, listener: str, shape: str, lies: bool) -> None:
        tokens = [t for t, v in self.world.model.tokens.items() if v.principal == owner]
        self.world.connect(tokens[max(-1 - back, -len(tokens))], listener, shape, lies)

    @rule(owner=st.sampled_from(PRINCIPALS), back=st.integers(0, 1), units=st.integers(1, 3))
    def work(self, owner: str, back: int, units: int) -> None:
        """A whole good session start. Alone, the single steps rarely line up."""
        self.connect(owner, back, "both", "good", True)
        self.world.commit(-1)
        self.world.use(-1, units)

    @rule(ms=st.sampled_from([0, *TICKS]))
    def demo(self, ms: int) -> None:
        self.world.grant(passed=True, foreign=False)
        self.world.tick(ms)
        self.world.visit(f"g{self.world.serial}", foreign=False)

    @rule(index=INDEX)
    def commit(self, index: int) -> None:
        self.world.commit(index)

    @rule(index=INDEX)
    def release(self, index: int) -> None:
        self.world.release(index)

    @rule(index=INDEX, units=st.integers(1, 5))
    def use(self, index: int, units: int) -> None:
        self.world.use(index, units)

    @rule(index=INDEX, used=st.integers(0, 5))
    def settle(self, index: int, used: int) -> None:
        self.world.settle(index, used)

    @rule(owner=st.sampled_from(PRINCIPALS), back=st.none() | st.integers(0, 2))
    def revoke(self, owner: str, back: int | None) -> None:
        self.world.revoke(owner, back)

    @rule(
        owner=st.sampled_from(PRINCIPALS),
        delay=st.sampled_from([0, 100]),
        life=st.sampled_from([400, FOREVER]),
        overlap=st.sampled_from([0, 100, 1_000]),
    )
    def rotate(self, owner: str, delay: int, life: int, overlap: int) -> None:
        self.world.rotate(owner, delay, life, overlap)

    @rule(home=HOMES, on=st.booleans(), spare=st.sampled_from(["t25s", "sim", None]))
    def move(self, home: str, on: bool, spare: str | None) -> None:
        name = "spare" if spare else "device-a"
        self.world.device(name, home, "robot-a", spare or "t25s", on)

    @rule(name=HOMES, enabled=st.booleans())
    def household(self, name: str, enabled: bool) -> None:
        self.world.household(name, enabled)

    @rule(passed=st.booleans(), foreign=st.booleans(), site=SITES)
    def grant(self, passed: bool, foreign: bool, site: int) -> None:
        self.world.grant(passed, foreign, site)

    @rule(back=st.integers(0, 2), foreign=st.booleans(), site=SITES)
    def visit(self, back: int, foreign: bool, site: int) -> None:
        self.world.visit(f"g{self.world.serial - back}", foreign, site)


TestAccess = AccessMachine.TestCase
TestAccess.settings = settings(settings.get_profile("mikrobi"), stateful_step_count=80)


def test_walks_agree_with_the_model_and_reach_every_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also with rebuilt modules, so that a mutant can fail only because of its own change."""
    rebuild(monkeypatch, None)
    worlds = [walk(package(), seed) for seed in SEEDS]
    wanted = {("connect", s) for s in (101, 400, 401, 403, 404, 409, 426, 429, 503)}
    wanted |= {("visit", s) for s in (101, 401, 403, 429, 503)}
    wanted |= {("grant", s) for s in (204, 403, 503)}
    assert set().union(*(world.answers for world in worlds)) == wanted


@pytest.mark.parametrize("mutant", MUTANTS, ids=lambda mutant: mutant.name)
def test_mutant_is_caught(mutant: Mutant, monkeypatch: pytest.MonkeyPatch) -> None:
    rebuild(monkeypatch, mutant)
    with pytest.raises(Diverged) as caught:
        for seed in SEEDS:
            walk(package(), seed)
    assert caught.value.topic == mutant.topic
