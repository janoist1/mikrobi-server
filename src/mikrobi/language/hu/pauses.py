"""Words that tell how long to wait for more of them, and questions that need time to think."""

from mikrobi.language.hu import digits, endpoint, words
from mikrobi.language.text import Words, folded, phrases, without
from mikrobi.language.text import words as spelled

THINKING = phrases(
    "várj", "várjál", "várj csak", "várj még", "várj egy kicsit", "várj egy picit",
    "várj egy pillanatot", "várjunk", "várjunk csak", "egy pillanat", "pillanat",
    "gondolkodom", "gondolkozom", "gondolkodok", "gondolkozok", "gondolkodunk", "gondolkozunk",
    "gondolkodnom kell", "gondolkoznom kell", "hadd gondolkodjak", "hadd gondolkodjam",
    "hadd gondolkozzak", "hadd gondolkozzam", "hadd gondoljam végig", "mindjárt mondom",
    "mindjárt megvan", "mindjárt kitalálom",
)  # fmt: skip
_BESIDE_THINKING = THINKING | words.POLITE | phrases(
    "még", "most", "csak", "egy kicsit", "jó", "na", "nos", "hát", "izé", "szóval", "ezen", "jaj",
)  # fmt: skip
_STARTS_ANEW = THINKING | phrases("jaj")
GIVE_UP = phrases(
    "nem tudom", "nem tudom a választ", "nem tudom a megfejtést", "nem tudjuk", "feladom",
    "feladjuk", "fogalmam sincs", "passz",
)  # fmt: skip
HELP = phrases(
    "segíts", "segítség", "segíts egy kicsit", "segíts nekem", "segítesz", "kérek segítséget",
    "kérek egy kis segítséget",
)  # fmt: skip
# Whole requests in a game. Anywhere else they can go on: "mondd meg ... mennyi az idő".
IN_A_GAME = phrases(
    "mondd meg", "áruld el", "mi a megfejtés", "mondd meg a megfejtést", "áruld el a megfejtést",
    "következő", "következő kérdés", "jöhet a következő", "kérem a következőt",
)  # fmt: skip
# They get the hold of ordinary talk also where a sentence gets more.
COMMANDS = phrases(
    "hangosabban", "halkabban", "lassabban", "gyorsabban", "beszélj hangosabban",
    "beszélj halkabban", "beszélj lassabban", "beszélj gyorsabban", "hangosabban beszélj",
    "halkabban beszélj", "folytasd", "folytasd a mesét", "mesélj tovább",
)  # fmt: skip


def _is_er(word: str) -> bool:
    """With its accents. "Ő" alone is a pronoun."""
    return word != "ő" and endpoint.is_hesitation(word)


def _plain(text: str) -> tuple[Words, bool]:
    """Without accents and hesitations, and whether the last word was one."""
    said = spelled(text)
    while said and folded(said[-1]) in words.POLITE:
        said = said[:-1]
    kept = folded(" ".join(word for word in said if not _is_er(word)))
    return kept, bool(said) and _is_er(said[-1])


def thinks(text: str) -> bool:
    """The last words ask for time. More of them may follow."""
    spoken, er = _plain(text)
    return er or any(
        spoken[-len(phrase) :] == phrase and spoken[-len(phrase) - 1 : -len(phrase)] != ("ne",)
        for phrase in THINKING
    )


def only_thinks(text: str) -> bool:
    """Nothing but that, so there is nothing to answer."""
    return thinks(text) and not without(_plain(text)[0], _BESIDE_THINKING)


def latest(text: str) -> str:
    """What was said after the last "várj" or "jaj". It replaces what came before."""
    said = spelled(text)
    spoken = tuple("".join(folded(word)) for word in said)
    ends = [
        at + len(phrase)
        for phrase in _STARTS_ANEW
        for at in range(len(spoken))
        if spoken[at : at + len(phrase)] == phrase
    ]
    return " ".join(said[max(ends, default=0) :]) or text


_BEFORE_ANSWER = words.NAMES | phrases(
    "a", "az", "egy", "szerintem", "talán", "hát", "akkor", "ez", "ez egy", "ez az", "ez a",
)  # fmt: skip


def answer(text: str) -> Words:
    """What to compare with a solution: its words and digits, without what stands around them."""
    spoken = _plain(text)[0]
    while len(spoken) > 1 and (spoken[:1] in _BEFORE_ANSWER):
        spoken = spoken[1:]
    while len(spoken) > 1 and spoken[-1:] in words.NAMES:
        spoken = spoken[:-1]
    return numbers.in_digits(spoken)


def may_go_on(text: str) -> bool:
    """It ends with a number that is not over yet."""
    spoken = _plain(text)[0]
    return bool(spoken) and numbers.goes_on(spoken[-1])


_COLUMNS = frozenset(folded("b bé c cé d e f ef g gé h"))
"""Not "a" or "de": "a három" and "de három" begin a sentence."""
_ROWS = frozenset(folded("fent fönt felül lent alul középen középső felső alsó"))
_SIDES = frozenset(folded("balra bal jobbra jobb baloldalt jobboldalt középen középső"))
_AT = frozenset(folded("a az oldalt oldalra sarok sarokba sarokban"))
_CARDS = {word: str(at) for at, word in enumerate(
    folded("egyes kettes hármas négyes ötös hatos hetes nyolcas kilences"), 1
)}  # fmt: skip
_BETWEEN_CARDS = frozenset(folded("a az és meg kártya"))


def is_move(text: str) -> bool:
    """One field ("B3", "fent jobbra") or two cards ("a hármas és a hetes"), and no more."""
    spoken = answer(text)
    if len(spoken) == 1:
        return spoken[0][0] in "abcdefgh" and spoken[0][1:].isdecimal()
    if len(spoken) == 2 and spoken[0] in _COLUMNS and spoken[1].isdecimal():
        return True
    places = [word for word in spoken if word not in _AT]
    if len(places) == 2 and any(
        one in _ROWS and other in _SIDES for one, other in (places, places[::-1])
    ):
        return True
    cards = [_CARDS.get(word, word) for word in spoken if word not in _BETWEEN_CARDS]
    return len(cards) == 2 and all(card.isdecimal() for card in cards)


# What the robot has asked, by its last sentence

_RIDDLES = phrases(
    "mi az", "mi ez", "mi lehet az", "mi lehet ez", "ki az", "ki lehet az", "mi vagyok",
    "mi vagyok én", "ki vagyok", "ki vagyok én", "mire gondoltam", "mire gondolok",
    "melyik számra gondoltam", "melyik állatra gondoltam",
)  # fmt: skip
_HOW_MANY = frozenset(folded("mennyi hány"))
_TIMES = ("szor", "szer")
_OPEN_QUESTION = frozenset(folded(" ".join(endpoint.QUESTION_WORDS))) | frozenset(
    folded("vagy kivel kiről kié minek miben miből mitől meddig mekkora hányan hányadik")
)


def _number(word: str) -> str | None:
    return numbers.value(word) or (numbers.value(word[:-4]) if word.endswith(_TIMES) else None)


def asks_riddle(question: str) -> bool:
    """A riddle or a sum. A guess: "Mi az?" can also be asked about something else."""
    spoken = folded(question)
    if any(spoken[-len(riddle) :] == riddle for riddle in _RIDDLES):
        return True
    return bool(_HOW_MANY & set(spoken)) and sum(map(bool, map(_number, spoken))) >= 2


def asks_yes_or_no(question: str) -> bool:
    """A guess: it has no question word. "Igen?" only asks for a request."""
    spoken = set(folded(question))
    return bool(spoken - words.YES) and not spoken & _OPEN_QUESTION


def says_yes(text: str) -> bool:
    left = without(folded(text), words.POLITE)
    return bool(words.YES & set(folded(text))) and set(left) <= words.YES


def says_no(text: str) -> bool:
    left = without(folded(text), words.POLITE)
    return bool(left) and set(left) <= words.NOT


_PRETEND = phrases(
    "játsszuk azt", "játsszuk el", "játsszunk olyat", "játsszunk olyant", "játsszunk szerepet",
    "tegyünk úgy", "csináljunk úgy", "szerepjáték", "szerepjátékot", "legyél te", "te legyél",
    "te leszel", "mesélj velem", "meséljünk együtt", "találjunk ki egy mesét",
)  # fmt: skip


def pretends(request: str) -> bool:
    """It asks for a game of pretend or a tale told together."""
    spoken = folded(request)
    return any(
        spoken[at : at + len(phrase)] == phrase for phrase in _PRETEND for at in range(len(spoken))
    )
