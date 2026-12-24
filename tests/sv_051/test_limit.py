"""What the child hears once the money of the day is gone. The whole server on virtual time."""

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from addon.speech.doubles import Step, offline
from addon.speech.trial import SENDS
from addon.supervisor import __main__ as entry
from addon.supervisor import spend
from addon.supervisor.spend import ANSWER as TALE
from addon.supervisor.spend import EURO, Day, Notes
from addon.v1.house import DAY_MS, House
from addon.v1.providers import ANSWER, QUESTION, Chosen, Open
from mikrobi.dialogue.prompt import Prompt
from mikrobi.identity.credentials import Digest
from mikrobi.identity.directory import Clocks, Directory
from mikrobi.language.hu.notices import DOWN, SPENT
from mikrobi.providers.asr.double import Script
from mikrobi.providers.asr.ports import Event, Kind
from mikrobi.sessions.core.ports import Clock
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import again, turn
from tests.sv_032.house import LAMP, configure, fake_home
from tests.sv_032.test_server import ON, propose
from tests.sv_071.test_play import HAT, PLAY
from tests.sv_072.test_server import calls, equipped
from tools.talk import live

NOON = 1_768_046_400_000


def providers(day: Day, prompts: list[Prompt], *turns: tuple[str, Iterable[Step]]) -> Open:
    """`turns` are what is heard and what the model says to it, then QUESTION and ANSWER."""
    said, answers = iter([heard for heard, _ in turns]), dict(turns)

    def heard() -> Script:
        return Script((Event(Kind.FINAL, next(said, QUESTION), 1),))

    def answer(prompt: Prompt) -> Iterable[Step]:
        prompts.append(prompt)
        return answers.get(prompt.text, (ANSWER,))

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


def rest(day: Day) -> None:
    for _ in range(spend.FAILURES):
        day.answered(False)


def nearly_spend(day: Day) -> None:
    """Too little for a tale, enough for a turn of our own."""
    while day.left >= TALE:
        assert day.synthesize(100)


@pytest.mark.asyncio
@pytest.mark.parametrize("end,notice", [(rest, DOWN), (nearly_spend, SPENT)])
async def test_only_what_needs_the_model_is_refused(
    end: Any, notice: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    day, prompts = Day(2 * EURO, 99, lambda: NOON), list[Prompt]()
    tell, on = "Mesélj egy mesét!", "Folytasd!"
    turns = [
        (tell, ("Volt egy róka.",)), ("Miért kék az ég?", ()), ("Halkabban!", ()),
        ("Mondd még egyszer!", ()), ("Lassabban, kérlek!", ()), ("Folytasd halkabban!", ()),
        ("Jegyezd meg, hogy szeretem az almát!", ()), ("Mennyi az akkud?", ()),
        ("Jó éjszakát!", ()), (on, ("Hazament.",)),
    ]  # fmt: skip
    said = providers(day, prompts, *turns)
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = await equipped(room, "status", "volume")
        robot.state |= {"battery": 80, "charging": False}

        async def next_is() -> tuple[str, str]:
            robot.log.clear()
            following = await turn(room, robot)
            return captions(robot), following

        assert await next_is() == ("Volt egy róka.", "idle")
        end(day)
        assert await next_is() == (notice, "idle") and "transcript" in robot.flow
        assert await next_is() == ("Rendben, húsz százalék.", "idle")
        assert await next_is() == ("Volt egy róka.", "idle"), "the notice took its place"
        # The tale would go on more slowly, so both are told.
        assert (await next_is())[0] == notice
        assert await next_is() == (f"Rendben, tíz százalék. {notice}", "idle")
        assert calls(robot)[-1] == ("volume", {"level": 10})
        assert (await next_is())[0].startswith("Megjegyeztem")
        assert (await next_is())[0] == "Az akkum nyolcvan százalékon áll."
        robot.log.clear()
        robot.wake()
        await room.until(lambda: "turn_end" in robot.flow)
        assert robot.last("turn_end")["next"] == "listen", "a wake word leads to an order"
        assert (await next_is())[1] == "sleep"
        assert len(prompts) == 1 and day.account.spent <= day.limit
        day.answered(True)
        day.account.spent = 0
        await next_is()
        assert prompts[1].tale and "«Volt egy róka.»" in prompts[1].note


@pytest.mark.asyncio
async def test_a_game_goes_on_after_the_model_has_rested(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    day, prompts = Day(2 * EURO, 99, lambda: NOON), list[Prompt]()
    turns = [
        (PLAY, (HAT,)), ("Sapka!", (ANSWER,)), ("Mesélj egy mesét!", ()), ("Sapka.", (HAT,)),
        ("Elég volt!", ()),
    ]  # fmt: skip
    async with lab(loopback_tls, monkeypatch, providers=providers(day, prompts, *turns)) as room:
        robot = room.robot()
        await room.connect(robot)
        await turn(room, robot)
        rest(day)
        for _ in range(2):
            robot.log.clear()
            await turn(room, robot)
            assert captions(robot) == DOWN
        assert day.account.turns == 1, "nobody could answer them"
        assert await again(room, robot) == "context"
        day.answered(True)
        await turn(room, robot)
        assert "«sapka»" in prompts[1].note and "félbeszakították" not in prompts[1].note
        rest(day)
        robot.log.clear()
        await turn(room, robot)
        assert "itt a játék vége" in captions(robot) and len(prompts) == 2


@pytest.mark.asyncio
async def test_a_yes_to_the_lamp_needs_no_model(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, real_io: None
) -> None:
    day, prompts = Day(2 * EURO, 99, lambda: NOON), list[Prompt]()
    twice = ("Kapcsold be a lámpát!", (propose("turn_on"),))
    said = providers(day, prompts, ON, twice, ("Igen.", ()), ("Kapcsold le a lámpát!", ()))
    async with fake_home() as fake:
        data = configure(tmp_path / "data", fake.url)
        async with lab(loopback_tls, monkeypatch, providers=said, data=data, home=data) as room:
            robot = room.robot()
            await room.connect(robot)
            await turn(room, robot)
            await turn(room, robot)
            rest(day)
            await turn(room, robot)
            assert fake.states[LAMP]["state"] == "off" and len(prompts) == 2
            robot.log.clear()
            await turn(room, robot)
            assert captions(robot) == DOWN and len(fake.calls) == 2


@pytest.mark.asyncio
async def test_after_the_last_notice_an_order_still_works(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spend, "NOTICES", 1)
    day = Day(EURO, 99, lambda: NOON)
    nearly_spend(day)
    said = providers(day, [], (QUESTION, ()), (QUESTION, ()), ("Hangosabban!", ()))
    async with lab(loopback_tls, monkeypatch, providers=said) as room:
        robot = await equipped(room, "status", "volume")
        await turn(room, robot)
        assert captions(robot) == SPENT
        await room.ask(robot, "manual")
        await room.until(lambda: robot.flow[-1] == "cancel")
        robot.log.clear()
        await turn(room, robot)
        assert captions(robot) == "Rendben, hatvan százalék."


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
