"""An independent reference for admission, and the driver that compares the package with it.

The model recomputes every answer from history: bookings, tokens and an era per principal. The
package keeps counters and epochs instead. `World` applies each step to both sides.
"""

from dataclasses import dataclass, field
from importlib import import_module
from types import SimpleNamespace
from typing import Any

MODULES = ("principals", "credentials", "quotas", "directory", "admission")
FOREVER = 10**9
DEVICE_HOST = "robot.test"
DEMO_SITES = [  # Host and origin. The other two differ from the first in one of them.
    ("demo-api.test", "https://demo.test"),
    ("demo-api-2.test", "https://demo.test"),
    ("demo-api.test", "https://demo-2.test"),
]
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
    seen_ended: bool = False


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
    """`now` is monotonic. UTC runs with it, but can be adjusted by any amount."""

    def __init__(self) -> None:
        self.now = 1_000
        self.utc = 500_000
        self.accounts: dict[str, Account] = {}
        self.bookings: list[Booking] = []
        self.tokens: dict[str, Token] = {}
        self.boards: dict[str, str] = {}
        self.eras: dict[str, int] = {}
        self.devices: dict[str, tuple[str, str, str, bool]] = {}  # household, principal, board, on
        self.households: dict[str, tuple[frozenset[str], bool]] = {}
        self.grants: dict[str, tuple[int, int]] = {}  # site, end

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

    def change_window(self, name: str, window: int | None) -> None:
        account = self.accounts[name]
        if account.window and account.end is not None and self.now >= account.end:
            account.number, account.end = account.number + 1, None
        if window is None:
            pass  # The old end stays, for a window that is set later.
        elif account.window is None or (account.window != window and account.end is not None):
            end = self.now + window
            account.end = end if account.end is None else max(account.end, end)
        account.window = window

    def book(self, units: int, *names: str) -> Booking | None:
        for name in names:
            account = self.accounts[name]
            ended = account.window and (account.end is None or self.now >= account.end)
            used = 0 if ended else self.used(name)
            if used + self.reserved(name) + units > account.limit:
                return None
        for name in names:
            self.renew(name)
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

    def observe_utc(self) -> None:
        for token in self.tokens.values():
            token.seen_ended |= self.utc >= token.end

    def valid(self, token: str) -> Token | None:
        """Without observing the clock, so that a walk can look ahead."""
        known = self.tokens.get(token)
        dead = not known or known.revoked or known.seen_ended
        return known if known and not dead and known.start <= self.utc < known.end else None


class World:
    """Two households. `north` has two robots, `south` has a sim. A spare device allows rebinding."""

    def __init__(self, api: SimpleNamespace) -> None:
        self.api, self.model = api, Model()
        limits = api.Limits(2, 1, api.Quota(2, 1_000), 3, 500)
        clocks = api.Clocks(utc_ms=lambda: self.model.utc, monotonic_ms=lambda: self.model.now)
        self.directory = api.Directory(clocks)
        self.access = api.AccessControl(self.directory, limits)
        self.seen: list[Seen] = []
        self.kept: list[tuple[Any, str, tuple[str, str, int] | None]] = []
        self.usage: list[tuple[Any, Booking]] = []
        self.answers: set[tuple[str, int]] = set()
        self.model.accounts |= {
            "slots": Account(2, None),
            "demo slots": Account(1, None),
            "demo": Account(2, 1_000),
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
            self.model.observe_utc()
        self.check()

    # Owner steps

    def tick(self, ms: int) -> None:
        self.model.now += ms
        self.model.utc += ms

    def adjust_utc(self, ms: int) -> None:
        self.model.utc += ms

    def roll_back_over_an_expiry(self, owner: str, ahead: int, back: int) -> None:
        """Go to the end of a credential or past it, look once, and step back."""
        ends = {t: v.end for t, v in self.model.tokens.items() if v.principal == owner}
        near = [token for token, end in ends.items() if end < FOREVER]
        if near:
            self.adjust_utc(ends[near[-1]] + ahead - self.model.utc)
            self.connect("forged", "both", "good", False)
            self.adjust_utc(-back)
            self.connect(near[-1], "both", "good", False)

    def window(self, account: str, window: int | None) -> None:
        """Only the quota changes, so no binding and no era does."""
        kind, name = account.split()
        self.model.change_window(account, window)
        quota = self.api.Quota(self.model.accounts[account].limit, window)
        if kind == "device":
            household, principal, board, on = self.model.devices[name]
            owner = household, principal, self.api.Board(board)
            self.directory.put_device(self.api.Device(name, *owner, quota, on))
        else:
            features, enabled = self.model.households[name]
            self.directory.put_household(self.api.Household(name, features, quota, enabled))

    def household(self, name: str, enabled: bool) -> None:
        self.serial += 1
        features = frozenset({f"{name}-tools", f"{name}-{self.serial}"})
        account = self.model.accounts.setdefault(f"household {name}", Account(4, 1_000))
        self.model.change_window(f"household {name}", account.window)
        quota = self.api.Quota(account.limit, account.window)
        with_eras = self._places()
        self.directory.put_household(self.api.Household(name, features, quota, enabled))
        self.model.households[name] = features, enabled
        self._new_eras(with_eras)

    def device(self, name: str, household: str, principal: str, board: str, on: bool) -> None:
        with_eras = self._places()
        account = self.model.accounts.setdefault(f"device {name}", Account(4, 1_000))
        self.model.change_window(f"device {name}", account.window)
        board_value, quota = self.api.Board(board), self.api.Quota(account.limit, account.window)
        self.directory.put_device(
            self.api.Device(name, household, principal, board_value, quota, on)
        )
        self.model.devices[name] = household, principal, board, on
        self._new_eras(with_eras)

    def rotate(self, principal: str, delay: int, life: int, overlap: int) -> None:
        mine = [t for t in self.model.tokens.values() if t.principal == principal]
        now, newest = self.model.utc, max(t.generation for t in mine)
        credential = self._credential(principal, newest + 1, now + delay, now + delay + life)
        self.directory.rotate(principal, credential, now + overlap)
        for token in mine:
            token.end = min(token.end, now + overlap)
        self.model.observe_utc()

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
        if not status:
            m.observe_utc()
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

    def keep(self, token: str) -> None:
        """Authenticate now, resolve later: `check` watches what the result still gives."""
        self.model.observe_utc()
        known = self.model.valid(token)
        got = self.directory.authenticate(self.api.Digest.of(token))
        agree("authenticated", got is not None, known is not None)
        if known:
            place = self.model.place(known.principal)
            where = (*place, self.model.eras[known.principal]) if place else None
            self.kept = [*self.kept[-4:], (got, known.principal, where)]

    def grant(self, passed: bool, foreign: bool, site: int = 0) -> None:
        m, self.serial = self.model, self.serial + 1
        secret = f"g{self.serial}"
        m.grants = {g: v for g, v in m.grants.items() if m.now < v[1]}
        status = 403 if foreign or not passed else 503 if len(m.grants) >= 3 else 204
        host, own = DEMO_SITES[site]
        got = self.access.open_demo_session(
            self.api.DemoListener(host, own),
            "POST",
            "/mikrobi/v1/demo/session",
            [("Host", host), ("Origin", "https://other.test" if foreign else own)],
            challenge_passed=passed,
            grant=self.api.Digest.of(secret),
        )
        self._outcome("grant", got, status)
        if status == 204:
            m.grants[secret] = site, m.now + 500

    def visit(self, grant: str, foreign: bool, site: int = 0) -> None:
        m = self.model
        booking = slot = None
        status = 403
        if not foreign:
            issued, end = m.grants.get(grant, (None, 0))
            if issued == site:
                del m.grants[grant]
            status = 101 if issued == site and m.now < end else 401
        if status == 101:
            booking = m.book(1, "demo")
            slot = m.book(1, "demo slots") if booking else None
            if booking and not slot:
                m.settle(booking, 0)
            status = 429 if not booking else 101 if slot else 503
        host, own = DEMO_SITES[site]
        origin = "https://other.test" if foreign else own
        headers = [("Host", host), ("Origin", origin), *UPGRADE]
        headers += [("Cookie", f"mikrobi_demo={grant}"), ("Authorization", "Bearer robot-a.1")]
        gate = self.api.DemoListener(host, own)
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
        access, m, directory = self.access, self.model, self.directory
        service = access.inspect_usage()
        real = {"slots": service.device_slots, "demo slots": service.demo_slots}
        real["demo"] = service.demo
        real |= {f"device {name}": directory.inspect_device_usage(name) for name in m.devices}
        for name in m.households:
            real[f"household {name}"] = directory.inspect_household_usage(name)
        for name, usage in real.items():
            want = m.used(name), m.reserved(name)
            agree("budget", (usage.used, usage.reserved), want)
            limit = m.accounts[name].limit
            agree("used + free", usage.used + usage.reserved + usage.free, limit)
            agree("oversubscribed", usage.free < 0, False)
        self._check_kept()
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
            self._check_scope(seen, scope)
            for other in live:
                same = (seen.owner, seen.where) == (other.owner, other.where)
                agree("scope equality", scope == other.handle.principal.scope, same)

    def _check_scope(self, seen: Seen, scope: Any) -> None:
        """Only the exact current scope reaches budgets. One wrong field is enough to lose them."""
        holds, directory = self._holds(seen), self.directory
        agree("current", directory.holds(scope), holds)
        agree("session budgets", directory.session_budgets(scope) is not None, holds)
        if holds:
            fields = scope.principal, scope.device, scope.household, scope.epoch
            forged = "robot-b", "device-b", "south", scope.epoch + 1
            other = "sim-c", "device-c", "north", scope.epoch - 1
            for index in range(4):
                for wrong in (forged[index], other[index]):
                    if wrong != fields[index]:
                        fake = self.api.Scope(*fields[:index], wrong, *fields[index + 1 :])
                        agree("foreign scope", directory.session_budgets(fake) is None, True)
                        agree("foreign scope", directory.holds(fake), False)

    def _check_kept(self) -> None:
        for identity, owner, where in self.kept:
            place = self.model.place(owner)
            same = place is not None and where == (*place, self.model.eras[owner])
            principal = self.directory.resolve(identity)
            agree("kept identity", principal is not None, same)
            if place and same:
                agree("policy", principal.features, self.model.households[place[1]][0])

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
