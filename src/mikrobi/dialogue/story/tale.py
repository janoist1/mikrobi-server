"""Requests for a tale and for its next part. The package contract states the rules."""

from collections.abc import Sequence

from mikrobi.dialogue.phrases import (
    NAMES,
    POLITE,
    Words,
    clauses,
    folded,
    is_request,
    phrases,
    without,
)
from mikrobi.dialogue.story.tempo import only_tempo, without_tempo

type Exchanges = Sequence[tuple[str, str]]
"""Question and the played part of its answer, oldest first."""


def _words(text: str) -> frozenset[str]:
    return frozenset(folded(text))


_NAMES = frozenset(name for (name,) in NAMES)
_NOT = _words("ne nem se sem soha")
_QUESTION = _words("ki mi mit milyen melyik hány mennyi miért mikor hol hogyan kinek miről kiről")
# Verbs that ask the robot. "Meséljek?" and "mesélt" are others.
_TELL = _words("mesélj meséljél mesélnél mesélhetnél")
_ASK = _TELL | _words(
    "mondj mondjál mondanál mondhatnál olvass olvasnál kérek kérünk kérnék kérnénk szeretnék "
    "szeretnénk akarok akarunk hallgassunk halljunk tudsz tudnál jöhet jöhetne legyen"
)
_RECITE = phrases("mondd el", "mondjad el", "meséld el")
_OFFER = _words("jöhet jöhetne legyen")
# Who asks like this and goes on with one of these wants something else than to listen.
_OTHER_ACTS = _words("írni nézni rajzolni kitalálni ajánlani kérdezni játszani")
_OWN_WISH = _words("szeretnék szeretnénk akarok akarunk")
_OWN_ACTS = _words("mondani mesélni olvasni")
_BESIDE = _words("is én te most ma már még inkább nagyon")
_CAN = _words("tudsz tudnál")
_ARTICLES = _words("a az azt ezt el")
_JOINS = _words("és hanem de mert hogy vagy aki ami")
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
_BARE = _NAMES | _words(
    "egy esti még akkor jó na kérlek légyszi szép rövid hosszú új másik most nekem nekünk"
)
FAR = 3  # More words between the verb and the tale, and they do not belong together.

# These go on with a tale only right after it, and then the whole request is one of them.
_GO_ON = phrases(
    "folytasd", "folytassad", "folytassuk", "folytathatod", "folytatást kérek", "tovább",
    "mesélj tovább", "mesélj még", "mondd tovább", "mondjad tovább", "és tovább", "még",
    "aztán", "és aztán", "és utána", "mi történt", "és mi történt", "mi történt aztán",
    "mi történt utána", "és mi történt utána", "mi lett a vége", "és mi lett a vége",
    "hol tartottunk", "meséld tovább", "nincs vége", "folytasd onnan ahol abbahagytad",
    "folytasd ahol abbahagytad", "folytasd onnan ahol tartottunk", "folytasd ahol tartottunk",
)  # fmt: skip
_GO_BACK = _words("folytasd folytassad folytassuk folytatnád tovább")
_THE_TALE = _words("mesét meséd mesédet történetet sztorit")

# All that may stand in a request of which every word is known. Its topic is "a rókáról".
_PLAIN = (
    (_ASK - _words("hallgassunk halljunk"))
    | _AROUND
    | _BARE
    | _BESIDE
    | _ARTICLES
    | _GO_BACK
    | _THE_TALE
    | _words("és de mondd meséld olvasni")
)

_YES = POLITE | phrases("igen", "jó", "na", "rendben", "persze", "légy szíves")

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


def only_telling(text: str) -> bool:
    """A tale is asked for by its name, or a tempo is, with nothing else that `text` could mean.

    So a word that stood beside it can only tell how the robot has to speak.
    """
    spoken = folded(text)
    bare = without_tempo(spoken)
    if bare != spoken and _goes_on(text):
        return True
    if not (_goes_back(text) or (asks_tale(text) and any(map(_is_tale, spoken)))):
        return False
    topics = {
        word
        for article, word in zip(bare, bare[1:], strict=False)
        if article in _ARTICLES and word.endswith("rol")
    }
    return all(word in _PLAIN | topics or _is_tale(word) for word in bare)


def _is_tale(word: str) -> bool:
    return (word.endswith(_TALE) and word not in _NO_TALE) or word in _STORY


def _refused(before: Words) -> bool:
    """A "nem" right before the word. "Nem tudok aludni mondj egy mesét" is a request."""
    while before and before[-1] in _BESIDE | _BARE:
        before = before[:-1]
    return bool(before) and before[-1] in _NOT


def _names_tale(spoken: Words) -> bool:
    tales = [at for at, word in enumerate(spoken) if _is_tale(word)]
    if tales and all(_is_tale(word) or word in _BARE for word in spoken):
        return True  # "Egy mesét kérlek"
    said = set(spoken)
    if said & (_OTHER_ACTS | _QUESTION) or (said & _OWN_WISH and said & _OWN_ACTS):
        return False
    offers = [at for at, word in enumerate(spoken) if word.endswith("mese")]
    return any(
        _asks_for(spoken, verb, tale)
        for verb, word in enumerate(spoken)
        if word in _ASK or spoken[verb : verb + 2] in _RECITE
        for tale in (offers if word in _OFFER else tales)
    )


def _asks_for(spoken: Words, verb: int, tale: int) -> bool:
    before = spoken[:verb]
    if (
        _refused(before)
        or _refused(spoken[:tale])
        or (before[-1:] == ("hogy",) and "nem" in before)
    ):
        return False
    if verb < tale:
        between = set(spoken[verb + 1 : tale]) - _BARE - _ARTICLES
        return len(between) <= FAR and not between & _JOINS
    # "Egy mesét kérek", but not "láttam egy mesét tudsz róla valamit".
    start = {word for word in spoken[:tale] if word not in _AROUND | _BARE}
    return verb == tale + 1 and not start and spoken[verb] not in _CAN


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
        word in _GO_BACK and _THE_TALE & set(part) and not _NOT & set(part[:at])
        for part in clauses(text)
        for at, word in enumerate(part)
    )


def _goes_on(text: str) -> bool:
    return only_tempo(text) or is_request(without(without_tempo(folded(text)), _YES), _GO_ON)


def chain(exchanges: Exchanges) -> list[int]:
    """Which exchanges told the last tale: its request, and what went on with it."""
    found: list[int] = []
    for at, (question, _) in enumerate(exchanges):
        if _goes_back(question):
            found += [at] if found else []
        elif _goes_on(question):
            # Without its name a tale is only what was talked about just now.
            found += [at] if found and found[-1] == at - 1 else []
        elif asks_tale(question):
            found = [at]
    return found


def told(text: str, exchanges: Exchanges) -> str:
    """All that was heard of the tale that `text` goes on with. Empty if it does not."""
    if not (named := _goes_back(text)) and not _goes_on(text):
        return ""
    found = chain(exchanges)
    if not found or not (named or found[-1] == len(exchanges) - 1):
        return ""
    *first, last = (exchanges[at][1] for at in found)
    return " ".join([*map(_whole, first), last])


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
