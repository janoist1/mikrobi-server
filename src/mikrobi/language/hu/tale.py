"""Requests for a tale and for its next part, and what the model is told then.

Without accents, but for the notes to the model.
"""

from mikrobi.language.hu.words import NAMES, NOT, POLITE, YES
from mikrobi.language.text import folded, phrases


def _words(text: str) -> frozenset[str]:
    return frozenset(folded(text))


_NAMES = frozenset(name for (name,) in NAMES)
REFUSALS = NOT | _words("soha")
QUESTION = _words("ki mi mit milyen melyik hány mennyi miért mikor hol hogyan kinek miről kiről")
# Verbs that ask the robot. "Meséljek?" and "mesélt" are others.
_TELL = _words("mesélj meséljél mesélnél mesélhetnél")
ASK = _TELL | _words(
    "mondj mondjál mondanál mondhatnál olvass olvasnál kérek kérünk kérnék kérnénk szeretnék "
    "szeretnénk akarok akarunk hallgassunk halljunk tudsz tudnál jöhet jöhetne legyen"
)
RECITE = phrases("mondd el", "mondjad el", "meséld el")
OFFER = _words("jöhet jöhetne legyen")
"""With these the tale is the subject: "jöhet egy mese"."""
# Who asks like this and goes on with one of these wants something else than to listen.
OTHER_ACTS = _words("írni nézni rajzolni kitalálni ajánlani kérdezni játszani")
OWN_WISH = _words("szeretnék szeretnénk akarok akarunk")
OWN_ACTS = _words("mondani mesélni olvasni")
BESIDE = _words("is én te most ma már még inkább nagyon")
CAN = _words("tudsz tudnál")
ARTICLES = _words("a az azt ezt el")
THE = ("a", "az")
JOINS = _words("és hanem de mert hogy vagy aki ami")
_TALE = ("meset", "meseket", "mesit")  # Also "tündérmesét" and "népmesét".
_STORY = _words("történetet sztorit")
_NO_TALE = _words("Emesét")
# Beside a bare "mesélj" these name nothing to talk about.
NOTHING = (
    _TELL
    | _NAMES
    | _words(
        "tudsz tudnál mesélni szeretném ha nekem nekünk még egy egyet valami valamit most légyszi kérlek na "
        "akkor jó szép szépet érdekeset rövidet hosszút izgalmasat vicceset vidámat inkább is"
    )
)
AROUND = NOTHING | _words(
    "szia sziasztok helló halló oké igen hát figyelj köszi köszönöm unatkozom unatkozunk nem tudok "
    "tudunk aludni álmos vagyok vagyunk lefekvés van"
)
BARE = _NAMES | _words(
    "egy esti még akkor jó na kérlek légyszi szép rövid hosszú új másik most nekem nekünk"
)
ABOUT_THEMSELVES = ("vagyok", "eves")
"""How a short remark about the speaker ends: "hatéves", "öt éves"."""

# These go on with a tale only right after it, and then the whole request is one of them.
GO_ON = phrases(
    "folytasd", "folytassad", "folytassuk", "folytathatod", "folytatást kérek", "tovább",
    "mesélj tovább", "mesélj még", "mondd tovább", "mondjad tovább", "és tovább", "még",
    "aztán", "és aztán", "és utána", "mi történt", "és mi történt", "mi történt aztán",
    "mi történt utána", "és mi történt utána", "mi lett a vége", "és mi lett a vége",
    "hol tartottunk", "meséld tovább", "nincs vége", "folytasd onnan ahol abbahagytad",
    "folytasd ahol abbahagytad", "folytasd onnan ahol tartottunk", "folytasd ahol tartottunk",
)  # fmt: skip
GO_BACK = _words("folytasd folytassad folytassuk folytatnád tovább")
THE_TALE = _words("mesét meséd mesédet történetet sztorit")

# All that may stand in a request of which every word is known. Its topic is "a rókáról".
PLAIN = (
    (ASK - _words("hallgassunk halljunk"))
    | AROUND
    | BARE
    | BESIDE
    | ARTICLES
    | GO_BACK
    | THE_TALE
    | _words("és de mondd meséld olvasni")
)

AGREED = POLITE | phrases(*YES, "na", "légy szíves")
"""What may stand around GO_ON."""

NOTE = (
    "Most mesét mondj. Rögtön a mesével kezdd, bevezető szavak nélkül. Legyen kerek egész: eleje, "
    "fordulata és megnyugtató vége. Harmincöt-negyven rövid, képszerű mondat legyen, együtt "
    "nagyjából kétezer-kétszáz karakter, háromezernél semmiképp sem több. Ha rövidet kértek, "
    "legyen harmadennyi. Közben ne kérdezz, és a végén ne ajánlj mást."
)


def next_note(told: str) -> str:
    return (
        f"Folytasd a mesét, amelyből eddig ez hangzott el: «{told}» Rögtön az utolsó elhangzott "
        "mondat utáni mondattal kezdd. Ne kezdd újra, és ne ismételd, ami már elhangzott. Vidd el "
        "a megnyugtató végéig, legfeljebb kétezer-kétszáz karakterben. Ha a mese már véget ért, "
        "mondd ezt meg egy mondatban, és kérdezd meg, mesélj-e újat."
    )


def is_tale(word: str) -> bool:
    """As the object of a verb."""
    return (word.endswith(_TALE) and word not in _NO_TALE) or word in _STORY


def is_offered(word: str) -> bool:
    """As the subject of OFFER."""
    return word.endswith("mese")


def is_topic(word: str) -> bool:
    """ "rókáról", after an article."""
    return word.endswith("rol")


def is_listener(word: str) -> bool:
    """ "Annának"."""
    return word.endswith(("nak", "nek")) and word not in ("ennek", "annak", "kinek", "minek")


def is_little_one(word: str) -> bool:
    """ "kismalacról" is somebody in a tale. "kisfiamról" is somebody at home."""
    return word.startswith("kis") and word.endswith("rol") and not word.endswith("mrol")


def wants_clause(before: tuple[str, ...]) -> bool:
    """ "Nem azt mondtam, hogy ..." says what is not wanted."""
    return before[-1:] == ("hogy",) and "nem" in before


def asks_to_tell(said: list[str]) -> bool:
    """ "Mesélj!" or "tudsz mesélni?", but not "meséld meg" or "mesélj meg valamit"."""
    can = "meselni" in said and not CAN.isdisjoint(said)
    asked = can or not _TELL.isdisjoint(said)
    return asked and not ("meg" in said and "egyet" not in said)
