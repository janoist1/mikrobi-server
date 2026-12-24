"""Orders and deletions beside tales and riddles, and no notes while a tale is told."""

from pathlib import Path

import pytest

from addon.v1 import families
from mikrobi.dialogue.game.tags import Kind
from mikrobi.dialogue.prompt import Prompt
from mikrobi.dialogue.story.tale import told
from mikrobi.memory.context.family import Forgotten
from tests.integration.v1.rig import SECOND, Tls, lab
from tests.integration.v1.test_talk import again, scripted, turn
from tests.sv_060.home import DAY, ONE, OTHER, Home
from tests.sv_060.test_server import DROP, KEEP, passes, writing, yesterday
from tests.sv_071.test_play import HAT, PLAY

pytestmark = pytest.mark.asyncio
TELL, GO_ON, BY_NAME = "Mesélj egy mesét!", "Folytasd!", "Folytasd a tegnapi mesét!"


@pytest.mark.parametrize("reconnects", [False, True])
async def test_a_riddle_stays_open_beside_the_orders(
    reconnects: bool, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, PLAY, KEEP, DROP, "Sapka!", reply=(HAT,))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        for _ in range(3):
            await turn(room, robot)
            if reconnects:
                assert await again(room, robot) == "context"
        (modes,) = room.listener.shared.modes.values()
        assert modes.game.running and len(prompts) == 1
        await turn(room, robot)
        assert "«sapka»" in prompts[1].note and "félbeszakították" not in prompts[1].note
        assert "Eddig 0 kérdés" in prompts[1].note, "an order is no wrong answer"


@pytest.mark.parametrize("order", [KEEP, DROP])
async def test_a_tale_goes_on_after_an_order(
    order: str, loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []
    said = scripted(prompts, KEEP, TELL, order, GO_ON, reply=("Volt egy róka.",))
    async with lab(loopback_tls, monkeypatch, providers=said, data=tmp_path / "data") as room:
        robot = room.robot()
        await room.connect(robot)
        for _ in range(4):
            await turn(room, robot)
        assert len(prompts) == 2 and prompts[1].tale
        assert "«Volt egy róka.»" in prompts[1].note


@pytest.mark.parametrize("what", ["fact", "day", "everything"])
async def test_a_deletion_reaches_the_last_tale(tmp_path: Path, what: str) -> None:
    home = Home(tmp_path / "data")
    async with home.start() as run:
        for place in (ONE, OTHER):
            run.say("tale", TELL, "Zoé szereti a dínókat. Elindult.", place)
            for number in range(20):
                run.say(str(number), "Mi újság?", place=place)
        home.later(1)
        for home_ in run.asked.values():
            home_.add(Kind.RIDDLE, "sapka")
        ours, others = run.memories[ONE], run.memories[OTHER]
        assert "dínó" in told(BY_NAME, ours.recent())
        if what == "fact":
            assert await run.ours.forget("Zoé szereti a dínókat") is Forgotten.DONE
            assert len(await run.turns()) == 20
        elif what == "day":
            await run.ours.delete_day(ONE, DAY)
        else:
            await run.ours.delete_everything()
        assert told(BY_NAME, ours.recent()) == ""
        assert "dínó" in told(BY_NAME, others.recent())
    async with home.start() as run:
        assert told(BY_NAME, run.memories[ONE].recent()) == ""
        assert "dínó" in told(BY_NAME, run.memories[OTHER].recent())
        riddles = () if what == "everything" else ("sapka",)
        assert run.asked["h1"].latest(Kind.RIDDLE) == riddles
        assert run.asked["h2"].latest(Kind.RIDDLE) == ("sapka",)


async def test_no_notes_while_a_tale_is_told(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    monkeypatch.setattr(families, "report", lambda event, **_: events.append(event))
    asked: list[Prompt] = []
    data = tmp_path / "data"
    await yesterday(data)
    tale = " ".join(["Volt egyszer egy nagyon messzi erdőben egy kíváncsi kis róka."] * 16)
    providers = writing(asked, [], ["- Mese."], (TELL,), (tale,))
    async with lab(loopback_tls, monkeypatch, providers=providers, data=data) as room:
        robot = room.robot()
        await room.connect(robot)
        await room.ask(robot, "manual")
        await passes(room, 65)  # The first look for a silent minute falls into the tale.
        assert robot.flow[-1] != "turn_end", "still telling"
        assert asked == []
        assert await passes(room, 60, lambda: robot.flow[-1] == "turn_end")
        ended = room.clock.now
        assert asked == []
        with room.silence():
            assert await passes(room, 200, lambda: len(events) == 2)
        assert room.clock.now - ended >= 55 * SECOND
