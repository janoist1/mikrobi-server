"""An independent reference for admission, and the driver that compares the package with it.

The model recomputes every answer from history: bookings, tokens and an era per principal. The
package keeps counters and epochs instead. `World` applies each step to both sides.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from types import SimpleNamespace
from typing import Any

MODULES = ("principals", "credentials", "quotas", "directory", "admission")
FOREVER = 10**9
DEVICE_HOST, DEMO_HOST, DEMO_ORIGIN = "robot.test", "demo-api.test", "https://demo.test"
LISTENERS = {"production": ("t25s",), "staging": ("sim",), "both": ("t25s", "sim")}
UPGRADE = [("Upgrade", "websocket"), ("Sec-WebSocket-Protocol", "mikrobi.v1")]
LIES = [
    ("Device-Id", "device-c"),
    ("X-Household", "south"),
    ("X-Forwarded-For", "127.0.0.1"),
    ("X-Principal", "sim-c"),
]
# Request variants: method, target, host and a replacement for the upgrade headers.
SHAPES: dict[str, tuple[int, str, str, str, list[tuple[str, str]]]] = {
    "good": (0, "GET", "", DEVICE_HOST, UPGRADE),
    "method": (404, "POST", "", DEVICE_HOST, UPGRADE),
    "path": (404, "GET", "debug", DEVICE_HOST, UPGRADE),
    "demo path": (404, "GET", "demo/", DEVICE_HOST, UPGRADE),
    "host": (404, "GET", "", "other.test", UPGRADE),
    "query": (400, "GET", "?a=1", DEVICE_HOST, UPGRADE),
    "empty query": (400, "GET", "?", DEVICE_HOST, UPGRADE),
    "no upgrade": (426, "GET", "", DEVICE_HOST, UPGRADE[1:]),
    "no subprotocol": (426, "GET", "", DEVICE_HOST, UPGRADE[:1]),
}


class Diverged(AssertionError):
    def __init__(self, topic: str, got: object, want: object) -> None:
        super().__init__(f"{topic}: got {got}, want {want}")
        self.topic = topic


def agree(topic: str, got: object, want: object) -> None:
    if got != want:
        raise Diverged(topic, got, want)


def package() -> SimpleNamespace:
    """The names of all identity modules, taken from the versions that are loaded now."""
    names: dict[str, Any] = {}
    for module in MODULES:
        names |= vars(import_module(f"mikrobi.identity.{module}"))
    return SimpleNamespace(**names)


@dataclass
class Account:
    limit: int
    window: int | None
    number: int = 0
    end: int | None = None


@dataclass
class Booking:
    accounts: tuple[str, ...]
    units: int
    charged: dict[str, tuple[int, int]] = field(default_factory=dict)  # window number, units
    open: bool = True


@dataclass
class Token:
    principal: str
    generation: int
    start: int
    end: int
    revoked: bool = False


@dataclass(eq=False)
class Seen:
    """One admission as the model knows it, next to the real handle."""

    handle: Any
    owner: str | None
    where: tuple[str, str, int] | None  # device, household, era
    features: frozenset[str]
    charge: Booking
    slot: Booking
    accounts: tuple[str, ...]
    upgraded: bool = False
    ended: bool = False


class Model:
    def __init__(self) -> None:
        self.now = 1_000
        self.accounts: dict[str, Account] = {}
        self.bookings: list[Booking] = []
        self.tokens: dict[str, Token] = {}
        self.boards: dict[str, str] = {}
        self.eras: dict[str, int] = {}
        self.devices: dict[str, tuple[str, str, str, bool]] = {}  # household, principal, board, on
        self.households: dict[str, tuple[frozenset[str], bool]] = {}
        self.grants: dict[str, int] = {}

    def used(self, name: str) -> int:
        number = self.accounts[name].number
        charges = [b.charged.get(name, (-1, 0)) for b in self.bookings]
        return sum(units for window, units in charges if window == number)

    def reserved(self, name: str) -> int:
        return sum(b.units for b in self.bookings if b.open and name in b.accounts)

    def renew(self, name: str) -> None:
        account = self.accounts[name]
        if account.window and (account.end is None or self.now >= account.end):
            account.number, account.end = account.number + 1, self.now + account.window

    def book(self, units: int, *names: str) -> Booking | None:
        for name in names:
            self.renew(name)
        for name in names:
            if self.used(name) + self.reserved(name) + units > self.accounts[name].limit:
                return None
        self.bookings.append(Booking(names, units))
        return self.bookings[-1]

    def settle(self, booking: Booking, units: int) -> bool:
        if not booking.open:
            return False
        booking.open = False
        for name in booking.accounts:
            self.renew(name)
            booking.charged[name] = self.accounts[name].number, units
        return True

    def place(self, principal: str) -> tuple[str, str] | None:
        mine = [(d, *v) for d, v in self.devices.items() if v[1] == principal and v[3]]
        if len(mine) != 1:
            return None
        device, household, _, board, _ = mine[0]
        usable = board == self.boards[principal] and self.households[household][1]
        return (device, household) if usable else None

    def valid(self, token: str) -> Token | None:
        known = self.tokens.get(token)
        alive = known and not known.revoked and known.start <= self.now < known.end
        return known if alive else None


class World:
    """Two households. `north` has two robots, `south` has a sim. A spare device allows rebinding."""

    def __init__(self, api: SimpleNamespace) -> None:
        self.api, self.model = api, Model()
        limits = api.Limits(2, 1, api.Quota(3, 1_000), 3, 500)
        self.directory = api.Directory()
        self.access = api.AccessControl(self.directory, limits, lambda: self.model.now)
        self.seen: list[Seen] = []
        self.usage: list[tuple[Any, Booking]] = []
        self.answers: set[tuple[str, int]] = set()
        self.model.accounts |= {
            "slots": Account(2, None),
            "demo slots": Account(1, None),
            "demo": Account(3, 1_000),
        }
        self.serial = 0
        for name in ("north", "south"):
            self.household(name, True)
        self.device("device-a", "north", "robot-a", "t25s", True)
        self.device("device-b", "north", "robot-b", "t25s", True)
        self.device("device-c", "south", "sim-c", "sim", True)
        self.device("spare", "south", "robot-a", "t25s", False)
        for principal, board in (("robot-a", "t25s"), ("robot-b", "t25s"), ("sim-c", "sim")):
            self.model.boards[principal], self.model.eras[principal] = board, 0
            credential = self._credential(principal, 1, 0, FOREVER)
            self.directory.enroll(principal, api.Board(board), credential)
        self.check()

    # Owner steps

    def tick(self, ms: int) -> None:
        self.model.now += ms

    def household(self, name: str, enabled: bool) -> None:
        self.serial += 1
        features = frozenset({f"{name}-tools", f"{name}-{self.serial}"})
        quota = self.api.Quota(5, 1_000)
        with_eras = self._places()
        self.directory.put_household(self.api.Household(name, features, quota, enabled))
        self.model.households[name] = features, enabled
        self.model.accounts.setdefault(f"household {name}", Account(5, 1_000))
        self._new_eras(with_eras)

    def device(self, name: str, household: str, principal: str, board: str, on: bool) -> None:
        with_eras = self._places()
        board_value, quota = self.api.Board(board), self.api.Quota(4, 1_000)
        self.directory.put_device(
            self.api.Device(name, household, principal, board_value, quota, on)
        )
        self.model.devices[name] = household, principal, board, on
        self.model.accounts.setdefault(f"device {name}", Account(4, 1_000))
        self._new_eras(with_eras)

    def rotate(self, principal: str, delay: int, life: int, overlap: int) -> None:
        mine = [t for t in self.model.tokens.values() if t.principal == principal]
        now, newest = self.model.now, max(t.generation for t in mine)
        credential = self._credential(principal, newest + 1, now + delay, now + delay + life)
        self.directory.rotate(principal, credential, now + overlap)
        for token in mine:
            token.end = min(token.end, now + overlap)

    def revoke(self, principal: str, back: int | None) -> None:
        """Revoke everything, or everything except the newest `back` generations."""
        mine = [t for t in self.model.tokens.values() if t.principal == principal]
        newest = max(t.generation for t in mine)
        through = None if back is None else newest - back
        self.directory.revoke(principal, through)
        for token in mine:
            token.revoked |= token.generation <= newest - (back or 0)
        self.model.eras[principal] += 1

    # Client steps

    def connect(self, token: str, listener: str, shape: str, lies: bool) -> None:
        m = self.model
        status, method, path, host, upgrade = SHAPES[shape]
        known = m.valid(token)
        booking = slot = older = where = None
        if not status:
            place = m.place(known.principal) if known else None
            if known is None:
                status = 401
            elif m.boards[known.principal] not in LISTENERS[listener]:
                status = 403
            elif place is None:
                status = 409
            else:
                where = (*place, m.eras[known.principal])
                accounts = f"device {place[0]}", f"household {place[1]}"
                booking = m.book(1, *accounts)
                live = [s for s in self.seen if s.owner == known.principal and not s.ended]
                older = live[0] if live else None
                if booking and older:
                    self._end(older)
                slot = m.book(1, "slots") if booking else None
                if booking and not slot:
                    m.settle(booking, 0)
                status = 429 if not booking else 101 if slot else 503
        headers = [("Host", host), *upgrade, *(LIES if lies else [])]
        headers += [("Authorization", f"Bearer {token}"), ("Cookie", "mikrobi_demo=g1")]
        boards = frozenset(self.api.Board(b) for b in LISTENERS[listener])
        gate = self.api.DeviceListener(DEVICE_HOST, boards)
        got = self.access.admit(gate, method, f"/mikrobi/v1/{path}", headers)
        self._outcome("connect", got, status)
        if status == 101:
            assert known and where and booking and slot
            features = m.households[where[1]][0]
            admitted = Seen(got, known.principal, where, features, booking, slot, accounts)
            self.seen.append(admitted)
            kind = "RobotPrincipal" if m.boards[known.principal] == "t25s" else "SimPrincipal"
            agree("principal type", type(got.principal).__name__, kind)

    def grant(self, passed: bool, foreign: bool) -> None:
        m, self.serial = self.model, self.serial + 1
        secret = f"g{self.serial}"
        m.grants = {g: end for g, end in m.grants.items() if m.now < end}
        status = 403 if foreign or not passed else 503 if len(m.grants) >= 3 else 204
        origin = "https://other.test" if foreign else DEMO_ORIGIN
        got = self.access.open_demo_session(
            self.api.DemoListener(DEMO_HOST, DEMO_ORIGIN),
            "POST",
            "/mikrobi/v1/demo/session",
            [("Host", DEMO_HOST), ("Origin", origin)],
            challenge_passed=passed,
            grant=self.api.Digest.of(secret),
        )
        self._outcome("grant", got, status)
        if status == 204:
            m.grants[secret] = m.now + 500

    def visit(self, grant: str, foreign: bool) -> None:
        m = self.model
        booking = slot = None
        status = 403
        if not foreign:
            status = 101 if m.now < m.grants.pop(grant, 0) else 401
        if status == 101:
            booking = m.book(1, "demo")
            slot = m.book(1, "demo slots") if booking else None
            if booking and not slot:
                m.settle(booking, 0)
            status = 429 if not booking else 101 if slot else 503
        origin = "https://other.test" if foreign else DEMO_ORIGIN
        headers = [("Host", DEMO_HOST), ("Origin", origin), *UPGRADE]
        headers += [("Cookie", f"mikrobi_demo={grant}"), ("Authorization", "Bearer robot-a.1")]
        gate = self.api.DemoListener(DEMO_HOST, DEMO_ORIGIN)
        got = self.access.admit(gate, "GET", "/mikrobi/v1/demo/", headers)
        self._outcome("visit", got, status)
        if status == 101:
            assert booking and slot
            self.seen.append(Seen(got, None, None, frozenset(), booking, slot, ("demo",)))
            agree("principal type", type(got.principal).__name__, "DemoPrincipal")

    # Session owner steps. They also hit admissions that ended long ago.

    def commit(self, index: int) -> None:
        if self.seen:
            seen = self.seen[index % len(self.seen)]
            want = self._current(seen) and not seen.upgraded
            if want:
                seen.upgraded = self.model.settle(seen.charge, 1)
            agree("commit", self.access.commit(seen.handle), want)

    def release(self, index: int) -> None:
        if self.seen:
            seen = self.seen[index % len(self.seen)]
            want = not seen.ended
            self._end(seen)
            agree("release", self.access.release(seen.handle), want)

    def use(self, index: int, units: int) -> None:
        if self.seen:
            seen = self.seen[index % len(self.seen)]
            allowed = self._current(seen) and seen.upgraded
            booking = self.model.book(units, *seen.accounts) if allowed else None
            got = self.access.reserve_usage(seen.handle, units)
            agree("use", got is not None, booking is not None)
            if booking:
                self.usage.append((got, booking))

    def settle(self, index: int, used: int) -> None:
        if self.usage:
            handle, booking = self.usage[index % len(self.usage)]
            used = min(used, booking.units)
            want = self.model.settle(booking, used)
            agree("settle", self.access.settle_usage(handle, used), want)

    # Comparison

    def check(self) -> None:
        access, m = self.access, self.model
        real = {"slots": access.device_slots, "demo slots": access.demo_slots}
        real["demo"] = access.demo_budget
        for device in m.devices:
            for household in m.households:
                scope = self.api.Scope("", device, household, 0)
                pair = self.directory.budgets(scope)
                real |= {f"device {device}": pair[0], f"household {household}": pair[1]}
        for name, budget in real.items():
            want = m.used(name), m.reserved(name)
            agree("budget", (budget.used, budget.reserved), want)
            agree("used + free", budget.used + budget.reserved + budget.free, budget.quota.units)
            agree("oversubscribed", budget.free < 0, False)
        live = [s for s in self.seen if not s.ended and s.owner]
        agree("one per principal", len({s.owner for s in live}), len(live))
        for seen in self.seen:
            agree("current", access.is_current(seen.handle), self._current(seen))
            if seen.where is None:
                continue
            principal = seen.handle.principal
            scope = principal.scope
            place = scope.principal, scope.device, scope.household
            agree("scope", place, (seen.owner, *seen.where[:2]))
            agree("policy", principal.features, seen.features)
            agree("current", self.directory.holds(scope), self._holds(seen))
            for other in live:
                same = (seen.owner, seen.where) == (other.owner, other.where)
                agree("scope equality", scope == other.handle.principal.scope, same)

    def _outcome(self, topic: str, got: Any, status: int) -> None:
        denied = isinstance(got, self.api.Denial)
        agree(topic, got.status if denied else 101 if got else 204, status)
        self.answers.add((topic, status))
        if denied:
            agree("retry-after", bool(got.retry_after_s), status in (429, 503))

    def _credential(self, principal: str, generation: int, start: int, end: int) -> Any:
        token = f"{principal}.{generation}"
        self.model.tokens[token] = Token(principal, generation, start, end)
        return self.api.Credential(self.api.Digest.of(token), generation, start, end)

    def _places(self) -> dict[str, tuple[str, str] | None]:
        return {p: self.model.place(p) for p in self.model.eras}

    def _new_eras(self, before: dict[str, tuple[str, str] | None]) -> None:
        for principal, place in before.items():
            self.model.eras[principal] += place != self.model.place(principal)

    def _holds(self, seen: Seen) -> bool:
        assert seen.owner
        place = self.model.place(seen.owner)
        return place is not None and seen.where == (*place, self.model.eras[seen.owner])

    def _current(self, seen: Seen) -> bool:
        return not seen.ended and (seen.owner is None or self._holds(seen))

    def _end(self, seen: Seen) -> None:
        if not seen.ended:
            seen.ended = True
            self.model.settle(seen.charge, 0)
            self.model.settle(seen.slot, 0)


PRINCIPALS = "robot-a", "robot-b", "sim-c"
TICKS = 1, 100, 400, 500, 1_000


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
        world.device(name, pick(["north", "south"]), principal, board, rng.random() < 0.6)

    def rotate() -> None:
        world.rotate(pick(PRINCIPALS), pick([0, 0, 300]), pick([400, FOREVER]), pick([0, 600]))

    def visit() -> None:
        spent = [f"g{serial}" for serial in range(1, world.serial + 1)]
        world.visit(pick([*world.model.grants, *spent[-3:], "none"]), rng.random() < 0.1)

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
        (2, rotate),
        (1, move),
        (1, lambda: world.household(pick(["north", "south"]), rng.random() < 0.8)),
        (2, lambda: world.grant(rng.random() < 0.9, rng.random() < 0.1)),
        (3, visit),
    ]
    weights, actions = zip(*moves, strict=True)
    for _ in range(steps):
        rng.choices(actions, weights)[0]()
        world.check()
    return world
