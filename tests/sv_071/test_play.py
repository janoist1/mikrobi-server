"""Games in conversations on virtual time, and in the whole server."""

from pathlib import Path

import pytest

from mikrobi.dialogue.game.tags import Kind
from mikrobi.dialogue.prompt import PERSONA_BYTES, Prompt, json_bytes
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.dialogue.turn.ports import GoOn
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.language.hu.replies import FAREWELLS
from mikrobi.memory.asked.asked import KEEP, Asked, recorded
from mikrobi.providers.gateway import client
from mikrobi.storage.store import Place, opened
from tests.integration.v1.rig import Tls, lab
from tests.integration.v1.test_talk import again, scripted, turn
from tests.sv_017.rig import MS, SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
PLAY = "Kérdezz egy találós kérdést!"
HAT = "Fejen ül, de nem madár. Mi az? [[találós|Fejen ül, mi az?|sapka|nyitott]]"
BED = "Ügyes! Négy lába van, mégsem jár. Mi az? [[találós|Négy lába van, mi az?|ágy|jó]]"


async def say(rig: Rig, text: str, reply: str = "Jó.") -> None:
    rig.brain.steps = (reply,)
    await rig.ask(text)
    await rig.run()


async def test_a_game_from_the_first_riddle_to_enough() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        assert rig.mouth.said == ["Fejen ül, de nem madár.", "Mi az?"], "nobody hears the report"
        assert not any("[" in step for step in rig.robot.flow)
        await say(rig, "Sapka!", BED)
        note = rig.brain.prompts[1].note
        assert "«sapka»" in note and "Eddig 0 kérdés" in note
        assert "[[" not in rig.brain.prompts[1].context
        await say(rig, "Szék!", "Majdnem! [[találós|Négy lába van, mi az?|ágy|nyitott]]")
        assert "Eddig 1 kérdés zárult le, ebből 1 jó" in rig.brain.prompts[2].note
        await say(rig, "Elég!")
        assert len(rig.brain.prompts) == 3 and "eltaláltad" in rig.mouth.said[-1]
        assert rig.robot.flow[-1] == "turn_end:ok:listen", "the conversation goes on"
        await say(rig, "Hány óra van?")
        assert rig.brain.prompts[3].note == ""
        await say(rig, "Elég!")
        assert rig.mouth.said[-1] in FAREWELLS


QUIET = "Ha kimondod, eltörik. Mi az? [[találós|Ha kimondod, eltörik, mi az?|csend|nyitott]]"


@pytest.mark.parametrize("stop", ["Stop!", "Állj!", "Hagyd abba!", "Elég volt!"])
async def test_a_stop_ends_the_game_first_and_then_the_listening(stop: str) -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        await say(rig, stop)
        assert "a játék vége" in "".join(rig.mouth.said) and not rig.talk.modes.game.running
        assert rig.robot.flow[-1] == "turn_end:ok:listen"
        await say(rig, stop)
        assert rig.mouth.said[-1] == "Rendben." and rig.robot.flow[-1] == "turn_end:ok:idle"
        assert len(rig.brain.prompts) == 1


@pytest.mark.parametrize("word", ["Stop!", "Állj!", "Robi, állj!"])
@pytest.mark.parametrize("solution", ["stop", "Állj!", "stoptábla", "állj tábla"])
async def test_a_stop_can_be_the_answer_to_a_riddle(word: str, solution: str) -> None:
    async with conversation() as rig:
        await say(rig, PLAY, f"Piros, mit üzen? [[találós|Piros, mit üzen?|{solution}|nyitott]]")
        solves = ("top" in word) == ("top" in solution)
        await say(rig, word, BED)
        assert rig.talk.modes.game.running is solves
        assert len(rig.brain.prompts) == 1 + solves
        if solves:
            await say(rig, word)
            assert not rig.talk.modes.game.running, "it solves only the riddle before"


async def test_silence_can_be_the_answer_to_a_riddle() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, QUIET)
        await say(rig, "Csend!", BED)
        assert len(rig.brain.prompts) == 2 and "«csend»" in rig.brain.prompts[1].note
        assert rig.talk.modes.game.running and rig.robot.flow[-1] == "turn_end:ok:listen"


async def test_the_last_sentence_does_not_wait_for_the_report() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Mi az, ami repül [[", 2 * SECOND, "találós|a|b|nyitott]]")
        await rig.ask(PLAY)
        await rig.run(100 * MS)
        assert rig.mouth.said == ["Mi az, ami repül"]
        await rig.run()


async def test_a_reply_that_is_only_a_report_is_no_failure() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, "[[találós|Fejen ül, mi az?|sapka|nyitott]]")
        assert rig.mouth.said == ["Fejen ül, mi az?"]
        assert rig.robot.flow[-1] == "turn_end:ok:listen" and rig.talk.modes.game.running
        await say(rig, "Sapka!", "[[vége|||jó]]")
        assert "eltaláltad" in "".join(rig.mouth.said) and not rig.talk.modes.game.running
        assert rig.robot.flow[-1] == "turn_end:ok:listen"
        await say(rig, "Hány óra van?", "[[vége|||jó]]")
        assert rig.robot.flow[-1] == "turn_end:failed:idle", "nobody asked for a report"


async def test_a_louder_voice_leaves_the_riddle_open() -> None:
    """ "Folytasd hangosabban" goes on with a tale only."""

    async def louder() -> GoOn:
        return GoOn("Folytasd!", "Rendben, hetven százalék.")

    async with conversation() as rig:
        rig.talk.command = lambda text: louder() if "hangosabban" in text else None
        await say(rig, PLAY, HAT)
        await say(rig, "Folytasd hangosabban!")
        assert len(rig.brain.prompts) == 1 and rig.talk.modes.game.running
        assert "".join(rig.mouth.said[-2:]).endswith("hetven százalék.")
        await say(rig, "Sapka!", BED)
        assert "«sapka»" in rig.brain.prompts[1].note


async def test_a_riddle_that_was_cut_off_is_not_the_open_one() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        rig.brain.steps = (BED,)
        await rig.ask("Sapka!")
        await rig.run(300 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        await say(rig, "Mi volt?", BED)
        note = rig.brain.prompts[2].note
        assert "«sapka»" in note and "félbeszakították" in note


async def test_a_tale_a_goodbye_and_silence_end_the_game() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        await say(rig, "Mesélj egy mesét!", "Volt egy róka.")
        assert not rig.talk.modes.game.running
        await say(rig, PLAY, HAT)
        await say(rig, "Szia, jó éjt!")
        assert rig.robot.flow[-1] == "turn_end:ok:sleep" and not rig.talk.modes.game.running
        await say(rig, PLAY, HAT)
        await rig.run(121 * SECOND)
        await say(rig, "Sapka!")
        assert "sapka" not in rig.brain.prompts[-1].note


async def test_an_answer_about_speed_is_no_request() -> None:
    async with conversation() as rig:
        await say(rig, PLAY, HAT)
        await say(rig, "Gyorsabban!", HAT)
        assert len(rig.brain.prompts) == 2 and rig.mouth.styles[-1].rate == 0


async def test_a_house_without_a_store_forgets_its_solutions_too() -> None:
    asked = Asked()
    asked.add(Kind.RIDDLE, "sapka")
    await asked.delete_all()
    assert asked.latest(Kind.RIDDLE) == ()


async def test_the_largest_note_fits_with_the_longest_persona() -> None:
    asked = Asked()
    for index in range(KEEP):
        asked.add(Kind.RIDDLE, f"tárgy{index}")
    async with conversation() as rig:
        rig.talk.modes = Modes(asked)
        rig.talk.persona = "a" * (PERSONA_BYTES - 2)
        await say(rig, PLAY, HAT)
        game = rig.talk.modes.game
        await say(rig, "ő" * 1_000, HAT)
        prompt = rig.brain.prompts[-1]
        assert game.running and prompt.note
        size = sum(map(json_bytes, (prompt.note, prompt.context, prompt.text)))
        assert size <= TEXT_BYTES + 2
        client._request("m" * 100, prompt, ())  # Raises when it is too long.


# The whole server


async def test_a_household_shares_what_it_was_asked_also_after_a_restart(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prompts: list[Prompt] = []

    async def play(index: int) -> str:
        providers = scripted(prompts, PLAY, reply=(HAT,))
        async with lab(
            loopback_tls, monkeypatch, devices=2, providers=providers, data=data
        ) as room:
            robot = room.robot(index)
            await room.connect(robot)
            await turn(room, robot)
            homes.append(room.house.robots[index].household)
        return prompts[-1].note

    data = tmp_path / "data"
    homes: list[str] = []
    assert "sapka" not in await play(0)
    assert "sapka" in await play(1)
    assert "sapka" not in await play(2)
    assert homes[0] == homes[1] != homes[2]


async def test_a_game_survives_a_reconnect(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[Prompt] = []
    providers = scripted(prompts, PLAY, "Sapka!", "Sapka!", reply=(HAT,))
    async with lab(loopback_tls, monkeypatch, providers=providers) as room:
        robot, other = room.robot(0), room.robot(1)
        await room.connect(robot)
        await room.connect(other)
        await turn(room, robot)
        assert await again(room, robot) == "context"
        await turn(room, robot)
        assert "«sapka»" in prompts[1].note
        await turn(room, other)
        assert prompts[2].note == "", "the other household"


async def test_the_file_keeps_the_newest_of_each_kind(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    lost: list[str] = []
    async with opened(str(tmp_path), lost.append) as store:
        asked = await recorded(store, "h1")
        for batch in range(0, KEEP + 3, 100):
            for index in range(batch, min(batch + 100, KEEP + 3)):
                asked.add(Kind.RIDDLE, f"Tárgy{index}")
            await store.run(Place("h", "d"), lambda rows: None)
        asked.add(Kind.RIDDLE, "tárgy5")
        asked.add(Kind.QUIZ, "Párizs")
        again_ = await recorded(store, "h1")
        assert again_.latest(Kind.RIDDLE) == tuple(s.lower() for s in asked.latest(Kind.RIDDLE))
        assert again_.latest(Kind.RIDDLE)[:2] == ("tárgy5", f"tárgy{KEEP + 2}")
        assert len(again_.latest(Kind.RIDDLE)) == KEEP and again_.latest(Kind.QUIZ) == ("párizs",)
        assert (await recorded(store, "h2")).latest(Kind.RIDDLE) == ()
    assert lost == []
