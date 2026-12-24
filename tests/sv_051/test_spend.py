"""The money of a day: never above the limit, and not forgotten by a restart."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from addon.speech.trial import SENDS
from addon.supervisor import spend
from addon.supervisor.spend import DIGESTS, EURO, KEPT, NOTICE, NOTICES, TURN, Day, Notes, price
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal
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
        assert day.notice() == spend.SPENT
        assert day.synthesize(SENDS * len(spend.SPENT))
    assert day.notice() is None and not day.synthesize(SENDS * len(spend.SPENT))
    assert day.account.spent <= day.limit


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
    assert day.over and day.notice() == spend.SPENT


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
    wall.at = datetime(2026, 1, 9, tzinfo=UTC)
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
        '{"day":"tomorrow","spent":0,"turns":0,"notices":0,"digests":0}',
        '{"day":"2026-01-10","spent":-1,"turns":0,"notices":0,"digests":0}',
        '{"day":"2026-01-10","spent":0.5,"turns":0,"notices":0,"digests":0}',
    ],
)
async def test_an_unreadable_file_is_a_day_without_money(
    text: str, tmp_path: Path, wall: Wall, said: list[dict[str, Any]]
) -> None:
    file = tmp_path / "spend.json"
    file.write_text(text)
    async with spend.opened_day(file, 1, 9, wall) as day:
        assert day.over and day.notice() == spend.SPENT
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
        assert day.over and day.notice() == spend.BROKEN
        monkeypatch.setattr(spend, "_save", save)
        await until(lambda: not day.over)
    assert [line["event"] for line in said].count("spend_failed") == 1
    monkeypatch.setattr(spend, "_save", full)
    with pytest.raises(OSError):
        async with spend.opened_day(file, 1, 9, wall):
            raise AssertionError
