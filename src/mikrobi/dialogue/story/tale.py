"""Requests for a tale and for its next part. The package contract states the rules."""

from collections.abc import Sequence

from mikrobi.dialogue.story.tempo import only_tempo, without_tempo
from mikrobi.language import pack
from mikrobi.language.request import is_request
from mikrobi.language.text import Words, clauses, folded, without

type Exchanges = Sequence[tuple[str, str]]
"""Question and the played part of its answer, oldest first."""


FAR = 3  # More words between the verb and the tale, and they do not belong together.
HEAD, TAIL = 400, 1_800  # Characters: who is in it, and where it stopped.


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
    if not (_goes_back(text) or (asks_tale(text) and any(map(pack.tale.is_tale, spoken)))):
        return False
    topics = {
        word
        for article, word in zip(bare, bare[1:], strict=False)
        if article in pack.tale.ARTICLES and pack.tale.is_topic(word)
    }
    return all(word in pack.tale.PLAIN | topics or pack.tale.is_tale(word) for word in bare)


def _refused(before: Words) -> bool:
    """A "not" right before the word. "I do not fall asleep tell me a tale" is a request."""
    while before and before[-1] in pack.tale.BESIDE | pack.tale.BARE:
        before = before[:-1]
    return bool(before) and before[-1] in pack.tale.REFUSALS


def _names_tale(spoken: Words) -> bool:
    tales = [at for at, word in enumerate(spoken) if pack.tale.is_tale(word)]
    if tales and all(pack.tale.is_tale(word) or word in pack.tale.BARE for word in spoken):
        return True  # "A tale, please"
    said = set(spoken)
    if said & (pack.tale.OTHER_ACTS | pack.tale.QUESTION) or (
        said & pack.tale.OWN_WISH and said & pack.tale.OWN_ACTS
    ):
        return False
    offers = [at for at, word in enumerate(spoken) if pack.tale.is_offered(word)]
    return any(
        _asks_for(spoken, verb, tale)
        for verb, word in enumerate(spoken)
        if word in pack.tale.ASK or spoken[verb : verb + 2] in pack.tale.RECITE
        for tale in (offers if word in pack.tale.OFFER else tales)
    )


def _asks_for(spoken: Words, verb: int, tale: int) -> bool:
    before = spoken[:verb]
    if _refused(before) or _refused(spoken[:tale]) or pack.tale.wants_clause(before):
        return False
    if verb < tale:
        between = set(spoken[verb + 1 : tale]) - pack.tale.BARE - pack.tale.ARTICLES
        return len(between) <= FAR and not between & pack.tale.JOINS
    # "A tale I want", but not "I saw a tale can you tell me about it".
    start = {word for word in spoken[:tale] if word not in pack.tale.AROUND | pack.tale.BARE}
    return verb == tale + 1 and not start and spoken[verb] not in pack.tale.CAN


def _just_tell(spoken: Words) -> bool:
    """ "Tell!", "Tell Anna something!" or "Tell about the little pig!"."""
    said = [
        word
        for word in spoken
        if not (pack.tale.is_listener(word) or pack.tale.is_little_one(word))
    ]
    if len(said) < len(spoken):
        said = [word for word in said if word not in pack.tale.THE]
    return pack.tale.asks_to_tell(said) and set(said) <= pack.tale.NOTHING


def _says_nothing(spoken: Words) -> bool:
    return set(spoken) <= pack.tale.AROUND or (
        len(spoken) < 4 and spoken[-1] in pack.tale.ABOUT_THEMSELVES
    )


def _goes_back(text: str) -> bool:
    """ "Go on with the tale of yesterday!" finds the last tale, whatever was said since."""
    return any(
        word in pack.tale.GO_BACK
        and pack.tale.THE_TALE & set(part)
        and not pack.tale.REFUSALS & set(part[:at])
        for part in clauses(text)
        for at, word in enumerate(part)
    )


def _goes_on(text: str) -> bool:
    return only_tempo(text) or is_request(
        without(without_tempo(folded(text)), pack.tale.AGREED), pack.tale.GO_ON
    )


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
