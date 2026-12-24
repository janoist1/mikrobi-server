"""The money of a day: never above the limit, and not forgotten by a restart."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from addon.speech.trial import SENDS
from addon.supervisor import spend
from addon.supervisor.spend import DIGESTS, EURO, KEPT, NOTICE, NOTICES, TURN, Day, Notes, price
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.language import pack
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, TALE_TOKENS, TALE_UNITS
from tests.pr_030.private import until

WHO = Admission(DemoPrincipal())
SECOND_OF_SPEECH = bytes(32_000)


class Wall:
    def __init__(self) -> None:
        self.at = datetime(2026, 1, 10, 12, tzinfo=UTC)

    def __call__(self) -> int:
        return round(self.at.timestamp() * 1_000)


@pytest.fixture
def wall() -> Wall:
    return Wall()


@pytest.fixture(autouse=True)
def said(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = []
    monkeypatch.setattr(spend, "report", lambda event, **f: lines.append({"event": event, **f}))
    return lines


def test_the_prices_are_not_below_those_of_the_live_run() -> None:
    assert 3_600 * len(SECOND_OF_SPEECH) * spend.PER_BYTE >= EURO
    assert 1_000_000 * spend.PER_CHAR == 16 * EURO
    assert (
        price(TALE_UNITS, TALE_UNITS) == (TALE_UNITS - TALE_TOKENS) * 5_000 + TALE_TOKENS * 25_000
    )
    assert price(100, ATTEMPT_UNITS) == 100 * 25_000
    assert price(5_000, ATTEMPT_UNITS) == MAX_TOKENS * 25_000 + (5_000 - MAX_TOKENS) * 5_000
    assert 0.19 < TURN / EURO < 0.21 and NOTICES * NOTICE < EURO // 20


def test_nothing_goes_beyond_the_limit(wall: Wall) -> None:
    """Whatever comes in whatever order, also with two requests at once."""
    day, held = Day(EURO, 1_000, wall), []
    turns = 0
    while not day.over:
        day.start_turn()
        turns += 1
        assert day.recognize(SECOND_OF_SPEECH * 5) and day.synthesize(SENDS * 200)
        asked = day.reserve_usage(WHO, TALE_UNITS)
        assert asked is not None, "a turn started that could not ask"
        assert day.settle_usage(asked, 3_000)
    assert turns > 5
    while (more := day.reserve_usage(WHO, ATTEMPT_UNITS)) is not None:
        held.append(more)
    while day.synthesize(1):
        pass
    while day.recognize(b"12"):
        pass
    assert day.account.spent <= day.limit - NOTICES * NOTICE
    for _ in range(NOTICES):
        assert day.notice() == pack.notices.SPENT
        assert day.synthesize(SENDS * len(pack.notices.SPENT))
    assert day.notice() is None and not day.synthesize(SENDS * len(pack.notices.SPENT))
    assert day.account.spent <= day.limit


def test_our_own_turns_go_on_within_the_limit(wall: Wall) -> None:
    """They listen and speak, so they cost money too."""
    day = Day(EURO, 1_000, wall)
    while day.left >= spend.ANSWER:
        assert day.synthesize(100)
    assert day.over and not day.may_ask, "a tale would be cut off"
    turns = 0
    while not day.closed:
        day.start_turn()
        turns += 1
        # The longest upload, sent twice, and the longest answer that can be said again.
        assert day.recognize(SECOND_OF_SPEECH * 60) and day.synthesize(SENDS * 2_300)
    assert turns >= 1 and day.account.spent <= day.limit - NOTICES * NOTICE
    assert day.notice() == pack.notices.SPENT


def test_a_turn_that_has_listened_may_still_ask(wall: Wall) -> None:
    day = Day(EURO, 1, wall)
    while day.left >= TURN + 100 * spend.PER_CHAR:
        assert day.synthesize(100)
    day.start_turn()
    assert day.recognize(SECOND_OF_SPEECH * 60) and day.may_ask
    assert day.reserve_usage(WHO, TALE_UNITS) and day.synthesize(SENDS * 2_300)


def test_a_request_without_a_report_costs_its_reserve(wall: Wall) -> None:
    day = Day(EURO, 9, wall)
    asked = day.reserve_usage(WHO, ATTEMPT_UNITS)
    assert asked is not None and day.account.spent == price(ATTEMPT_UNITS, ATTEMPT_UNITS)
    assert day.settle_usage(asked, ATTEMPT_UNITS)
    assert day.account.spent == price(ATTEMPT_UNITS, ATTEMPT_UNITS)
    assert not day.settle_usage(asked, 0), "settled twice"
    unsent = day.reserve_usage(WHO, ATTEMPT_UNITS)
    assert unsent is not None and day.settle_usage(unsent, 0)
    assert day.account.spent == price(ATTEMPT_UNITS, ATTEMPT_UNITS)


def test_the_number_of_turns_is_a_limit_too(wall: Wall) -> None:
    day = Day(20 * EURO, 2, wall)
    for _ in range(2):
        assert not day.over
        day.start_turn()
    assert day.over and day.closed and day.notice() == pack.notices.SPENT


def test_a_turn_refused_while_the_model_rests_does_not_count(wall: Wall) -> None:
    day = Day(20 * EURO, 2, wall)
    for _ in range(spend.FAILURES):
        day.answered(False)
    for _ in range(5):
        assert not day.closed
        day.start_turn()
        assert day.recognize(SECOND_OF_SPEECH) and day.refused() == pack.notices.DOWN
    assert (
        day.account.turns == 0 and day.account.spent == 5 * len(SECOND_OF_SPEECH) * spend.PER_BYTE
    )
    day.start_turn()
    wall.at += timedelta(days=1)
    assert day.refused() == pack.notices.DOWN and day.account.turns == 0, "it began yesterday"


def test_a_turn_refused_for_the_money_counts(wall: Wall) -> None:
    day = Day(EURO, 99, wall)
    while day.left >= spend.ANSWER:
        assert day.synthesize(100)
    day.start_turn()
    assert day.refused() == pack.notices.SPENT and day.account.turns == 1


def test_the_next_day_starts_at_midnight_in_budapest(wall: Wall) -> None:
    day = Day(EURO, 1, wall)
    day.start_turn()
    day.recognize(SECOND_OF_SPEECH)
    wall.at = datetime(2026, 1, 10, 22, 59, tzinfo=UTC)
    late = day.reserve_usage(WHO, ATTEMPT_UNITS)
    assert late is not None and day.over
    wall.at = datetime(2026, 1, 10, 23, 0, tzinfo=UTC)
    assert not day.over and day.account == spend.Account("2026-01-11")
    assert day.settle_usage(late, 0) and day.account.spent == 0, "yesterday's money came back"
    day.start_turn()
    for back in (10, 9):  # By one day and by two.
        wall.at = datetime(2026, 1, back, 12, tzinfo=UTC)
        assert day.over, "a clock that went back opened a new day"


def test_notes_leave_money_for_tales(wall: Wall) -> None:
    day = Day(20 * EURO, 9, wall)
    notes = Notes(day)
    for _ in range(DIGESTS):
        asked = notes.reserve_usage(WHO, ATTEMPT_UNITS)
        assert asked is not None and notes.settle_usage(asked, 100)
    assert notes.reserve_usage(WHO, ATTEMPT_UNITS) is None
    day = Day(EURO, 9, wall)
    while day.left >= price(ATTEMPT_UNITS, ATTEMPT_UNITS) + KEPT * TURN:
        assert day.synthesize(100)
    assert Notes(day).reserve_usage(WHO, ATTEMPT_UNITS) is None and not day.over


@pytest.mark.asyncio
async def test_a_restart_keeps_the_day(tmp_path: Path, wall: Wall) -> None:
    file = tmp_path / "spend.json"
    async with spend.opened_day(file, 1, 9, wall) as day:
        day.start_turn()
        day.synthesize(1_000)
    assert file.stat().st_mode & 0o777 == 0o600 and list(tmp_path.iterdir()) == [file]
    async with spend.opened_day(file, 1, 9, wall) as day:
        assert (day.account.turns, day.account.spent) == (1, 1_000 * spend.PER_CHAR)


@pytest.mark.asyncio
async def test_a_charge_is_written_while_the_server_runs(tmp_path: Path, wall: Wall) -> None:
    """So that a crash cannot forget it."""
    file = tmp_path / "spend.json"
    async with spend.opened_day(file, 1, 9, wall) as day:
        day.start_turn()
        async with asyncio.timeout(5):
            await until(lambda: json.loads(file.read_text())["turns"] == 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"day":"2026-01-10"}',
        '{"day":"tomorrow","spent":0,"turns":0,"notices":0,"digests":0,"open":false}',
        '{"day":"2026-01-10","spent":-1,"turns":0,"notices":0,"digests":0,"open":false}',
        '{"day":"2026-01-10","spent":0.5,"turns":0,"notices":0,"digests":0,"open":false}',
    ],
)
async def test_an_unreadable_file_is_a_day_without_money(
    text: str, tmp_path: Path, wall: Wall, said: list[dict[str, Any]]
) -> None:
    file = tmp_path / "spend.json"
    file.write_text(text)
    async with spend.opened_day(file, 1, 9, wall) as day:
        assert day.over and day.notice() == pack.notices.SPENT
        wall.at = datetime(2026, 1, 11, 12, tzinfo=UTC)
        assert not day.over
    assert said[0] == {"event": "spend_unreadable"}


@pytest.mark.asyncio
async def test_no_turn_starts_while_the_file_cannot_be_written(
    tmp_path: Path, wall: Wall, said: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    file, save = tmp_path / "spend.json", spend._save

    def full(*_: object) -> None:
        raise OSError

    monkeypatch.setattr(spend, "RETRY_S", 0.01)
    monkeypatch.setattr(spend, "PAUSE_S", 0.01)
    async with spend.opened_day(file, 1, 9, wall) as day, asyncio.timeout(5):
        monkeypatch.setattr(spend, "_save", full)
        day.start_turn()
        await until(lambda: day.broken)
        assert day.over and day.closed and day.notice() == pack.notices.BROKEN
        monkeypatch.setattr(spend, "_save", save)
        await until(lambda: not day.over)
    assert [line["event"] for line in said].count("spend_failed") == 1
    monkeypatch.setattr(spend, "_save", full)
    with pytest.raises(OSError):
        async with spend.opened_day(file, 1, 9, wall):
            raise AssertionError


@pytest.mark.asyncio
async def test_a_clock_that_was_far_ahead_locks_nobody_out(tmp_path: Path, wall: Wall) -> None:
    """The sums stay, but they belong to today and end with it."""
    file = tmp_path / "spend.json"
    wall.at = datetime(2027, 6, 1, 12, tzinfo=UTC)
    async with spend.opened_day(file, 1, 1, wall) as day:
        day.start_turn()
    wall.at = datetime(2026, 1, 10, 12, tzinfo=UTC)
    async with spend.opened_day(file, 1, 1, wall) as day:
        assert day.over and day.account.day == "2026-01-10"
        wall.at = datetime(2026, 1, 11, 12, tzinfo=UTC)
        assert not day.over


@pytest.mark.asyncio
async def test_a_crash_costs_one_turn(tmp_path: Path, wall: Wall) -> None:
    """What was charged since the last write is not known. A clean stop costs nothing."""
    file, crashed = tmp_path / "spend.json", tmp_path / "crashed.json"
    async with spend.opened_day(file, 1, 9, wall) as day:
        day.start_turn()
        await until(lambda: json.loads(file.read_text())["turns"] == 1)
        crashed.write_bytes(file.read_bytes())
    async with spend.opened_day(file, 1, 9, wall) as day:
        assert day.account.spent == 0
    async with spend.opened_day(crashed, 1, 9, wall) as day:
        assert day.account.spent == TURN and day.account.turns == 1
    for _ in range(9):  # A restart loop comes to an end too, and never beyond the limit.
        crashed.write_text(crashed.read_text().replace("false", "true"))
        async with spend.opened_day(crashed, 1, 9, wall) as day:
            assert day.account.spent <= day.limit - NOTICES * NOTICE
    assert day.over


def test_a_model_that_does_not_work_is_not_a_spent_day(
    wall: Wall, said: list[dict[str, Any]]
) -> None:
    now = [0.0]
    day = Day(EURO, 30, wall, lambda: now[0])
    for ok in (False, False, True, False, False):
        day.answered(ok)
        assert not day.over, "too early, or an answer did not count"
    day.answered(False)
    assert day.over and day.resting and day.notice() == pack.notices.DOWN
    assert not day.closed and not day.may_ask
    assert day.account.notices == 0, "it took the notice of the limit"
    assert day.synthesize(SENDS * len(pack.notices.DOWN))
    now[0] += spend.REST_S
    assert not day.over and not day.resting
    day.answered(False)
    assert day.over, "one question is enough to see that it still does not work"
    now[0] += spend.REST_S
    day.answered(True)
    day.answered(False)
    assert not day.over
    assert [line["event"] for line in said] == ["model_rests", "model_rests"]
    for _ in range(3):
        day.answered(False)
    while day.synthesize(100):
        pass
    assert day.notice() == pack.notices.SPENT, "no money is left even for that sentence"
