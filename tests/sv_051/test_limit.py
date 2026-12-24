"""What the child hears once the money of the day is gone. The whole server on virtual time."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from addon.speech.doubles import Step, offline
from addon.speech.trial import SENDS
from addon.supervisor import __main__ as entry
from addon.supervisor import spend
from addon.supervisor.spend import EURO, SPENT, Day, Notes
from addon.v1.house import DAY_MS, House
from addon.v1.providers import ANSWER, QUESTION, Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.credentials import Digest
from mikrobi.identity.directory import Clocks, Directory
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import Tls, lab
from tools.talk import live

NOON = 1_768_046_400_000


def providers(day: Day, prompts: list[Prompt]) -> Open:
    def heard() -> Script:
        return Script((Event(Kind.FINAL, QUESTION, 1),))

    def answer(prompt: Prompt) -> Iterable[Step]:
        prompts.append(prompt)
        return (ANSWER,)

    @asynccontextmanager
    async def opened(clock: Clock) -> AsyncIterator[Chosen]:
        yield Chosen(offline(clock, heard, answer), day)

    return opened


def captions(robot: Any) -> str:
    return " ".join(m["caption"] for m in robot.log if m["type"] == "cue")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "manual"])
async def test_the_robot_says_that_the_day_is_over(
    mode: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [NOON]
    day, prompts = Day(EURO, 1, lambda: now[0]), list[Prompt]()
    async with lab(loopback_tls, monkeypatch, providers=providers(day, prompts)) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, mode)
        await room.finish(robot)
        assert len(prompts) == 1 and captions(robot) == ANSWER
        recognized = day.account.spent
        robot.log.clear()
        await room.ask(robot, mode)
        await room.finish(robot)
        assert captions(robot) == SPENT and len(prompts) == 1
        end = robot.last("turn_end")
        assert (end["outcome"], end["next"]) == ("ok", "idle")
        assert "transcript" not in robot.flow
        # The blank between the two sentences is in neither.
        assert day.account.spent == recognized + SENDS * (len(SPENT) - 1) * spend.PER_CHAR
        robot.log.clear()
        robot.wake()
        await room.until(lambda: "turn_end" in robot.flow)
        assert captions(robot) == SPENT and robot.last("turn_end")["next"] == "idle"
        assert day.account.turns == 1 and day.account.notices == 2
        now[0] += 24 * 3_600_000
        robot.log.clear()
        await room.ask(robot, mode)
        await room.finish(robot)
        assert captions(robot) == ANSWER and len(prompts) == 2


@pytest.mark.asyncio
async def test_after_the_last_notice_a_turn_ends_in_silence(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spend, "NOTICES", 1)
    day = Day(EURO, 1, lambda: NOON)
    day.start_turn()
    async with lab(loopback_tls, monkeypatch, providers=providers(day, [])) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.wake()
        await room.until(lambda: "turn_end" in robot.flow)
        spent = day.account.spent
        robot.wake()
        await room.until(lambda: "cancel" in robot.flow)
        assert robot.last("cancel")["reason"] == "timeout" and day.account.spent == spent


@pytest.mark.asyncio
async def test_a_lost_connection_ends_a_notice(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = Day(EURO, 1, lambda: NOON)
    day.start_turn()
    async with lab(loopback_tls, monkeypatch, providers=providers(day, [])) as room:
        robot = room.robot()
        await room.connect(robot)
        robot.listen("auto")
        await room.say(robot)
        robot.cut()
        await room.until(lambda: not room.listener.connections)


@pytest.mark.asyncio
async def test_the_daily_set_pays_from_the_day(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[Any] = []
    made, digest = object(), object()

    @asynccontextmanager
    async def opened(*args: Any) -> AsyncIterator[tuple[Any, Any]]:
        given.extend(args)
        yield made, digest

    monkeypatch.setattr(live, "opened", opened)
    day, clock, settings = Day(EURO, 1, lambda: NOON), object(), object()
    async with entry.daily(settings, day)(clock) as chosen:  # type: ignore[arg-type]
        assert (chosen.providers, chosen.trial, chosen.digest) == (made, day, digest)
    assert given[:3] == [clock, settings, day] and given[4] == day.answered
    assert isinstance(given[3], Notes) and given[3]._day is day


@pytest.mark.parametrize("days,admitted", [(1, False), (entry.YEARS, True)])
def test_the_robot_is_still_admitted_after_a_month(days: int, admitted: bool) -> None:
    """The house of a test locks its robots out after a day."""
    now = [NOON]
    directory = Directory(Clocks(utc_ms=lambda: now[0], monotonic_ms=lambda: 0))
    house = House(1, 1, days=days)
    house.enroll(directory, now[0])
    now[0] += 30 * DAY_MS
    found = directory.authenticate(Digest.of(house.robots[0].secret))
    assert (found is not None) is admitted
