"""Whole evenings: tales, games, memory and home beside each other, as a family uses them."""

from pathlib import Path

import pytest

from mikrobi.memory.context.family import FACTS, NOTES
from tests.integration.v1.rig import SECOND, Tls
from tests.sv_032.house import HEATING
from tests.sv_034.evening import Evening, evening, home

pytestmark = pytest.mark.asyncio
ONE, TWO, NEXT_DOOR = "h1d1", "h1d2", "h2d1"
FOX = ("Volt egyszer egy róka. ", "Az erdő szélén lakott. ", "Egy este elindult. ")
SO_FAR = "«Volt egyszer egy róka. Az erdő szélén lakott.»"
HAT = "Fejen ül, de nem madár. Mi az? [[találós|Fejen ül, mi az?|sapka|nyitott]]"
BED = "Ügyes! Négy lába van, mégsem jár. Mi az? [[találós|Négy lába van, mi az?|ágy|jó]]"
STILL_BED = "Majdnem! Mi az? [[találós|Négy lába van, mi az?|ágy|nyitott]]"
CLOCK = "Így van! Jár, de nincs lába. Mi az? [[találós|Jár, de nincs lába, mi az?|óra|jó]]"
IS_ON = "A lámpa már ég. Lekapcsoljam?"
OFF, ON = "A lámpa lekapcsolva.", "A lámpa felkapcsolva."
UNSURE = "Nem vagyok benne biztos, hogy jól értettem."
UNREACHABLE = "Az okosotthon most nem érhető el, próbáld újra kicsit később."


async def begin_the_fox(family: Evening, name: str = ONE) -> None:
    await family.interrupted(
        name, "mesélj egy mesét a kis rókáról", *FOX, after="Az erdő szélén lakott."
    )


async def test_a_tale_between_the_lamp_and_the_memory(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        ours = family.homes["h1"]
        ours.lamp = "on"
        async with family.server(ONE):
            said = await family.say(ONE, "szia mikrobi", "Szia! Örülök neked.")
            assert said.asked and said.asked.tools and said.next == "listen", "no farewell"
            said = await family.say(ONE, "jegyezd meg hogy zoé kedvence a triceratopsz")
            assert said.asked is None and "Megjegyeztem" in said.text
            await begin_the_fox(family)
            assert family.asked[-1].tale and "triceratopsz" in family.asked[-1].context
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert said.text == OFF and ours.lamp == "off"
            assert said.asked and not said.asked.tale
            await family.interrupted(
                ONE, "folytasd", "Találkozott egy sünnel. ", "A sün félt. ", after="egy sünnel."
            )
            assert family.asked[-1].tale and SO_FAR in family.asked[-1].note, "and no lamp in it"
            said = await family.say(
                ONE, "hány fok van a nappaliban", home("status", "nappali hőmérséklet")
            )
            assert said.text == "A nappali hőmérséklet húsz és fél fok."
            said = await family.say(
                ONE, "vedd lejjebb a fűtést egy fokkal", home("lower", "fűtés", 1)
            )
            assert said.text == "A fűtés húsz fokra állítva."
            said = await family.say(ONE, "jegyezd meg hogy holnap úszás lesz")
            assert said.asked is None
            said = await family.say(ONE, "folytasd lassabban", "Végül barátok lettek.")
            assert said.asked and said.asked.tale
            assert "Találkozott egy sünnel.»" in said.asked.note
            said = await family.say(ONE, "hogy hívták a rókát", "Vukinak hívták.")
            assert said.asked and not said.asked.tale and said.asked.note == ""
            assert "Végül barátok lettek." in said.asked.context
            said = await family.say(
                ONE,
                "kapcsold fel a lámpát és folytasd a mesét",
                "Másnap esett. ",
                home("turn_on"),
            )
            assert said.asked and said.asked.tale and "Vuki" not in said.asked.note
            assert said.text == f"Másnap esett. {ON}" and ours.lamp == "on"
            said = await family.say(ONE, "jó éjszakát mikrobi")
            assert said.asked is None and said.next == "sleep"
            said = await family.say(ONE, "szia", "Szia!")
            assert said.asked and said.next == "listen", "a new conversation"
        assert ours.services == ["light.turn_off", "climate.set_temperature", "light.turn_on"]
        assert ours.states[HEATING]["attributes"]["temperature"] == 20
        assert family.homes["h2"].calls == [] and family.homes["h2"].reads == 0
        assert family.rows("SELECT household, text FROM facts ORDER BY n") == [
            ("h1", "zoé kedvence a triceratopsz"),
            ("h1", "holnap úszás lesz"),
        ]
        assert family.rows("SELECT outcome FROM operations") == [("done",)] * 3
        kept = [question for (question,) in family.rows("SELECT question FROM turns ORDER BY n")]
        assert len(kept) == 11 and not any("jegyezd" in question for question in kept)


async def test_a_riddle_with_the_memory_and_the_lamp_in_between(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        ours = family.homes["h1"]
        ours.lamp = "on"
        async with family.server(ONE):
            said = await family.say(ONE, "kérdezz egy találós kérdést", HAT)
            assert said.text == "Fejen ül, de nem madár. Mi az?"
            said = await family.say(ONE, "jegyezd meg hogy zoé nagyon szereti a rejtvényeket")
            assert said.asked is None
            said = await family.say(ONE, "a sapka", BED)
            assert said.asked and "«sapka»" in said.asked.note
            assert "félbeszakították" not in said.asked.note
            said = await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == IS_ON
            said = await family.say(ONE, "igen")
            assert said.asked is None and said.text == OFF, "the yes is for the lamp"
            said = await family.say(ONE, "szék", STILL_BED)
            assert said.asked and "«ágy»" in said.asked.note and "Eddig 1" in said.asked.note
            said = await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == ON
            said = await family.say(ONE, "igen", STILL_BED)
            assert said.asked and "«ágy»" in said.asked.note, "nothing of the lamp was open"
            said = await family.say(ONE, "kapcsold fel a villanyt", home("turn_on"))
            assert said.text == IS_ON
            said = await family.say(ONE, "ágy", CLOCK)
            assert said.asked and "«ágy»" in said.asked.note
            said = await family.say(ONE, "igen", "Micsoda? [[találós|Jár, mi az?|óra|nyitott]]")
            assert said.asked and ours.lamp == "on", "the question about the lamp is long gone"
            said = await family.say(ONE, "beszélj lassabban")
            assert said.asked is None
            said = await family.say(ONE, "elég")
            assert said.asked is None and said.next == "listen"
            assert "Mind a 2 válaszod jó volt!" in said.text
            said = await family.say(ONE, "elég")
            assert said.next == "sleep", "without a game it is a farewell"
        assert ours.services == ["light.turn_off", "light.turn_on"]
        assert family.rows("SELECT household, solution FROM asked ORDER BY n") == [
            ("h1", "sapka"),
            ("h1", "ágy"),
            ("h1", "óra"),
        ]


async def test_a_restart_in_a_tale_a_quiz_and_an_open_question(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        family.homes["h1"].lamp = family.homes["h2"].lamp = "on"
        async with family.server(ONE, TWO, NEXT_DOOR):
            await family.say(ONE, "jegyezd meg hogy zoé kedvence a triceratopsz")
            await family.say(TWO, "kérdezz egy találós kérdést", HAT)
            await family.say(TWO, "sapka", BED)
            said = await family.say(NEXT_DOOR, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == IS_ON
            await family.begin(ONE, "mesélj egy mesét a kis rókáról", *FOX)
            await family.heard_until(ONE, "Az erdő szélén lakott.")
        async with family.server(ONE, TWO, NEXT_DOOR):
            said = await family.say(ONE, "folytasd", "Egy este elindult.")
            assert said.asked and said.asked.tale and SO_FAR in said.asked.note
            assert "triceratopsz" in said.asked.context
            said = await family.say(NEXT_DOOR, "igen", home("turn_off"))
            assert said.asked and said.text == f"{UNSURE} Lekapcsoljam a lámpát?"
            assert family.homes["h2"].lamp == "on", "a yes to a question that nobody remembers"
            said = await family.say(NEXT_DOOR, "igen")
            assert said.asked is None and said.text == OFF
            said = await family.say(TWO, "ágy", "Úgy van, az ágy!")
            assert said.asked and "Négy lába van, mégsem jár." in said.asked.context
            said = await family.say(TWO, "kérdezz még egy találós kérdést", CLOCK)
            assert said.asked and "találós: ágy, sapka." in said.asked.note
            said = await family.say(NEXT_DOOR, "kérdezz egy találós kérdést", HAT)
            assert said.asked and "sapka" not in said.asked.note
        async with family.server(ONE, later_s=3_600):
            said = await family.say(ONE, "folytasd", "És hazament.")
            assert said.asked and said.asked.tale and "Egy este elindult.»" in said.asked.note
        assert family.homes["h1"].calls == []
        assert family.homes["h2"].services == ["light.turn_off"]
        ids = family.rows("SELECT id FROM turns")
        assert len(ids) == len(set(ids)) == 11


async def test_midnight_passes_in_a_tale_with_a_day_to_note(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path, "2030-03-01 22:49:20") as family:
        family.notes = "- Zoé a rókás mesét szereti."
        family.homes["h1"].lamp = "on"
        async with family.server(ONE, NEXT_DOOR):
            await family.say(ONE, "jegyezd meg hogy zoé nem tud aludni")
            said = await family.say(ONE, "mit tudsz zoéról", "Nem tud aludni.")
            assert said.asked and "- ma: zoé nem tud aludni" in said.asked.context
            await family.say(NEXT_DOOR, "marci is ébren van", "Jó éjt, Marci!")
            # The server looks for a day to note every ten minutes. The next look falls into the tale.
            await family.silence(10)
            long = [f"A róka a {n}. dombra is felmászott. " for n in "123456789"] * 4
            await family.begin(ONE, "mesélj egy hosszú mesét a rókáról", *long)
            await family.wait(75)
            assert family.home_time() == "2030-03-02 00:00"
            assert family.noted == [], "somebody is still being told a tale"
            await family.press(ONE)
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert said.text == OFF and said.asked
            assert "- tegnap: zoé nem tud aludni" in said.asked.context
            assert NOTES not in said.asked.context
            said = await family.say(ONE, "folytasd", "Aztán elaludt.")
            assert said.asked and said.asked.tale
            await family.silence(3)
            assert sorted(house for house, _ in family.noted) == ["h1", "h2"]
            texts = dict(family.noted)
            assert "rókáról" in texts["h1"] and "lámpát" not in texts["h1"], "that was today"
            assert "marci" in texts["h2"] and "zoé" not in texts["h2"].lower()
            said = await family.say(ONE, "szia mikrobi", "Szia!")
            assert said.asked and "- tegnap: Zoé a rókás mesét szereti." in said.asked.context
            assert said.asked.context.startswith(FACTS)
        async with family.server(NEXT_DOOR):
            await family.silence(12)
            assert len(family.noted) == 2, "each day is paid for once"
            said = await family.say(NEXT_DOOR, "jó reggelt", "Jó reggelt!")
            assert said.asked and "zoé nem tud" not in said.asked.context
        days = family.rows("SELECT household, day, done FROM digests ORDER BY household")
        assert days == [("h1", "2030-03-01", 1), ("h2", "2030-03-01", 1)]
        assert family.rows("SELECT day, count(*) FROM turns GROUP BY day ORDER BY day") == [
            ("2030-03-01", 3),
            ("2030-03-02", 4),
        ]


async def test_a_home_that_hangs_during_a_tale(
    loopback_tls: Tls, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with evening(loopback_tls, monkeypatch, tmp_path) as family:
        ours, theirs = family.homes["h1"], family.homes["h2"]
        ours.lamp = theirs.lamp = "on"
        async with family.server(ONE, TWO, NEXT_DOOR):
            await begin_the_fox(family)
            ours.hangs = "everything"
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert said.text.endswith(UNREACHABLE) and said.asked
            said = await family.say(ONE, "folytasd", "Egy este elindult.")
            assert said.asked and said.asked.tale and SO_FAR in said.asked.note
            # The other robots of both families notice nothing of it.
            tale = await family.begin(TWO, "mesélj egy mesét", *FOX)
            order = await family.begin(ONE, "kapcsold le a lámpát", home("turn_off"))
            said = await family.say(NEXT_DOOR, "kapcsold le a lámpát", home("turn_off"))
            assert said.text == OFF
            assert (await family.finish(ONE, order)).text.endswith(UNREACHABLE)
            assert (await family.finish(TWO, tale)).text.endswith("Egy este elindult.")
            # A tale with an order in one breath: the tale is told to its end.
            said = await family.say(
                ONE, "kapcsold le a lámpát és folytasd a mesét", *FOX, home("turn_off")
            )
            assert said.text.endswith(f"Egy este elindult. {UNREACHABLE}")
            # The button does not wait for the home.
            await family.begin(ONE, "kapcsold le a lámpát", home("turn_off"))
            at = family.room.clock.now
            await family.press(ONE)
            assert family.room.clock.now - at < SECOND
            ours.hangs = "services"
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert "Nem tudom biztosan, hogy sikerült-e. A lámpa ég." in said.text
            ours.hangs = ""
            said = await family.say(ONE, "kapcsold le a lámpát", home("turn_off"))
            assert said.text == OFF and ours.lamp == "off"
            said = await family.say(ONE, "folytasd a mesét", "Vége lett.")
            assert said.asked and "lámpa" not in said.asked.note
            ours.hangs = "services"
            await family.begin(ONE, "kapcsold fel a lámpát", home("turn_on"))
            await family.wait(1)
        assert ours.services == ["lost", "light.turn_off", "lost"]
        ours.hangs = ""
        async with family.server(ONE):  # The end of the server did not wait for the home either.
            said = await family.say(ONE, "kapcsold fel a lámpát", home("turn_on"))
            assert said.text == ON and len(ours.calls) == 4, "once for each order"
        outcomes = "SELECT outcome FROM operations WHERE household = 'h1' ORDER BY rowid"
        assert [o for (o,) in family.rows(outcomes)] == ["uncertain", "done", "uncertain", "done"]
