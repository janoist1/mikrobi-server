"""What the heard words ask of a device. The model proposes, and this has to agree.

Whole words and simple rules. Whatever they do not know is no request, and then the robot asks.
Accents do not count, because recognizers are not consistent about them. Only "half" and "up" are
told apart by them where that is possible. The words are in language/hu/devices.py and numbers.py.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from mikrobi.language import pack
from mikrobi.language.text import folded, words
from mikrobi.tools.home.devices import Device, Kind, inflects, named, plain


class Way(Enum):
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class Heard:
    refused: bool
    """A "no", or something that is not for now."""
    astray: bool
    """The words are about another device, kind or room."""
    power: frozenset[Way]
    move: frozenset[Way]
    levels: frozenset[float]
    """Numbers that can be a level or a difference, in the unit of the device."""
    limit: Way | None
    """To the maximum or the minimum, if there is no number."""


# Numbers


@dataclass(frozen=True, slots=True)
class _Number:
    value: float
    to: bool = False
    """It has a case, as in "to twenty" or "by twenty", so it is no count of something else."""


_NUMBERS = {word: _Number(*found) for word, found in pack.numbers.spelled().items()}

type _Token = str | _Number


def _unit(token: _Token | None) -> Kind | None:
    if isinstance(token, str):
        for kind in (Kind.LIGHT, Kind.CLIMATE):
            unit, with_it = pack.devices.UNITS[kind]
            if inflects(token, unit) or token == with_it:
                return kind
    return None


def _number(word: str) -> _Token:
    """ "21_5" was "21,5"."""
    if word.replace("_", "", 1).isdecimal() and word[0] != "_" and word[-1] != "_":
        return _Number(float(word.replace("_", ".")))
    if half := pack.numbers.half(word):
        return half
    bare = plain(word)
    return bare if word in pack.numbers.NO_NUMBERS else _NUMBERS.get(bare, bare)


def _tokens(part: str) -> list[_Token]:
    """The words, with every number as one token, and a verb apart from its particle."""
    n = pack.numbers
    raw = [token for word in words(part) for token in _unglued(_number(word))]
    found: list[_Token] = []
    at = 0
    while at < len(raw):
        token, rest = raw[at], raw[at + 1 :]
        at += 1
        if token == n.HALF_OR_UP and _unit(rest[0] if rest else None):
            token = n.HALF
        if token == n.HALF and rest and _unit(rest[0]):
            token = _Number(0.5)
        elif isinstance(token, _Number):
            joined = rest[:1] == [n.AND]
            half = rest[joined] if len(rest) > joined else None
            after = rest[joined + 1] if len(rest) > joined + 1 else None
            if half in (n.HALF, n.HALF_TO, n.HALF_OR_UP_TO) or (
                half == n.HALF_OR_UP and _unit(after)
            ):
                token = _Number(token.value + 0.5, half in (n.HALF_TO, n.HALF_OR_UP_TO))
                at += joined + 1
            elif rest and isinstance(rest[0], str) and rest[0] in n.CASES:
                token = _Number(token.value, True)
                at += 1
        found.append(token)
    return found


def _unglued(token: _Token) -> tuple[_Token, ...]:
    if isinstance(token, str):
        for particle in pack.devices.PARTICLES:
            rest = token.removeprefix(particle)
            if rest != token and rest.startswith(pack.devices.VERBS):
                return particle, rest
    return (token,)


# Clauses


def _parts(text: str) -> list[list[_Token]]:
    """Between punctuation. A comma inside a number is none."""
    marked = ""
    for at, letter in enumerate(text):
        inside = text[at - 1 : at].isdecimal() and text[at + 1 : at + 2].isdecimal()
        if letter in ".,":
            marked += "_" if inside else "|"
        else:
            marked += "|" if letter in "!?;:…–—" else letter
    marked = marked.replace("%", f" {pack.numbers.PERCENT} ")
    marked = marked.replace("°C", "°").replace("°", f" {pack.numbers.DEGREES} ")
    return [_tokens(part) for part in marked.split("|")]


def _reasons_cut(part: list[_Token]) -> list[_Token]:
    """Without what comes after "because" and "so that ... not"."""
    for at, token in enumerate(part):
        if token in pack.devices.REASONS or tuple(part[at : at + 2]) == pack.grammar.SO_THAT_NOT:
            return part[:at]
    return part


def _clauses(parts: list[list[_Token]]) -> list[list[_Token]]:
    found: list[list[_Token]] = []
    for part in parts:
        found.append([])
        for token in part:
            if token in pack.devices.SPLITS:
                found.append([])
            else:
                found[-1].append(token)
    return [clause for clause in found if clause]


class _Clause:
    def __init__(self, tokens: list[_Token], known: tuple[Device, ...], kind: Kind) -> None:
        self.tokens = tokens
        self.said = [token for token in tokens if isinstance(token, str)]
        self.kind = kind
        self.names = frozenset(
            word
            for device in known
            for name in (device.name, *device.aliases)
            for word in plain(name).split()
        )
        self.thing = any(_general(word) for word in self.said) or bool(
            named(known, " ".join(self.said))
        )
        self.setting = self.has(pack.devices.SETTING)

    def has(self, stems: tuple[str, ...]) -> bool:
        return any(word.startswith(stems) for word in self.said)

    @property
    def switching(self) -> bool:
        return any(
            w.startswith(pack.devices.SWITCH)
            and not w.startswith(pack.devices.NO_SWITCH)
            and w not in pack.devices.TELLS
            for w in self.said
        )

    def _bare(self, after_switch: bool) -> bool:
        """A thing and a direction without a verb, or a direction alone after a request."""
        aside = pack.devices.FILL | pack.devices.ON | pack.devices.OFF
        rest = [w for w in self.tokens if w not in aside]
        about = all(
            isinstance(w, str) and (_general(w) or any(inflects(w, n) for n in self.names))
            for w in rest
        )
        return about if rest else after_switch

    def power(self, after_switch: bool) -> set[Way]:
        weak = pack.devices.PUT + (pack.devices.TAKE if self.kind is Kind.LIGHT else ())
        found = set()
        said = set(self.said)
        if self.switching or (self.thing and self.has(weak)) or self._bare(after_switch):
            found |= {Way.UP} if said & pack.devices.ON else set()
            found |= {Way.DOWN} if said & pack.devices.OFF else set()
        if self.has(pack.devices.KINDLE) or (self.thing and self.has(pack.devices.START)):
            found.add(Way.UP)
        if self.has(pack.devices.QUENCH) or (self.thing and self.has(pack.devices.STOP)):
            found.add(Way.DOWN)
        if (
            self.thing
            and pack.devices.SWITCH_ALONE in said
            and not said & (pack.devices.ON | pack.devices.OFF)
        ):
            found.add(Way.UP)
        if self.kind is Kind.LIGHT and pack.devices.LET_THERE_BE in said:
            found |= {Way.UP} if said & pack.devices.LIGHT else set()
            found |= {Way.DOWN} if pack.devices.DARKNESS in said else set()
        return found

    def move(self) -> set[Way]:
        about = self.thing or any(_unit(token) for token in self.tokens)
        found = set()
        for index, way in enumerate(Way):
            compared = (
                *pack.devices.COMPARED[self.kind][index],
                *pack.devices.HIGHER_OR_LOWER[index],
            )
            changed = pack.devices.CHANGED[self.kind][index]
            if (
                (self.has(compared) and (self.setting or about))
                or (bool(pack.devices.UP_OR_DOWN[index] & {*self.said})
                    and self.setting and about)
                or (self.has((pack.devices.MORE, pack.devices.LESS)[index]) and about)
                or (pack.devices.MORE_OR_LESS[index] in self.said and self.thing)
                or (bool(changed) and self.has(changed)
                    and (self.thing or pack.devices.WARM_UP in self.said))
                or (
                    self.kind is Kind.CLIMATE
                    and self.has(pack.devices.HEAT)
                    and pack.devices.HEAT_MORE_OR_LESS[index] in self.said
                )
            ):  # fmt: skip
                found.add(way)
        return found

    def levels(self) -> set[float]:
        """For so many minutes and so many lamps are none."""
        found = set()
        for at, token in enumerate(self.tokens):
            if not isinstance(token, _Number):
                continue
            following = self.tokens[at + 1] if at + 1 < len(self.tokens) else None
            unit = _unit(following)
            level = token.to or following is None
            if isinstance(following, str):
                level = (
                    level
                    or following in pack.devices.FILL
                    or following.startswith(pack.devices.SETTING)
                )
            if token.value == 1 and not unit:
                continue  # An article.
            if unit is self.kind or (not unit and level and (self.thing or self.setting)):
                found.add(token.value)
        return found

    def limit(self) -> set[Way]:
        if not (self.thing or self.setting):
            return set()
        full = any(
            first == pack.devices.FULL and second.startswith(pack.devices.BRIGHTNESS)
            for first, second in zip(self.said, self.said[1:], strict=False)
        )
        found = {Way.UP} if full or self.has(pack.devices.MOST) else set()
        return found | ({Way.DOWN} if self.has(pack.devices.LEAST) else set())


def _general(word: str, kind: Kind | None = None) -> bool:
    return any(
        inflects(word, stem)
        for of, stems in pack.devices.THINGS.items()
        if kind in (None, of)
        for stem in stems
    )


def _astray(
    said: list[str], known: tuple[Device, ...], changeable: tuple[Device, ...], device: Device
) -> bool:
    meant = named(changeable, " ".join(said))
    if len(meant) == 1 and meant[0] is not device:
        return True
    other = Kind.CLIMATE if device.kind is Kind.LIGHT else Kind.LIGHT
    if device not in meant and not any(_general(word, device.kind) for word in said):
        if any(_general(word, other) or word.startswith(pack.devices.OTHERS) for word in said):
            return True
    rooms = [room for room in pack.devices.ROOMS if any(word.startswith(room) for word in said)]
    # One thermostat may well heat a room that its name does not tell.
    near = (device,) if device.kind is Kind.LIGHT else known
    return any(not any(_is_in(one, room) for one in near) for room in rooms)


def _is_in(device: Device, room: str) -> bool:
    names = (device.name, device.area, *device.aliases)
    return any(word.startswith(room) for name in names for word in plain(name).split())


def understand(text: str, known: tuple[Device, ...], device: Device) -> Heard:
    """Pre: `device` is one of `known` and no sensor. A sensor is no answer to "which one"."""
    parts = _parts(text)
    everything = {token for part in parts for token in part}
    parts = [_reasons_cut(part) for part in parts]
    changeable = tuple(one for one in known if one.kind is not Kind.SENSOR)
    clauses = [_Clause(tokens, changeable, device.kind) for tokens in _clauses(parts)]
    said = [token for part in parts for token in part if isinstance(token, str)]
    power: set[Way] = set()
    for at, clause in enumerate(clauses):
        power |= clause.power(any(before.switching for before in clauses[:at]))
    levels = _all(clauses, _Clause.levels)
    limits = _all(clauses, _Clause.limit)
    return Heard(
        refused=bool(everything & pack.devices.NEVER_MIND or set(said) & pack.devices.NOT_NOW),
        astray=_astray(said, known, changeable, device),
        power=frozenset(power),
        move=frozenset(_all(clauses, _Clause.move)),
        levels=frozenset(levels),
        limit=limits.pop() if len(limits) == 1 and not levels else None,
    )


def _all[T](clauses: list[_Clause], of: Callable[[_Clause], set[T]]) -> set[T]:
    return {found for clause in clauses for found in of(clause)}


# A plain answer


def verdict(text: str) -> bool | None:
    """A plain yes or no to a question of ours. Anything else is a new request."""
    d = pack.devices
    said = frozenset(folded(text)) - d.POLITE
    if said & d.DECLINED:
        return False if said <= d.DECLINED | d.BESIDE_NO else None
    return True if said & d.AGREED and said <= d.AGREED | d.BESIDE_YES else None
