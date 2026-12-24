"""Hungarian sentences with the call that a model proposes for them: which ones act at once."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from mikrobi.language import pack
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.storage.store import Place, opened
from mikrobi.tools.home.control import NAME, Hand, Home
from mikrobi.tools.home.devices import devices
from mikrobi.tools.home.heard import verdict
from mikrobi.tools.home.ports import Sent
from mikrobi.tools.home.speech import State

DEVICES = devices(
    [
        {"name": "olvasólámpa", "kind": "light", "entity": "light.o", "aliases": ["kislámpa"]},
        {"name": "konyhai lámpa", "kind": "light", "entity": "light.k"},
        {"name": "fűtés", "kind": "climate", "entity": "climate.f", "min": 18, "max": 24},
        {"name": "hőmérséklet", "kind": "sensor", "entity": "sensor.n", "area": "nappali"},
    ]
)
KIS, KONYHA, FUTES = "olvasólámpa", "konyhai lámpa", "fűtés"

# What was heard | device | action | value | level before, "off" for off. The target is 21 °C.
ACT = f"""
kapcsold fel a konyhai lámpát | {KONYHA} | turn_on | | off
kapcsold fel a villanyt a konyhában | {KONYHA} | turn_on | | off
kapcsold fel | {KIS} | turn_on | | off
légyszi kapcsold le a kislámpát | {KIS} | turn_off | | 50
felkapcsolnád az olvasólámpát | {KIS} | turn_on | | off
felkapcsolod a kislámpát | {KIS} | turn_on | | off
fel tudnád kapcsolni a kislámpát | {KIS} | turn_on | | off
oltsd le a villanyt a konyhában | {KONYHA} | turn_off | | 50
eloltanád a kislámpát | {KIS} | turn_off | | 50
gyújtsd meg a kislámpát | {KIS} | turn_on | | off
gyújts villanyt | {KIS} | turn_on | | off
csináld fel a villanyt | {KIS} | turn_on | | off
legyen világos a konyhában | {KONYHA} | turn_on | | off
legyen sötét | {KIS} | turn_off | | 50
kapcsolj villanyt a konyhában | {KONYHA} | turn_on | | off
lámpát le | {KIS} | turn_off | | 50
kapcsold fel a villanyt mert nem látok ki | {KIS} | turn_on | | off
kapcsold fel a villanyt hogy ne legyen sötét | {KIS} | turn_on | | off
lefekszünk kapcsold le a villanyt | {KIS} | turn_off | | 50
fekszünk le de kapcsold fel a kislámpát | {KIS} | turn_on | | off
mesélj egy mesét és kapcsold le a kislámpát | {KIS} | turn_off | | 50
azt szeretném hogy kapcsold le a kislámpát | {KIS} | turn_off | | 50
kapcsold be a fűtést | {FUTES} | turn_on | | off
kapcsold ki a fűtést | {FUTES} | turn_off | | 21
állítsd le a fűtést | {FUTES} | turn_off | | 21
indítsd el a fűtést | {FUTES} | turn_on | | off
zárd el a fűtést | {FUTES} | turn_off | | 21
állítsd a fűtést huszonkettőre | {FUTES} | set | 22 | 21
állítsd a fűtést huszonkét fokra | {FUTES} | set | 22 | 21
állítsd a fűtést 22-re | {FUTES} | set | 22 | 21
állítsd a fűtést 22°C-ra | {FUTES} | set | 22 | 21
állítsd húszra a fűtést | {FUTES} | set | 20 | 21
állítsd be a fűtést húsz fokra | {FUTES} | set | 20 | 21
legyen huszonkettő | {FUTES} | set | 22 | 21
huszonkét fok legyen | {FUTES} | set | 22 | 21
legyen bent huszonhárom fok | {FUTES} | set | 23 | 21
legyen huszonkét és fél fok | {FUTES} | set | 22.5 | 21
legyen huszonkét fél fok | {FUTES} | set | 22.5 | 21
legyen huszonket es fel fok | {FUTES} | set | 22.5 | 21
legyen 22,5 fok | {FUTES} | set | 22.5 | 21
állítsd huszonkettő és félre a fűtést | {FUTES} | set | 22.5 | 21
vedd lejjebb a fűtést két fokkal | {FUTES} | set | 19 | 21
állítsd a kislámpát ötvenre | {KIS} | set | 50 | 80
állítsd a kislámpát harmincra | {KIS} | set | 30 | 80
állítsd a kislámpát 40%-ra | {KIS} | set | 40 | 80
vedd fel a kislámpát hetvenre | {KIS} | set | 70 | 50
kapcsold fel a kislámpát húsz százalékra | {KIS} | set | 20 | off
állítsd a kislámpát maximumra | {KIS} | set | 100 | 50
teljes fényerőt a konyhába | {KONYHA} | set | 100 | 50
vedd le a kislámpát minimumra | {KIS} | lower | | 50
vedd lejjebb fél fokkal a fűtést | {FUTES} | lower | 0.5 | 21
vedd le fel fokkal a fűtést | {FUTES} | lower | 0.5 | 21
vedd le a fűtést másfél fokkal | {FUTES} | lower | 1.5 | 21
vedd feljebb egy fokkal | {FUTES} | raise | 1 | 21
vedd feljebb a fűtést 22 fokra | {FUTES} | raise | 1 | 21
vedd feljebb a hőmérsékletet fél fokkal | {FUTES} | raise | 0.5 | 21
túl hideg van bent vedd feljebb a fűtést | {FUTES} | raise | | 21
egy kicsit melegebbet kérek | {FUTES} | raise | | 21
legyen egy kicsit hűvösebb | {FUTES} | lower | | 21
tekerd fel a fűtést | {FUTES} | raise | | 21
fűts jobban | {FUTES} | raise | | 21
fűts kevésbé | {FUTES} | lower | | 21
melegíts egy kicsit | {FUTES} | raise | | 21
egy kicsit több fényt kérek | {KIS} | raise | | 50
egy kicsit kevesebb fényt | {KIS} | lower | | 50
legyen egy kicsit világosabb | {KIS} | raise | | 50
tompítsd a kislámpát | {KIS} | lower | | 50
erősítsd a fényt | {KIS} | raise | | 50
vedd lejjebb egy kicsit a kislámpát | {KIS} | lower | | 15
vedd feljebb egy kicsit a kislámpát | {KIS} | raise | | 90
"""
ASK = f"""
ki vagy te | {KIS} | turn_off | | 50
ki lakik a barlangban | {KIS} | turn_off | | 50
ki | {KIS} | turn_off | | 50
ki kapcsolta le a kislámpát | {KIS} | turn_off | | 50
felkapcsoltad a kislámpát | {KIS} | turn_on | | off
le van kapcsolva a kislámpa | {KIS} | turn_off | | 50
mi van ha lekapcsolom a kislámpát | {KIS} | turn_off | | 50
kapcsold le a kislámpát ha elaludtam | {KIS} | turn_off | | 50
kapcsold le a kislámpát tíz perc múlva | {KIS} | turn_off | | 50
ne kapcsold le a kislámpát | {KIS} | turn_off | | 50
nem kell felkapcsolni a kislámpát | {KIS} | turn_on | | off
nem kértem hogy kapcsold le a villanyt | {KIS} | turn_off | | 50
azt mondtam hogy ne kapcsold le | {KIS} | turn_off | | 50
kapcsold fel vagyis le | {KIS} | turn_on | | off
Kapcsold fel, vagyis le! | {KIS} | turn_on | | off
vedd fel a kabátod | {KIS} | turn_on | | off
vedd fel a kabátod | {FUTES} | raise | | 21
vedd le a fűtést | {FUTES} | turn_off | | 21
kapcsold fel a villanyt | {FUTES} | turn_on | | off
kapcsold ki a fűtést | {KIS} | turn_off | | 50
legyen világos | {FUTES} | turn_on | | off
kapcsold fel a villanyt a gyerekszobában | {KIS} | turn_on | | off
kapcsold fel a villanyt a konyhában | {KIS} | turn_on | | off
mesélj húsz percig | {FUTES} | set | 20 | 21
legyen húsz perc mese | {FUTES} | set | 20 | 21
hát legyen meleg | {FUTES} | set | 22 | 21
legyen 22 fok | {KIS} | set | 22 | 50
állítsd a fűtést húszra | {FUTES} | set | 22 | 21
vedd le a fűtést huszonkét fokra | {FUTES} | set | 22 | 21
vedd le a fűtést fél fokkal | {FUTES} | lower | 3 | 21
vedd le a fűtést két fokkal | {FUTES} | lower | | 21
vedd fel a kislámpát minimumra | {KIS} | raise | | 50
mesélj még többet | {KIS} | raise | | 50
ki a magasabb | {KIS} | raise | | 50
hideg van bent | {FUTES} | raise | | 21
mesélj arról hogy a nyuszi felkapcsolja a lámpát | {KIS} | turn_on | | off
kikapcsolódni megyünk | {KIS} | turn_off | | 50
huszonkét fok volt | {FUTES} | set | 22 | 21
húsz fokos víz legyen | {FUTES} | set | 20 | 21
kapcsold ki a rádiót | {KIS} | turn_off | | 50
vedd feljebb a hangerőt | {KIS} | raise | | 50
vedd le a hangerőt húszra | {KIS} | set | 20 | 50
állíts be ébresztőt hétre | {KIS} | set | 7 | 50
legyen sötét a mesében | {KIS} | turn_off | | 50
"""


class Assistant:
    def __init__(self, states: Mapping[str, State]) -> None:
        self.states = states
        self.calls: list[tuple[str, str, Mapping[str, object]]] = []

    async def read(self, entity: str) -> State | None:
        return self.states[entity]

    async def call(self, service: str, entity: str, data: Mapping[str, object]) -> Sent:
        self.calls.append((service, entity, data))
        return Sent.DONE


def around(before: str) -> Assistant:
    if before == "off":
        light, climate = State("off", {}), State("off", {"temperature": 21})
    else:
        light = State("on", {"brightness": round(int(before) * 2.55)})
        climate = State("heat", {"temperature": 21})
    return Assistant({"light.o": light, "light.k": light, "climate.f": climate})


def call(device: str, action: str, value: str = "") -> tuple[ToolCall, ...]:
    given: dict[str, object] = {"device": device, "action": action}
    if value:
        given["value"] = float(value)
    return (ToolCall("1", NAME, given, ""),)


@pytest.mark.asyncio
@pytest.mark.parametrize(("table", "acts"), [(ACT, True), (ASK, False)], ids=["act", "ask"])
async def test_the_sentences(tmp_path: Path, table: str, acts: bool) -> None:
    wrong = []
    tmp_path.chmod(0o700)
    async with opened(str(tmp_path), print) as store:
        for number, line in enumerate(table.strip().splitlines()):
            heard, device, action, value, before = (cell.strip() for cell in line.split("|"))
            house = around(before)
            hand = Hand(Home(DEVICES, house), store, Place("h1", "d"), f"s{number}")
            said = await hand.run(1, lambda: True, heard, call(device, action, value))
            if len(house.calls) != acts or (pack.home.DOUBT in said) is acts:
                wrong.append(f"{line} -> {said}")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        *((text, True) for text in (
            "Igen!", "Jó, kérlek.", "igen kérem", "igen légy szíves", "igen légyszíves",
            "igen lécci", "persze hogy", "hát persze", "jó legyen", "igen szeretném", "naná",
            "Jöhet!", "Mehet!", "Igen, jöhet!", "Hogyne!", "Aha.", "Jo\u0308het!",
        )),
        *((text, False) for text in (
            "Nem, köszönöm.", "Mégse", "nem kell", "dehogy", "hagyd így", "ne köszi",
            "persze hogy nem", "nem jó",
        )),
        *((text, None) for text in (
            "Igen, de a másikat", "igen nem", "Robi", "", "legyen", "hogy", "igen kapcsold le",
            "nem a másikat", "Jöhet egy mese!", "Nem jöhet!", "Mehet a másik is",
        )),
    ],
)  # fmt: skip
def test_a_plain_answer(text: str, expected: bool | None) -> None:
    assert verdict(text) is expected


@pytest.mark.asyncio
async def test_the_same_question_comes_at_most_twice(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    house = around("off")
    async with opened(str(tmp_path), print) as store:
        hand = Hand(Home(DEVICES, house), store, Place("h1", "d"), "s")

        async def say(heard: str, number: int) -> str:
            assert not hand.settles(heard)
            said = await hand.run(number, lambda: True, heard, call(KIS, "turn_on"))
            hand.asked()
            return said

        said = [await say("A kislámpa!", number) for number in range(1, 5)]
        assert said[0] == said[1] and "Felkapcsoljam" in said[0]
        assert said[2] == pack.home.GIVEN_UP and said[3] == said[0]
        assert not hand.settles("Miért?") and not hand.settles("És?")
        assert [await say("A kislámpa!", n) for n in (5, 6)] == [said[0]] * 2, "a new start"
        assert hand.settles("Igen, kérem.") and house.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("heard", "action", "value"),
    [("állítsd a fűtést 21 fokra", "set", "21"), ("vedd feljebb a fűtést", "raise", "")],
)
async def test_a_thermostat_that_is_off(
    tmp_path: Path, heard: str, action: str, value: str
) -> None:
    tmp_path.chmod(0o700)
    house = around("off")
    async with opened(str(tmp_path), print) as store:
        hand = Hand(Home(DEVICES, house), store, Place("h1", "d"), "s")
        said = await hand.run(1, lambda: True, heard, call(FUTES, action, value))
        assert said == "A fűtés ki van kapcsolva. Bekapcsoljam?" and house.calls == []
        hand.asked()
        assert hand.settles("Igen.")
        assert await hand.run(2, lambda: True, "Igen.", ()) == "A fűtés bekapcsolva."
        assert house.calls == [("turn_on", "climate.f", {})]


@pytest.mark.asyncio
async def test_a_bit_more_stops_at_the_limit(tmp_path: Path) -> None:
    tmp_path.chmod(0o700)
    async with opened(str(tmp_path), print) as store:
        for number, (before, action, heard, level) in enumerate(
            [("90", "raise", "feljebb", 100), ("15", "lower", "lejjebb", 1)]
        ):
            house = around(before)
            hand = Hand(Home(DEVICES, house), store, Place("h1", "d"), f"s{number}")
            await hand.run(1, lambda: True, f"vedd {heard} a kislámpát", call(KIS, action))
            assert house.calls == [("turn_on", "light.o", {"brightness_pct": level})]
        house = around("100")
        hand = Hand(Home(DEVICES, house), store, Place("h1", "d"), "top")
        said = await hand.run(1, lambda: True, "vedd feljebb a kislámpát", call(KIS, "raise"))
        assert "már száz százalékra" in said and house.calls == []
