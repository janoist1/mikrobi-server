"""What one day may cost. It holds across restarts, or a restart loop would spend without end.

    async with opened_day(file, limit_eur, turns, utc_ms) as day:
        Chosen(providers, day, ...)      # an Allowance, as the Trial of one run
        open_gateway(..., day, ...)      # an Account, for the requests of turns
        open_gateway(..., Notes(day), ...)

Prices are those of tools/talk/live.py, list prices without VAT, and one USD counts as one EUR.
Speech to text is 1 an hour, the voice 16 a million characters, the model at most 5 a million
tokens in and 25 out. Whoever chooses a dearer model makes the limit wrong.

Invariants
    A charge comes before the provider gets what it pays for. The charges of a day never exceed
    the limit, whatever reconnects, restarts or runs at the same time.
    The model is asked only while a tale and its voice are left, so that the limit cuts off none.
    Below TURN, or while the model rests, a turn may still start as long as OWN is left. It listens
    and says what needs no model, such as a new volume, and pays for both. A turn that would ask
    the model says why it does not.
    A request to the model is charged with its whole reserve, and what it did not use comes back
    with its report. Without one, as after a cancel, all of it stays charged. That bounds the
    money as long as the gateway keeps to max_tokens.
    NOTICES sentences a day are paid from a part that nothing else can use.
    A day begins at midnight of ZONE. The clock may go back by a day, but the day does not. A day
    that is further ahead came from a wrong clock. Then its sums become those of today.
    After FAILURES requests in a row that the model did not answer none is made for REST_S.
    That is told in other words than the limit.
    The number of turns counts every turn but those that a resting model could not answer. Once it
    is reached none starts.
What is lost
    The file follows the charges PAUSE_S later, or as fast as the card can write. What came after
    the last write is unknown after a crash, so the next start charges one TURN for it. With a
    slow card or several robots it can have been more.
    A file that cannot be read counts as a day that is used up. One that cannot be written stops
    new turns until it can. The server does not start if that is so from the beginning.
"""

import json
from asyncio import Event, get_running_loop, timeout, to_thread
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
from os import O_CREAT, O_DIRECTORY, O_NOFOLLOW, O_RDONLY, O_TRUNC, O_WRONLY, close, fsync, replace
from os import open as os_open
from pathlib import Path
from time import monotonic
from zoneinfo import ZoneInfo

from addon.speech.trial import SENDS
from addon.v1.house import ZONE
from mikrobi.identity.admission import Admission
from mikrobi.identity.quotas import Reservation
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, TALE_TOKENS, TALE_UNITS
from mikrobi.runtime.diagnostics import report

EURO = 1_000_000_000  # The unit is a billionth of a euro, so that every price is whole.
PER_BYTE = 9  # 1 EUR an hour of 16 kHz PCM is 8.7.
PER_CHAR = 16_000
PER_TOKEN_IN, PER_TOKEN_OUT = 5_000, 25_000

SPENT = "Mára elfogyott a beszélgetésre szánt keret. Holnap újra beszélgethetünk!"
BROKEN = "Most nem tudok beszélgetni. Kérlek, szólj egy felnőttnek!"
DOWN = "Most nem érem el azt, aki a válaszokban segít. Próbáljuk meg pár perc múlva!"
FAILURES = 3
REST_S = 300.0
NOTICES = 20
NOTICE = SENDS * max(len(SPENT), len(BROKEN)) * PER_CHAR
DIGESTS = 4  # Requests for the notes on finished days.
KEPT = 3  # Turns that they leave.
PAUSE_S = 1.0
RETRY_S = 10.0


def price(used: int, reserve: int) -> int:
    """The most that so many tokens can cost. The report does not tell the two kinds apart."""
    out = min(used, MAX_TOKENS if reserve <= ATTEMPT_UNITS else TALE_TOKENS)
    return out * PER_TOKEN_OUT + (used - out) * PER_TOKEN_IN


# A whole tale: a minute of upload with its repetition, the model, and 2,300 characters.
LISTENING = 60 * 32_000 * PER_BYTE
ANSWER = price(TALE_UNITS, TALE_UNITS) + SENDS * 2_300 * PER_CHAR
TURN = LISTENING + ANSWER
OWN = LISTENING + SENDS * 2_300 * PER_CHAR  # A long answer can be said again.


@dataclass(slots=True)
class Account:
    """What the file has. `day` is an ISO date."""

    day: str
    spent: int = 0
    turns: int = 0
    notices: int = 0
    digests: int = 0
    open: bool = True
    """A server uses it. Still so at a start: the last one did not stop in order."""


def _load(file: Path) -> Account | None:
    """None if there is no file. ValueError if it says nothing that can be used."""
    try:
        descriptor = os_open(file, O_RDONLY | O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with open(descriptor, "rb") as source:
        found = json.loads(source.read(4096))
    if not isinstance(found, dict) or found.keys() != {field.name for field in fields(Account)}:
        raise ValueError
    day = found.pop("day")
    if type(day) is not str or date.fromisoformat(day).isoformat() != day:
        raise ValueError
    if type(is_open := found.pop("open")) is not bool:
        raise ValueError
    if any(type(count) is not int or count < 0 for count in found.values()):
        raise ValueError
    return Account(day, **found, open=is_open)


def _save(file: Path, text: str) -> None:
    """The old file or the new one, also after a power cut."""
    stage = file.with_name(file.name + ".new")
    with open(os_open(stage, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0o600), "w") as target:
        target.write(text)
        target.flush()
        fsync(target.fileno())
    replace(stage, file)
    folder = os_open(file.parent, O_RDONLY | O_DIRECTORY)
    try:
        fsync(folder)
    finally:
        close(folder)


class Day:
    """Pre: used on one loop. Made by opened_day()."""

    def __init__(
        self,
        limit: int,
        turns: int,
        utc_ms: Callable[[], int],
        now_s: Callable[[], float] = monotonic,
    ) -> None:
        if limit < TURN + NOTICES * NOTICE or turns < 1:
            raise ValueError("a day needs the money for a turn")
        self.limit = limit
        self.max_turns = turns
        self._ordinary = limit - NOTICES * NOTICE
        self._utc_ms = utc_ms
        self._now_s = now_s
        self._failures = 0
        self._rest_until: float | None = None
        self._zone = ZoneInfo(ZONE)
        self._open: dict[Reservation, tuple[str, int]] = {}
        self._changed = Event()
        self.broken = False
        """The file cannot be written now."""
        self._account = Account(self._today())

    def _today(self) -> str:
        return datetime.fromtimestamp(self._utc_ms() / 1_000, self._zone).date().isoformat()

    @property
    def account(self) -> Account:
        """That of today. Read only."""
        if (today := self._today()) > self._account.day:
            self._account = Account(today)
        elif today < self._account.day:
            ahead = date.fromisoformat(self._account.day) - date.fromisoformat(today)
            if ahead.days > 1:
                self._account.day = today
                self._changed.set()
        return self._account

    @property
    def left(self) -> int:
        """What turns may still use."""
        account = self.account
        return self._ordinary + account.notices * NOTICE - account.spent

    def _pay(self, cost: int) -> bool:
        if cost > self.left:
            return False
        self.account.spent += cost
        self._changed.set()
        return True

    def _back(self, cost: int) -> None:
        account = self.account
        account.spent = max(0, account.spent - cost)
        self._changed.set()

    # Allowance

    @property
    def over(self) -> bool:
        """No new turn gets an answer of the model."""
        return self.broken or self._used_up or self.resting

    @property
    def _used_up(self) -> bool:
        return self.account.turns >= self.max_turns or self.left < TURN

    @property
    def closed(self) -> bool:
        return self.broken or self.account.turns >= self.max_turns or self.left < OWN

    @property
    def may_ask(self) -> bool:
        """For a turn that runs, so it is one of the day and has paid for what it heard."""
        return not self.resting and self.left >= ANSWER

    @property
    def resting(self) -> bool:
        """The model did not answer, and it is too early to ask again."""
        return self._rest_until is not None and self._now_s() < self._rest_until

    def answered(self, ok: bool) -> None:
        """How a request of a turn went. After a rest one failure is enough for the next."""
        self._failures = 0 if ok else self._failures + 1
        if ok:
            self._rest_until = None
        elif self._failures >= FAILURES:
            self._rest_until = self._now_s() + REST_S
            report("model_rests", failures=self._failures)

    def start_turn(self) -> None:
        self.account.turns += 1
        self._changed.set()

    def recognize(self, pcm: bytes) -> bool:
        return self._pay(len(pcm) * PER_BYTE)

    def synthesize(self, chars: int) -> bool:
        return self._pay(chars * PER_CHAR)

    def unspoken(self, chars: int) -> None:
        self._back(chars * PER_CHAR)

    def notice(self) -> str | None:
        """Each one adds its price to what may be used. DOWN needs none, as there is money left."""
        if not self.broken and not self._used_up:
            return DOWN
        account = self.account
        if account.notices >= NOTICES:
            return None
        if account.notices == 0:
            report("day_over", turns=account.turns, cents=account.spent * 100 // EURO)
        account.notices += 1
        self._changed.set()
        return BROKEN if self.broken else SPENT

    def refused(self) -> str | None:
        """What it has heard stays paid."""
        if self.resting:
            self.account.turns = max(0, self.account.turns - 1)  # It may have begun yesterday.
            self._changed.set()
        return self.notice()

    # The account of the gateway

    def is_current(self, admission: Admission) -> bool:
        """As Purse in tools/talk/live.py: the fence ends a void session."""
        return True

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        if not self._pay(cost := price(units, units)):
            return None
        self._open[reservation := Reservation(units)] = self.account.day, cost
        return reservation

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        day, cost = self._open.pop(reservation, ("", 0))
        if day == self.account.day:  # What yesterday paid does not come back today.
            self._back(cost - price(used, reservation.units))
        return bool(day)

    # The file

    async def follow(self, file: Path, closing: Event) -> None:
        """Write each change, the last one also after `closing`. A slow card delays no turn."""
        while not (closing.is_set() and not self._changed.is_set()):
            await self._changed.wait()
            self._changed.clear()
            self._account.open = not closing.is_set()
            try:
                await to_thread(_save, file, json.dumps(asdict(self._account)))
            except OSError:
                if not self.broken:
                    report("spend_failed")
                self.broken = True
                if closing.is_set():
                    return
                self._changed.set()
            else:
                self.broken = False
            with suppress(TimeoutError):
                async with timeout(RETRY_S if self.broken else PAUSE_S):
                    await closing.wait()

    def resume(self, file: Path) -> None:
        """Before the loop has anything else to do. OSError if the file cannot be written."""
        try:
            found = _load(file)
        except (OSError, ValueError):
            report("spend_unreadable")
            self._account.spent = self._ordinary
        else:
            if found is not None:
                self._account = found
                if found.open:
                    account = self.account  # Of today, whichever day the crash was.
                    account.spent = max(account.spent, min(account.spent + TURN, self._ordinary))
        self._account.open = True
        _save(file, json.dumps(asdict(self._account)))


class Notes:
    """The same money as the account of the notes on finished days (SV-060)."""

    def __init__(self, day: Day) -> None:
        self._day = day

    def is_current(self, admission: Admission) -> bool:
        return True

    def reserve_usage(self, admission: Admission, units: int) -> Reservation | None:
        day = self._day
        if (
            day.over
            or day.account.digests >= DIGESTS
            or day.left < price(units, units) + KEPT * TURN
        ):
            return None
        reservation = day.reserve_usage(admission, units)
        day.account.digests += reservation is not None
        return reservation

    def settle_usage(self, reservation: Reservation, used: int) -> bool:
        return self._day.settle_usage(reservation, used)


@asynccontextmanager
async def opened_day(
    file: Path, limit_eur: float, turns: int, utc_ms: Callable[[], int]
) -> AsyncIterator[Day]:
    day, closing = Day(round(limit_eur * 100) * (EURO // 100), turns, utc_ms), Event()
    day.resume(file)
    following = get_running_loop().create_task(day.follow(file, closing))
    try:
        yield day
    finally:
        closing.set()
        day._changed.set()
        await following
