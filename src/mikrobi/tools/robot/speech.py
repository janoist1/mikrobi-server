"""The spoken orders about the volume and the questions about the battery.

The words are in language/hu/volume.py, the answers in robot.py beside it.
"""

from dataclasses import dataclass

from mikrobi.dialogue.story.tale import only_telling
from mikrobi.dialogue.turn.again import asks_again
from mikrobi.language import pack
from mikrobi.language.text import Words, clauses, folded, without

SOFTEST, LOUDEST = 10, 100  # As the button of the robot.
STEP, SMALL, LARGE = 20, 10, 40


@dataclass(frozen=True, slots=True)
class Volume:
    """`to` is a level, or `by` a step from the present one. `half` is half of the present one."""

    to: int | None = None
    by: int = 0
    half: bool = False

    def target(self, level: int) -> int:
        wanted = self.to if self.to is not None else level // 2 if self.half else level + self.by
        return max(SOFTEST, min(LOUDEST, wanted))


class Battery:
    """How much is left in it?"""


class Level:
    """How loud is it?"""


type Request = Volume | Battery | Level

_LEVELS, _STEPS = pack.volume.number_words()
_COMPLAINTS = {
    **dict.fromkeys(pack.volume.TOO_LOUD, -STEP),
    **dict.fromkeys(pack.volume.A_LITTLE_TOO_LOUD, -SMALL),
    **dict.fromkeys(pack.volume.TOO_SOFT, STEP),
    **dict.fromkeys(pack.volume.A_LITTLE_TOO_SOFT, SMALL),
}


def _measure(spoken: Words) -> tuple[Words, int | None, int | None, bool] | None:
    """The other words, a level, a step, and whether the number says "to" or "by".

    None if there is more than one number.
    """
    aimed = False
    left: list[str] = []
    levels: list[int] = []
    steps: list[int] = []
    for at, word in enumerate(spoken):
        before = spoken[at - 1] if at else ""
        if word.isdecimal():
            following = spoken[at + 1] if at + 1 < len(spoken) else ""
            (steps if following in pack.volume.BY else levels).append(min(int(word[:4]), LOUDEST))
            aimed = following in pack.volume.BY or following in pack.volume.UP_TO
        elif before.isdecimal() and word in pack.volume.TO | pack.volume.BY:
            pass
        elif word in _LEVELS:
            levels.append(_LEVELS[word])
            aimed = word.endswith(pack.volume.UP_TO)
        elif word in _STEPS:
            steps.append(_STEPS[word])
            aimed = True
        else:
            left.append(word)
    if len(levels) + len(steps) > 1:
        return None
    if levels and pack.volume.BY_PERCENT & set(left):
        levels, steps = [], levels
    return tuple(left), next(iter(levels), None), next(iter(steps), None), aimed


def _volume(spoken: Words) -> Volume | None:
    v = pack.volume
    if spoken in _COMPLAINTS:
        return Volume(by=_COMPLAINTS[spoken])
    if (measured := _measure(spoken)) is None:
        return None
    left, level, step, aimed = measured
    said = set(left) - v.AROUND
    degrees, about, voice = said & (v.A_LITTLE | v.A_LOT), said & v.VOLUME, said & v.VOICE
    if said & v.INFINITIVES and not said & v.CAN:
        return None
    if any(pair in v.A_FLY for pair in zip(spoken, spoken[1:], strict=False)):
        return None
    firm = bool(about or said & v.BE)
    up, down = bool(said & v.LOUDER), bool(said & v.SOFTER)
    itself = up or down or bool(about)  # It is about the volume, whatever else is said.
    known = v.DO | v.GO_ON | v.A_LITTLE | v.A_LOT | v.VOLUME | v.VOICE | v.LOUDER | v.SOFTER
    if said & v.GO_ON:
        known |= v.TALE
    if said & v.SPEAK or v.COULD_YOU & said and v.TO_SPEAK & said:
        up, down = up or bool(said & v.ALOUD), down or bool(said & v.HUSHED)
        known |= v.ALOUD | v.HUSHED
        itself = up or down or itself
    if firm or itself:
        up, down = up or bool(said & v.LOUD), down or bool(said & v.SOFT)
        known |= v.LOUD | v.SOFT
        itself = itself or up or down
    if about:
        up, down = up or bool(said & v.HIGHER), down or bool(said & v.LOWER)
        known |= v.HIGHER | v.LOWER
    if itself or (voice and said & v.DO):
        up, down = up or bool(said & v.UP), down or bool(said & v.DOWN)
        known |= v.UP | v.DOWN | v.PERCENT | v.BY_PERCENT
    if itself:
        up = up or bool(about and said & v.FULL)
        known |= v.FULL | v.TOP | v.BOTTOM | v.MIDDLE | v.HALF | v.AS
    known |= v.MOST | v.LEAST | v.AS
    if not said <= known or up and down:
        return None
    if level is not None or step:
        # A bare number may answer anything, and beside "louder" it may tell how many they are.
        clear = about or voice and (up or down) or itself and said & (v.PERCENT | v.BY_PERCENT)
        if not clear and not (aimed and said & v.TURN):
            return None
    ends = [
        to
        for ending, to in (
            (v.MOST | v.TOP, LOUDEST), (v.LEAST | v.BOTTOM, SOFTEST), (v.MIDDLE, 50),
        )
        if said & ending
    ]  # fmt: skip
    if level is not None:
        ends.append(level)
    if said & v.HALF:
        return None if ends or up or step else Volume(half=True)
    if ends:
        return Volume(to=ends[0]) if len(ends) == 1 and step is None else None
    if not (up or down):
        return None
    size = step or (SMALL if degrees & v.A_LITTLE else LARGE if degrees else STEP)
    return Volume(by=size if up else -size)


def _asks(spoken: Words) -> Request | None:
    v = pack.volume
    if spoken in v.STATES:
        return Battery()
    said = set(spoken) - v.AROUND
    if said & v.YOURS:
        said = {v.YOUR_CELL if word in v.CELL else word for word in said}
    if v.HOW in said and v.STANDS not in said:
        return None  # How a battery works is about all of them.
    if said & v.BATTERY and said & v.ASKS_BATTERY and said <= v.BATTERY | v.ASKS_BATTERY:
        return Battery()
    if said & v.VOLUME and said & v.HOW_MUCH and said <= v.VOLUME | v.ASKS_LEVEL:
        return Level()
    return None


def find(text: str) -> Request | None:
    """The one thing that `text` asks of the robot itself. goes_on() has what stands beside it."""
    return _alone(text) or _beside(text)[0]


def _alone(text: str) -> Request | None:
    text = pack.volume.halved(text)
    extra = pack.volume.BESIDE
    if asks_again(text):
        extra |= pack.requests.BESIDE_AGAIN
    parts, whole = clauses(text), folded(text)
    plain = [_plain(part) for part in parts]
    sentences = text.replace("!", ".").replace("?", ".").replace("…", ".").split(".")
    # A comma may also stand inside of it, or inside of its reason, but no end of a sentence.
    ways = (parts, [whole], plain, [_plain(folded(sentence)) for sentence in sentences])
    return next((one for way in ways if (one := _only(way, extra)) is not None), None)


def _beside(text: str) -> tuple[Volume | None, str]:
    """The volume in a request for a tale or another tempo, and that request without it.

    The rest has to be such a request with every word known, so a tale about somebody who does
    something quietly is no order.
    """
    tokens = text.split()
    keys = ["".join(folded(token)) for token in tokens]
    at = next((at for at, key in enumerate(keys) if key in pack.volume.HOW_LOUD), None)
    if at is None:
        return None, ""
    start = at
    if keys[start - 1 : start] and keys[start - 1] in pack.volume.A_LITTLE | pack.volume.A_LOT:
        start -= 2 if keys[: start - 1][-1:] == [pack.volume.A] else 1
    wish = pack.volume.TALK, *keys[start : at + 1]
    before, after = tokens[:start], tokens[at + 1 :]
    if before and keys[start - 1] in pack.words.NOT:
        return None, ""
    if before and folded(before[-1]) in pack.volume.JOINS:
        before.pop()
    elif after and folded(after[0]) in pack.volume.JOINS:
        after.pop(0)
    rest = " ".join(before + after).rstrip(" .,;:!?…") + "!"
    return (_volume(wish), rest) if only_telling(rest) else (None, "")


def goes_on(text: str) -> str:
    """What stands beside an order: a tale, its next part, a tempo, the last answer or nothing."""
    if asks_again(text):
        return pack.requests.AGAIN
    if _alone(text) is None:
        return _beside(text)[1]
    said = {word for part in clauses(text) for word in _plain(part)}
    if not said & pack.volume.GO_ON:
        return ""
    return pack.volume.GO_ON_WITH_TALE if said & pack.volume.TALE else pack.volume.JUST_GO_ON


def _plain(spoken: Words) -> Words:
    """Without its reason: because of something, or so that something does not happen.

    A reason ends where something else is asked for, so that this is never lost.
    """
    left: list[str] = []
    reason = False
    for at, word in enumerate(spoken):
        if word == pack.grammar.BECAUSE or spoken[at : at + 2] == pack.grammar.SO_THAT_NOT:
            reason = True
        elif word in pack.volume.ORDERS and reason:
            reason = False
            left += spoken[at - 1 : at] if spoken[at - 1] == pack.volume.DO_NOT else ()
        if not reason:
            left.append(word)
    return tuple(left)


def _only(parts: list[Words], extra: frozenset[Words]) -> Request | None:
    asked: list[Request] = []
    for part in parts:
        spoken = without(part, extra)
        # The words of a state or a complaint are looked up as they are said.
        bare = _core(spoken)
        exact = next((s for s in (*_COMPLAINTS, *pack.volume.STATES) if _core(s) == bare), spoken)
        if (one := _volume(exact) or _asks(exact)) is not None:
            asked.append(one)
        elif bare:
            return None
    return asked[0] if len(asked) == 1 else None


def _core(phrase: Words) -> Words:
    return tuple(word for word in phrase if word not in pack.volume.AROUND)


def same(level: int) -> str:
    """Nothing was left to change."""
    if level >= LOUDEST:
        return pack.robot.TOP
    return pack.robot.BOTTOM if level <= SOFTEST else pack.robot.already(level)
