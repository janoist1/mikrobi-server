"""Wishes for another tempo, and what the robot says to them. The wishes are without accents."""

from mikrobi.language.hu.words import POLITE
from mikrobi.language.text import folded, phrases

RATES = {
    **dict.fromkeys(("lassabban", "lassabbra", "lassits"), -1),
    **dict.fromkeys(("gyorsabban", "gyorsabbra", "gyorsits"), 1),
}
"""1 is faster, -1 is slower."""
LONGER_PAUSES = phrases("hosszabb szünetekkel", "hosszabb szüneteket", "több szünettel")
SHORTER_PAUSES = phrases("rövidebb szünetekkel", "rövidebb szüneteket", "kevesebb szünettel")
USUAL = phrases(
    "normál tempóban", "normál tempóval", "rendes tempóban", "eredeti tempóban",
    "normál sebességgel",
)  # fmt: skip
USUALLY = phrases("normálisan", "rendesen")  # Only with a verb: "beszélj rendesen".
_POLITE = frozenset(word for phrase in POLITE for word in phrase)
DEGREE = frozenset(folded("egy kicsit picit sokkal még valamivel csak jóval el megint újra ismét"))
MUCH = frozenset({"sokkal", "joval"})
SPEAK = frozenset(
    folded(
        "beszélj beszéljél beszélnél beszélni mesélj meséljél meséld mesélnél mesélni tarts "
        "tartsál válts tudnál lehetne most"
    )
)
ALONE = SPEAK | DEGREE | _POLITE | {"es", "de", "a"}
"""What may stand around a wish that is the whole request."""
BESIDE = _POLITE | {"jo", "na"}
"""What may stand beside such a request."""
# Together with these it is about one thing that is said again or gone on with.
SAY = SPEAK | frozenset(folded("mondd mondjad mondjál mondanád mondani olvasd folytasd"))
# After "lassabban". Another word makes it a sentence about somebody: "gyorsabban fut".
AFTER = SAY | DEGREE | _POLITE | frozenset(folded("a az és de mert mesét tovább nekem nekünk"))
BETWEEN = DEGREE | frozenset(folded("a mesét nekem nekünk tovább"))
ASKS = frozenset(folded("hogy hogyan miért ki mi melyik mikor mennyivel"))
# "Gyorsabban beszélni nehéz" asks for nothing without one of these.
CAN = frozenset(folded("tudnál tudsz lehetne kérlek"))
INFINITIVES = frozenset(folded("beszélni mesélni mondani"))

SLOWER = ("Rendben, lassabban beszélek.", "Jó, lassítok.")
FASTER = ("Rendben, gyorsabban beszélek.", "Jó, gyorsítok.")
LONGER = ("Rendben, hosszabb szüneteket tartok.",)
SHORTER = ("Rendben, rövidebb szüneteket tartok.",)
NORMAL = ("Rendben, a szokásos tempómban beszélek.",)
LIMIT = ("Ennél jobban már nem tudok változtatni rajta.",)
