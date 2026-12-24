"""Evenings on which the network and the button come at the worst moments, and two families at once."""

from pathlib import Path

import pytest

from mikrobi.providers.tts import tone
from tests.integration.v1.rig import SECOND, Tls
from tests.sv_034.evening import QUESTION, Line, evening, home
from tests.sv_034.test_evenings import BED, CLOCK, FOX, HAT, IS_ON, NEXT_DOOR, OFF, ON, ONE, SO_FAR

pytestmark = pytest.mark.asyncio
LATE = 4 * SECOND
"""The model needs this long, so a filler is said first."""


async def test_a_reconnect_at_every_kind_of_turn(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        ours = family.homes["h1"]
        ours.lamp = "on"
        async with family.server(ONE):
            robot = family.robots[ONE]
            await family.say(ONE, "szia mikrobi", "Szia!")
            # While somebody speaks. Nothing was understood yet.
            robot.listen("auto")
            await family.room.say(robot, 300)
            assert await family.reconnect(ONE) == "context"
            # In a tale.
            await family.begin(ONE, "mesélj egy mesét a kis rókáról", *FOX)
            await family.heard_until(ONE, "Az erdő szélén lakott.")
            assert await family.reconnect(ONE) == "context"
            # While the model thinks and a filler is said.
            await family.begin(ONE, "folytasd", LATE, "Egy este elindult.")
            await family.wait(3)
            assert await family.reconnect(ONE) == "context"
            said = await family.say(ONE, "folytasd", "Egy este elindult.")
            assert said.asked and said.asked.tale and SO_FAR in said.asked.note
            # While the home works. It may have happened, so the state decides.
            ours.hangs = "services"
            await family.begin(ONE, "kapcsold le a lámpát", home("turn_off"))
            await family.wait(1)
            assert await family.reconnect(ONE) == "context"
            ours.hangs = ""
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert said.text == OFF and ours.lamp == "off"
            # After a question about the lamp.
            await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            said = await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == IS_ON
            assert await family.reconnect(ONE) == "context"
            said = await family.say(ONE, "igen", "Miben segíthetek?")
            assert said.asked and ours.lamp == "on"
            # In an order to the memory.
            await family.begin(ONE, "jegyezd meg hogy zoé szereti a sajtot")
            assert await family.reconnect(ONE) == "context"
            said = await family.say(ONE, "jegyezd meg hogy zoé szereti a sajtot")
            assert said.text == "Ezt már tudom."
            # In a riddle, before and after its question was heard.
            await family.say(ONE, "kérdezz egy találós kérdést", HAT)
            await family.begin(ONE, "sapka", BED)
            await family.heard_until(ONE, "Ügyes!")
            assert await family.reconnect(ONE) == "context"
            said = await family.say(ONE, "sapka", BED)
            assert said.asked and "«sapka»" in said.asked.note
            assert "félbeszakították" in said.asked.note
            assert await family.reconnect(ONE) == "context"
            said = await family.say(ONE, "ágy", CLOCK)
            assert said.asked and "«ágy»" in said.asked.note
            assert "félbeszakították" not in said.asked.note
            assert "zoé szereti a sajtot" in said.asked.context
            # In a farewell, and after it.
            await family.begin(ONE, "jó éjszakát")
            await family.room.until(lambda: "cue" in robot.flow[-2:])
            await family.reconnect(ONE)
            said = await family.say(ONE, "jó éjszakát")
            assert said.next == "sleep"
        assert ours.services == ["lost", "light.turn_off", "light.turn_on"]
        assert family.rows("SELECT outcome FROM operations ORDER BY rowid") == [
            ("uncertain",),
            ("done",),
            ("done",),
        ]
        assert family.rows("SELECT text FROM facts") == [("zoé szereti a sajtot",)]


async def test_the_button_at_bad_moments(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        ours = family.homes["h1"]
        async with family.server(ONE):
            robot = family.robots[ONE]
            # Before the first word of the model.
            await family.begin(ONE, "mesélj egy mesét", SECOND, *FOX)
            await family.press(ONE)
            said = await family.say(ONE, "folytasd", "Mit folytassak?")
            assert said.asked and not said.asked.tale, "nothing of a tale was heard"
            await family.interrupted(
                ONE, "mesélj egy mesét a kis rókáról", *FOX, after="Az erdő szélén lakott."
            )
            # In the confirmation of a change that was made.
            await family.begin(ONE, "kapcsold fel a lámpát", home("turn_on"))
            await family.room.until(lambda: "cue" in robot.flow[-2:])
            await family.press(ONE)
            assert ours.lamp == "on"
            # In our question. Nobody has heard it to its end.
            await family.begin(ONE, "kapcsold fel a lámpát", home("turn_on"))
            await family.room.until(lambda: "cue" in robot.flow[-2:])
            await family.press(ONE)
            said = await family.say(ONE, "igen", "Miben segíthetek?")
            assert said.asked and ours.lamp == "on"
            said = await family.say(ONE, "folytasd a mesét", "Egy este elindult.")
            assert said.asked and said.asked.tale and SO_FAR in said.asked.note
            # In orders to the memory. What was begun is done.
            await family.begin(ONE, "jegyezd meg hogy zoé szereti a sajtot")
            await family.press(ONE)
            await family.begin(ONE, "felejtsd el hogy zoé szereti a sajtot")
            await family.press(ONE)
            said = await family.say(ONE, "mit szeret zoé", "Nem tudom.")
            assert said.asked and "sajtot" not in said.asked.context
            # In a riddle and right after its question.
            await family.say(ONE, "kérdezz egy találós kérdést", HAT)
            await family.begin(ONE, "sapka", BED)
            await family.heard_until(ONE, "Ügyes!")
            await family.press(ONE)
            said = await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == IS_ON
            said = await family.say(ONE, "nem")
            assert said.asked is None and ours.lamp == "on"
            said = await family.say(ONE, "sapka", BED)
            assert said.asked and "«sapka»" in said.asked.note and "Eddig 0" in said.asked.note
            assert "félbeszakították" in said.asked.note
            await family.begin(ONE, "elég")
            await family.press(ONE)
            said = await family.say(ONE, "mennyi kettő meg kettő", "Négy.")
            assert said.asked and said.asked.note == "", "the game was over all the same"
            # In a farewell.
            await family.begin(ONE, "jó éjszakát")
            await family.room.until(lambda: "cue" in robot.flow[-2:])
            await family.press(ONE)
            said = await family.say(ONE, "hány óra van", "Nyolc óra.")
            assert said.asked and "Négy." in said.asked.context
        assert ours.services == ["light.turn_on"]
        assert family.rows("SELECT text FROM facts") == []


def _part(child: str, thing: str, hero: str) -> list[Line]:
    """13 turns of one robot. The three words belong to its own family only."""
    riddle = f"Mi az? [[találós|Kié a {hero}, mi az?|{thing}|nyitott]]"
    return [
        Line(f"szia mikrobi {child} vagyok", (f"Szia, {child}!",)),
        Line(f"jegyezd meg hogy {child} kedvence a {thing}"),
        Line(f"mesélj egy mesét a {hero}ről", (f"Volt egy {hero}. ", "Aludt.")),
        Line("kapcsold fel a lámpát", (home("turn_on"),)),
        Line("folytasd", (f"A {hero} felébredt.",)),
        Line("kérdezz egy találós kérdést", (riddle,)),
        Line(f"a {thing}", (f"Ügyes vagy, {child}! [[vége|||jó]]",)),
        Line("hány fok van a nappaliban", (home("status", "nappali hőmérséklet"),)),
        Line(f"mit szeret {child}", (f"A {thing} a kedvence.",)),
        Line("kapcsold le a lámpát", (home("turn_off"),)),
        Line(f"felejtsd el hogy {child} kedvence a {thing}"),
        Line(f"mi volt a {hero} neve", (f"A {hero} neve titok.",)),
        Line("elég"),
    ]


@pytest.mark.parametrize("gaps", [(7, 23, 41), (31, 5, 17)])
async def test_two_families_talk_at_once_and_hear_nothing_of_each_other(
    gaps: tuple[int, int, int], loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    words = {
        "h1d1": ("zoé", "triceratopsz", "süni"),
        "h1d2": ("bence", "kisvonat", "nyuszi"),
        "h2d1": ("marci", "tűzoltóautó", "törpe"),
    }

    def foreign(name: str, text: str, *, mates: bool = True) -> list[str]:
        """Words in it that belong to the other family, and to the robot's own mate as well."""
        others = [n for n in words if n != name and (mates or n[:2] != name[:2])]
        return [word for other in others for word in words[other] if word in text.lower()]

    monkeypatch.setattr(tone, "CHAR_SAMPLES", 480)  # They speak fast, or this takes too long.
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        async with family.server(*words):
            parts = {name: _part(*words[name]) for name in words}
            await family.chorus(parts, gap=dict(zip(words, gaps, strict=True)))
            assert parts["h2d1"][3].said == ON and parts["h2d1"][9].said == OFF
            assert all(part[4].said.endswith("felébredt.") for part in parts.values())
        assert len(family.captions) == 39
        assert [text for name, text in family.captions if foreign(name, text)] == []
        assert len(family.asked) == 3 * 10
        for asked in family.asked:
            assert (
                foreign(asked.robot, f"{asked.text} {asked.context} {asked.note}", mates=False)
                == []
            )
            # The family shares its facts and the solutions it has had, but no conversation.
            said = asked.context.partition(QUESTION)[2]
            assert foreign(asked.robot, said) == []
            assert asked.tale is (asked.text == "folytasd" or "mesét" in asked.text)
        for name, text in family.rows("SELECT device, question || answer FROM turns"):
            assert foreign(name, text) == []
        for house, solution in family.rows("SELECT household, solution FROM asked"):
            assert foreign(f"{house}d1", solution, mates=False) == []
        assert family.rows("SELECT * FROM facts") == []
        assert family.homes["h2"].services == ["light.turn_on", "light.turn_off"]
        done = family.rows("SELECT household, count(*) FROM operations GROUP BY household")
        assert dict(done) == {name: len(house.calls) for name, house in family.homes.items()}


async def test_a_robot_that_is_sent_away_in_a_tale(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        async with family.server(ONE, NEXT_DOOR):
            room, away = family.room, family.robots[NEXT_DOOR]
            tale = await family.begin(ONE, "mesélj egy mesét", *FOX)
            await family.begin(NEXT_DOOR, "mesélj egy mesét", "Volt egy törpe. ", *FOX)
            await family.heard_until(NEXT_DOOR, "Volt egy törpe.")
            room.listener.directory.revoke(room.house.robots[2].principal)
            room.listener.changed()
            await room.rest()
            assert away.closed == 1008
            stranger = room.robot(3)
            stranger.secret = "invented-secret-of-nobody"
            for refused in (away, stranger):
                assert await refused.dial() == 401
            slots = room.listener.shared.access.inspect_usage().device_slots
            assert slots.used + slots.reserved == 1
            assert (await family.finish(ONE, tale)).text.endswith("Egy este elindult.")
            said = await family.say(ONE, "folytasd", "Vége.")
            assert said.asked and "törpe" not in said.asked.note + said.asked.context
            assert len(family.asked) == 3
        assert family.rows(
            "SELECT device, count(*) FROM turns GROUP BY device ORDER BY device"
        ) == [
            (ONE, 2),
            (NEXT_DOOR, 1),
        ]
