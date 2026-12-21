"""Seeded random walks: the fast and repeatable way to compare the package with the model."""

import random
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from tests.sv_005.model import FOREVER, LISTENERS, SHAPES, World

PRINCIPALS = "robot-a", "robot-b", "sim-c"
TICKS = 1, 100, 400, 500, 1_000
ADJUSTMENTS = -100_000, -400, -100, -1, 1, 100, 400
WINDOWS = None, 500, 1_000, 2_000


def walk(api: SimpleNamespace, seed: int, steps: int = 150) -> World:
    """A seeded random walk. Good connections are frequent, so that budgets fill up."""
    rng, world = random.Random(seed), World(api)
    pick: Callable[..., Any] = rng.choice

    def connect() -> None:
        tokens = [*world.model.tokens, "forged"]
        valid = [token for token in tokens if world.model.valid(token)]
        token = pick(valid if valid and rng.random() < 0.8 else tokens)
        shape = pick(["good"] * 30 + list(SHAPES))
        world.connect(token, pick(["both"] * 5 + list(LISTENERS)), shape, pick([False, True]))

    def move() -> None:
        name = pick(["device-a", "device-a", "spare", "spare", "device-c"])
        principal = "sim-c" if name == "device-c" else "robot-a"
        board = pick(["t25s", "sim"]) if name == "spare" else world.model.boards[principal]
        on = rng.random() < 0.6
        world.device(name, pick(["north", "south"]), principal, board, on)
        if name == "spare" and rng.random() < 0.5:
            world.device("device-a", "north", "robot-a", "t25s", not on)

    def rotate() -> None:
        world.rotate(
            pick(PRINCIPALS), pick([0, 0, 300]), pick([400, FOREVER]), pick([0, 600, 2_000])
        )

    def visit() -> None:
        spent = [f"g{serial}" for serial in range(1, world.serial + 1)]
        grant = pick([*world.model.grants, *spent[-3:], "none"])
        site, _ = world.model.grants.get(grant, (0, 0))
        site = site if rng.random() < 0.8 else rng.randrange(3)
        world.visit(grant, rng.random() < 0.1, site)

    def window() -> None:
        timed = [name for name in world.model.accounts if name.startswith(("device", "house"))]
        world.window(pick(timed), pick([None, *WINDOWS]))

    def index() -> int:
        return -1 - min(rng.randrange(4), rng.randrange(40))

    moves: list[tuple[int, Callable[[], None]]] = [
        (8, connect),
        (6, lambda: world.commit(index())),
        (3, lambda: world.release(index())),
        (4, lambda: world.use(index(), rng.randint(1, 3))),
        (4, lambda: world.settle(index(), rng.randint(0, 3))),
        (4, lambda: world.tick(pick(TICKS))),
        (1, lambda: world.revoke(pick(PRINCIPALS), pick([None, 0, 1]))),
        (3, rotate),
        (1, move),
        (1, lambda: world.household(pick(["north", "south"]), rng.random() < 0.8)),
        (2, lambda: world.grant(rng.random() < 0.9, rng.random() < 0.1, rng.randrange(3))),
        (1, lambda: world.adjust_utc(pick(ADJUSTMENTS))),
        (1, lambda: world.roll_back_over_an_expiry(pick(PRINCIPALS), pick([0, 1]), pick(TICKS))),
        (1, lambda: world.keep(pick(list(world.model.tokens)[-6:]))),
        (3, window),
        (3, visit),
    ]
    weights, actions = zip(*moves, strict=True)
    for _ in range(steps):
        rng.choices(actions, weights)[0]()
        world.check()
    return world
