"""One table of what people say, as a recognizer may write it: without any punctuation.

When in doubt it is an ordinary question, because a wrong mode costs more than a missed one.
"""

import pytest

from mikrobi.dialogue.turn.plan import Modes

TALE = (("Mesélj egy mesét!", "Volt egy róka. Elment az erdőbe."),)

NEW = """
mesélj egy mesét
mesélj nekem egy szép rövid esti mesét
mondj egy mesét a kvízről
egy mesét kérek
kérünk egy mesét a sárkányról
unatkozom egy mesét kérek
szeretnék egy mesét hallani
szeretném hogy mondj egy mesét
nem tudok aludni mondj egy mesét
tudsz egy jó mesét
mondd el a piros sapkás mesét
jöhet egy esti mese
"""
NO_TALE = """
nem mesét kérek hanem egy kvízt
nem mesét szeretnék
ne mesét mondj hanem viccet
most nem mesét kérek
nem egy mesét kérek
kérek egy kvízt ne mesét
kérek egy kvízt se mesét se viccet
akarok játszani nem mesét
nem azt kértem hogy mondj egy mesét
nem szeretnék már több mesét
elég volt már a mesét ne mondd
tegnap láttam egy mesét tudsz róla valamit
tegnap láttam egy mesét mondj róla valamit
láttam a tévében egy mesét és szeretnék egy olyan játékot
szeretnék kérdezni valamit ki írta a Micimackó mesét
mondd el miről szól a János vitéz történetet tanuljuk
kérek vizet és anya olvas mesét
anya olvas mesét neked nem kell jöhet a zene
tudsz ajánlani egy jó mesét
mesélj magadról
mesélj egy viccet
"""
GO_ON = """
folytasd
igen folytasd
jó folytasd
folytasd kérlek
folytasd légy szíves
folytasd onnan ahol abbahagytad
folytasd ahol tartottunk
folytasd a mesét
folytasd a tegnapi mesét
mondd tovább a mesét
mesélj tovább
mi történt utána
"""
GO_ON_SLOWER = """
lassabban
folytasd lassabban
folytasd kicsit lassabban
lassabban folytasd
mesélj tovább lassabban
mondd tovább lassabban
igen folytasd egy kicsit lassabban kérlek
folytasd a mesét lassabban
"""
NOT_ON = """
ne folytasd
ne folytasd lassabban
ne folytasd a mesét
ne mondd tovább a mesét
ne meséld tovább a mesét
ne mondd már tovább ezt a mesét
nem kérem tovább a mesét
nem kell tovább a mesét mondani
fejezd be a mesét
most fejezd be a mesét kérlek
hagyd abba a mesét ne folytasd
nem hallottam lassabban
igen
jó
"""
SLOWER = """
lassabban
beszélj lassabban
beszélj megint lassabban
beszélj egy kicsit lassabban kérlek
tudnál lassabban beszélni
"""
NORMAL = """
beszélj normálisan
beszélj megint normálisan
beszélj rendesen
beszélj normál tempóval
beszélj újra normál tempóban
normál tempóban
"""
NO_TEMPO = """
hogyan lehet gyorsabban beszélni
hogy tudnék lassabban beszélni angolul
hogy kell gyorsabban mesélni
gyorsabban beszélni nehéz
a papagáj gyorsabban mondja
melyik állat fut gyorsabban
ne beszélj lassabban
ne beszélj normálisan
viselkedj rendesen
rendesen
megint gyorsabban fut
"""


def lines(table: str) -> list[str]:
    return table.strip().split("\n")


def kind(modes: Modes, text: str, exchanges: tuple[tuple[str, str], ...] = ()) -> str:
    plan = modes.plan(text, exchanges)
    if not plan.tale:
        return "ordinary"
    return "on" if "eddig ez hangzott el" in plan.note else "new"


@pytest.mark.parametrize("before", [(), TALE], ids=["fresh", "after-a-tale"])
@pytest.mark.parametrize(
    "text,expected",
    [(text, "new") for text in lines(NEW)] + [(text, "ordinary") for text in lines(NO_TALE)],
)
def test_a_request_for_a_tale(
    before: tuple[tuple[str, str], ...], text: str, expected: str
) -> None:
    assert kind(Modes(), text, before) == expected


@pytest.mark.parametrize(
    "text,expected,rate",
    [(text, "on", 0) for text in lines(GO_ON)]
    + [(text, "on", -10) for text in lines(GO_ON_SLOWER)]
    + [(text, "ordinary", 0) for text in lines(NOT_ON)],
)
def test_going_on_after_a_tale(text: str, expected: str, rate: int) -> None:
    modes = Modes()
    assert kind(modes, text, TALE) == expected
    assert modes.tempo.style(tale=False).rate == rate


@pytest.mark.parametrize(
    "text,rate",
    [(text, -20) for text in lines(SLOWER)]
    + [(text, 0) for text in lines(NORMAL)]
    + [(text, -10) for text in lines(NO_TEMPO)],
)
def test_the_tempo_of_a_slower_voice(text: str, rate: int) -> None:
    modes = Modes()
    modes.plan("beszélj lassabban", ())
    modes.plan(text, ())
    assert modes.tempo.style(tale=False).rate == rate
