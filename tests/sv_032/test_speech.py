"""Words, numbers and sentences, with invented devices."""

import pytest

from mikrobi.language import pack
from mikrobi.tools.home import speech
from mikrobi.tools.home.devices import Device, Kind, devices, named
from mikrobi.tools.home.speech import State, Step


def device(kind: Kind, name: str) -> Device:
    (made,) = devices([{"name": name, "kind": str(kind), "entity": f"{kind}.x"}])
    return made


LAMP, HEAT = device(Kind.LIGHT, "állólámpa"), device(Kind.CLIMATE, "fűtés")
SENSOR = device(Kind.SENSOR, "páratartalom")


@pytest.mark.parametrize(
    ("value", "said"),
    [
        (0, "nulla"),
        (0.5, "fél"),
        (2, "két"),
        (10, "tíz"),
        (21.5, "huszonegy és fél"),
        (20.8, "húsz egész nyolc tized"),
        (19.96, "húsz"),
        (-3.2, "mínusz három egész két tized"),
        (-0.04, "nulla"),
        (100, "száz"),
        (1013, "1013"),
        (265, "kétszázhatvanöt"),
    ],
)
def test_numbers(value: float, said: str) -> None:
    assert pack.numbers.spoken_number(value) == said


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("lámpa", "lámpát"),
        ("kis lámpa", "kis lámpát"),
        ("fűtés", "fűtést"),
        ("csempe", "csempét"),
        ("rádió", "rádiót"),
        ("termosztát", "termosztátot"),
        ("fényszett", "fényszettet"),
        ("gömb", "gömböt"),
    ],
)
def test_the_accusative(name: str, said: str) -> None:
    assert pack.grammar.accusative(name) == said


@pytest.mark.parametrize(
    ("of", "value", "attributes", "said"),
    [
        (LAMP, "on", {"brightness": 128}, "Az állólámpa ég, ötven százalékon."),
        (LAMP, "on", {}, "Az állólámpa ég."),
        (LAMP, "off", {"brightness": None}, "Az állólámpa nem ég."),
        (LAMP, "unavailable", {}, "Az állólámpa most nem elérhető."),
        (HEAT, "off", {"current_temperature": 19}, "Bent tizenkilenc fok van. "
         "A fűtés ki van kapcsolva."),
        (HEAT, "heat", {"temperature": 21.5, "hvac_action": "heating"},
         "A fűtés huszonegy és fél fokra van állítva, és most fűt."),
        (HEAT, "heat", {"temperature": True}, "A fűtés be van kapcsolva."),
        (SENSOR, "41", {"unit_of_measurement": "%"}, "A páratartalom negyvenegy százalék."),
        (SENSOR, "7", {}, "A páratartalom hét."),
        (SENSOR, "nan", {}, "A páratartalom értéke: nan."),
    ],
)  # fmt: skip
def test_the_state(of: Device, value: str, attributes: dict[str, object], said: str) -> None:
    assert speech.status(of, State(value, attributes)) == said


def test_already_and_done() -> None:
    assert speech.already(Step(LAMP, False)) == "Az állólámpa már nem ég. Felkapcsoljam?"
    assert speech.already(Step(HEAT, True)) == "A fűtés már be van kapcsolva. Kikapcsoljam?"
    assert speech.already(Step(HEAT, level=20)) == "A fűtés már húsz fokra van állítva."
    assert speech.done(Step(HEAT, False)) == "A fűtés kikapcsolva."
    assert not Step(LAMP).holds(State("unknown", {}))
    assert not Step(LAMP, level=30).holds(State("off", {}))
    assert not Step(HEAT, level=20).holds(State("off", {"temperature": 20}))


def test_the_recognizer_hears_each_direction_as_often() -> None:
    assert speech.examples(LAMP)[:2] == (
        "kapcsold fel az állólámpát",
        "kapcsold le az állólámpát",
    )
    assert "vedd lejjebb a fűtést" in speech.examples(HEAT)
    assert speech.examples(SENSOR) == ("páratartalom",)


NAMES = ("lámpa", "konyhai lámpa", "fűtés", "TV")


@pytest.mark.parametrize(
    ("heard", "names"),
    [
        ("Kapcsold fel a lámpát!", {"lámpa"}),
        ("A lampaban nincs fény", {"lámpa"}),
        ("Kapcsold fel a konyhai lámpámat!", {"konyhai lámpa"}),
        ("A konyhai lámpát és a lámpát", {"konyhai lámpa", "lámpa"}),
        ("Kapcsold ki a TV-t!", {"TV"}),
        ("A konyhai világítást", set()),
        ("Lámpaernyő, fűtésszerelő", set()),
        ("", set()),
    ],
)
def test_the_devices_that_the_words_name(heard: str, names: set[str]) -> None:
    raw = [{"name": n, "kind": "light", "entity": f"light.x{i}"} for i, n in enumerate(NAMES)]
    assert {found.name for found in named(devices(raw), heard)} == names
