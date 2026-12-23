"""Requests for a tale and for its next part. The package contract states the rules."""

from collections.abc import Sequence

from mikrobi.dialogue.phrases import NAMES, Words, clauses, folded, is_request, phrases
from mikrobi.dialogue.story.tempo import only_tempo

type Exchanges = Sequence[tuple[str, str]]
"""Question and the played part of its answer, oldest first."""


def _words(text: str) -> frozenset[str]:
    return frozenset(folded(text))


_NAMES = frozenset(name for (name,) in NAMES)
_NOT = _words("ne nem se sem soha")
_QUESTION = _words("ki mi mit milyen melyik hány mennyi miért mikor hol hogyan kinek")
# Verbs that ask the robot. "Meséljek?" and "mesélt" are others.
_TELL = _words("mesélj meséljél mesélnél mesélhetnél")
_ASK = _TELL | _words(
    "mondj mondjál mondanál mondhatnál olvass olvasnál kérek kérünk kérnék kérnénk szeretnék "
    "szeretnénk akarok akarunk hallgassunk halljunk tudsz tudnál jöhet jöhetne legyen"
)
_RECITE = phrases("mondd el", "mondjad el", "meséld el")
_OFFER = _words("jöhet jöhetne legyen")
# Who asks like this and goes on with one of these wants something else than to listen.
_OTHER_ACTS = _words("írni nézni rajzolni kitalálni")
_OWN_WISH = _words("szeretnék szeretnénk akarok akarunk")
_OWN_ACTS = _words("mondani mesélni olvasni")
_BESIDE = _words("is én te most ma már még inkább nagyon")
_TALE = ("meset", "meseket", "mesit")  # Also "tündérmesét" and "népmesét".
_STORY = _words("történetet sztorit")
_NO_TALE = _words("Emesét")
# Beside a bare "mesélj" these name nothing to talk about.
_NOTHING = (
    _TELL
    | _NAMES
    | _words(
        "tudsz tudnál mesélni szeretném ha nekem nekünk még egy egyet valami valamit most légyszi kérlek na "
        "akkor jó szép szépet érdekeset rövidet hosszút izgalmasat vicceset vidámat inkább is"
    )
)
_AROUND = _NOTHING | _words(
    "szia sziasztok helló halló oké igen hát figyelj köszi köszönöm unatkozom unatkozunk nem tudok "
    "tudunk aludni álmos vagyok vagyunk lefekvés van"
)
_BARE = _NAMES | _words("egy esti még akkor jó na kérlek légyszi szép rövid hosszú új másik most")

# These go on with a tale only right after it, and then the whole request is one of them.
_GO_ON = phrases(
    "folytasd", "folytassad", "folytassuk", "folytathatod", "folytatást kérek", "tovább",
    "mesélj tovább", "mesélj még", "mondd tovább", "mondjad tovább", "és tovább", "még",
    "aztán", "és aztán", "és utána", "mi történt", "és mi történt", "mi történt aztán",
    "mi történt utána", "és mi történt utána", "mi lett a vége", "és mi lett a vége",
    "hol tartottunk", "meséld tovább", "nincs vége",
)  # fmt: skip
_GO_BACK = _words("folytasd folytassad folytassuk folytatnád fejezd tovább")
_THE_TALE = _words("mesét meséd mesédet történetet sztorit")

HEAD, TAIL = 400, 1_800  # Characters: who is in it, and where it stopped.

TALE = (
    "Most mesét mondj. Rögtön a mesével kezdd, bevezető szavak nélkül. Legyen kerek egész: eleje, "
    "fordulata és megnyugtató vége. Harmincöt-negyven rövid, képszerű mondat legyen, együtt "
    "nagyjából kétezer-kétszáz karakter, háromezernél semmiképp sem több. Ha rövidet kértek, "
    "legyen harmadennyi. Közben ne kérdezz, és a végén ne ajánlj mást."
)
GO_ON = (
    "Folytasd a mesét, amelyből eddig ez hangzott el: «{told}» Rögtön az utolsó elhangzott mondat "
    "utáni mondattal kezdd. Ne kezdd újra, és ne ismételd, ami már elhangzott. Vidd el a "
    "megnyugtató végéig, legfeljebb kétezer-kétszáz karakterben. Ha a mese már véget ért, "
    "mondd ezt meg egy mondatban, és kérdezd meg, mesélj-e újat."
)


def asks_tale(text: str) -> bool:
    """Whether the words alone ask for a tale."""
    parts = clauses(text)
    if any(_names_tale(part) for part in parts):
        return True
    return any(map(_just_tell, parts)) and all(_just_tell(p) or _says_nothing(p) for p in parts)


def _is_tale(word: str) -> bool:
    return (word.endswith(_TALE) and word not in _NO_TALE) or word in _STORY


def _refused(before: Words) -> bool:
    """A "nem" right before the verb. "Nem tudok aludni mondj egy mesét" is a request."""
    while before and before[-1] in _BESIDE:
        before = before[:-1]
    return bool(before) and before[-1] in _NOT


def _names_tale(spoken: Words) -> bool:
    named = any(map(_is_tale, spoken))
    if named and all(_is_tale(word) or word in _BARE for word in spoken):
        return True  # "Egy mesét kérlek"
    said = set(spoken)
    if said & _OTHER_ACTS or (said & _OWN_WISH and said & _OWN_ACTS):
        return False
    for at, word in enumerate(spoken):
        if word in _ASK or spoken[at : at + 2] in _RECITE:
            offered = word in _OFFER and any(other.endswith("mese") for other in spoken)
            before = spoken[:at]
            if (named or offered) and not (_refused(before) or _QUESTION & set(before)):
                return True
    return False


def _just_tell(spoken: Words) -> bool:
    """ "Mesélj!", "Mesélj valamit Annának!" or "Mesélj a kismalacról!"."""
    said = [word for word in spoken if not (_for_whom(word) or _little_one(word))]
    if len(said) < len(spoken):
        said = [word for word in said if word not in ("a", "az")]
    goes_on = "meg" in said and "egyet" not in said
    can = "meselni" in said and ("tudsz" in said or "tudnal" in said)
    asked = can or any(word in _TELL for word in said)
    return asked and set(said) <= _NOTHING and not goes_on


def _for_whom(word: str) -> bool:
    return word.endswith(("nak", "nek")) and word not in _words("ennek annak kinek minek")


def _little_one(word: str) -> bool:
    """ "kismalacról" is somebody in a tale. "kisfiamról" is somebody at home."""
    return word.startswith("kis") and word.endswith("rol") and not word.endswith("mrol")


def _says_nothing(spoken: Words) -> bool:
    return set(spoken) <= _AROUND or (len(spoken) < 4 and spoken[-1] in ("vagyok", "eves"))


def _goes_back(text: str) -> bool:
    """ "Folytasd a tegnapi mesét!" finds the last tale, whatever was said since."""
    return any(
        word in _GO_BACK and _THE_TALE & set(part) and not _refused(part[:at])
        for part in clauses(text)
        for at, word in enumerate(part)
    )


def _goes_on(text: str) -> bool:
    return is_request(folded(text), _GO_ON) or only_tempo(text)


def told(text: str, exchanges: Exchanges) -> str:
    """All that was heard of the tale that `text` goes on with. Empty if it does not."""
    if not (named := _goes_back(text)) and not _goes_on(text):
        return ""
    parts: list[str] = []  # From the last one back.
    sure = 0  # So many of them stay, even if what follows leads to no tale.
    for question, answer in reversed(exchanges):
        back = _goes_back(question)
        if back or _goes_on(question):
            parts.append(answer)
            if back:
                named, sure = True, len(parts)
        elif asks_tale(question):
            first = [_whole(part) for part in (answer, *reversed(parts))]
            return " ".join([*first[:-1], parts[0] if parts else answer])
        elif not named:
            return ""  # Without its name a tale is only what was talked about just now.
        else:
            del parts[sure:]
    return ""


def _whole(part: str) -> str:
    """Without the piece of a sentence at its end. The next part began before that sentence."""
    end = max(part.rfind(mark) for mark in ".!?…")
    return part[: end + 1] if end >= 0 else part


def excerpt(tale: str) -> str:
    """Its beginning and its end, which is the end of a sentence."""
    tale = _whole(tale)
    if len(tale) <= HEAD + TAIL:
        return tale
    return f"{tale[:HEAD].rpartition(' ')[0]} […] {tale[-TAIL:].partition(' ')[2]}"
