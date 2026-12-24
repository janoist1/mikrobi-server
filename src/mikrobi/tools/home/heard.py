"""What the heard words ask of a device. The model proposes, and this has to agree.

Whole words and simple rules. Whatever they do not know is no request, and then the robot asks.
Accents do not count, because recognizers are not consistent about them. Only "fél" and "fel" are
told apart where that is possible.
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from mikrobi.media.endpoint.hungarian import words
from mikrobi.tools.home.devices import Device, Kind, folded, inflects, named
from mikrobi.tools.home.speech import numeral


class Way(Enum):
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class Heard:
    refused: bool
    """A "nem", or something that is not for now."""
    astray: bool
    """The words are about another device, kind or room."""
    power: frozenset[Way]
    move: frozenset[Way]
    levels: frozenset[float]
    """Numbers that can be a level or a difference, in the unit of the device."""
    limit: Way | None
    """ "maximumra" or "minimumra", if there is no number."""


def _set(text: str) -> frozenset[str]:
    return frozenset(folded(text).split())


_ALWAYS_NOT = _set("mégse mégsem")
_NOT = _ALWAYS_NOT | _set(
    "ne nem se sem nehogy volt ha amikor mikor múlva majd később holnap miután mielőtt"
)
_SPLIT = _set("de és aztán utána hanem")
_FILL = _set("a az vagyis inkább na jó kérlek légyszi lécci mikrobi robi robot most is")

_UP, _DOWN = _set("fel föl be"), _set("le ki")
_PARTICLES = ("fel", "fol", "le", "be", "ki", "el", "meg")
_KINDLE, _QUENCH = ("gyujts", "gyujtan", "gyujthat"), ("olts", "oltan", "olthat")
_SWITCH = ("kapcs", *_KINDLE, *_QUENCH)
# Told and not asked: "felkapcsolta", "le van kapcsolva", "a nyuszi felkapcsolja".
_NO_SWITCH = ("kapcsolt", "kapcsolv", "kapcsolom", "kapcsolok", "kapcsolodn", "kapcsolodi")
_TELLS = _set("kapcsolja kapcsolják kapcsoló")
_START, _STOP = ("indits", "inditan"), ("zard", "zarj", "zarn")
_PUT = ("allits", "allitan", "allithat", "csinal", "nyomd", "nyomj")
_TAKE = ("vedd", "venn", "vegyel", "veszed")
_MORE = ("emeld", "emelj", "emeln", "novelj", "noveld", "noveln")
_LESS = ("csokkents", "csokkenten")
_SETTING = (
    *_PUT, *_TAKE, *_MORE, *_LESS, "teker", "csavar", "huzd", "tedd", "legyen", "lehetne", "kerek",
    "kernek", "szeretnek",
)  # fmt: skip
_VERBS = (*_SWITCH, *_START, *_STOP, *_SETTING)

_THINGS = {
    Kind.LIGHT: ("villany", "lampa", "feny", "fenyero", "vilagitas"),
    Kind.CLIMATE: ("futes", "termosztat", "radiator", "homerseklet"),
}
# What people ask to be switched or turned as well. A device with such a name counts as named.
_OTHERS = (
    "teve", "tv", "televizio", "radio", "hang", "zene", "ebreszto", "idozito", "telefon", "tablet",
    "szamitogep", "ventilator", "klima", "redony", "magad", "mese",
)  # fmt: skip
_UNITS = {Kind.LIGHT: "szazalek", Kind.CLIMATE: "fok"}
_COMPARED = {
    Kind.LIGHT: (("vilagosabb", "fenyesebb"), ("sotetebb", "halvanyabb")),
    Kind.CLIMATE: (("melegebb",), ("hidegebb", "huvosebb")),
}
_EITHER = (
    ("feljebb", "foljebb", "magasabb", "erosebb"),
    ("lejjebb", "lejebb", "alacsonyabb", "gyengebb"),
)
_CHANGED = {  # Verbs that are about one kind only.
    Kind.LIGHT: (("erosits", "vilagosits"), ("tompits", "gyengits", "halvanyits")),
    Kind.CLIMATE: (("melegits",), ()),
}
_ROOMS = (
    "konyha", "nappali", "haloszoba", "gyerekszoba", "furdo", "eloszoba", "folyoso", "vece", "pince",
    "padlas", "garazs", "terasz", "erkely", "emelet", "foldszint", "kamra", "dolgozoszoba",
    "etkezo",
)  # fmt: skip

# Numbers


@dataclass(frozen=True, slots=True)
class _Number:
    value: float
    to: bool = False
    """ "húszra" or "hússzal", so it is no count of something else."""


_HALF, _HALF_TO = "½", "½ra"
_CASES = _set("ra re on en an nál nél val vel cal zal zel tel nel szal")


def _spelled() -> dict[str, _Number]:
    found = {"masfel": _Number(1.5), "masfelre": _Number(1.5, True), "husszal": _Number(20, True)}
    for number in range(101):
        form = folded(numeral(number))
        for one in (form, f"{form}to") if form.endswith("ket") else (form,):
            found[one] = _Number(number)
            if number != 1:  # "egyre" and "egyen" are other words.
                found |= {one + case: _Number(number, True) for case in _CASES}
    return found


_NUMBERS = _spelled()
_NO_NUMBER = frozenset({"hát", "őt"})

type _Token = str | _Number


def _unit(token: _Token | None) -> Kind | None:
    if isinstance(token, str):
        for kind, unit in _UNITS.items():
            if inflects(token, unit) or token == f"{unit}kal":
                return kind
    return None


def _number(word: str) -> _Token:
    """ "21_5" was "21,5"."""
    if word.replace("_", "", 1).isdecimal() and word[0] != "_" and word[-1] != "_":
        return _Number(float(word.replace("_", ".")))
    if word.startswith("fél") and folded(word) in ("fel", "felre", "felen"):
        return _HALF if word == "fél" else _HALF_TO
    plain = folded(word)
    return plain if word in _NO_NUMBER else _NUMBERS.get(plain, plain)


def _tokens(part: str) -> list[_Token]:
    """The words, with every number as one token and "felkapcsolnád" as two."""
    raw = [token for word in words(part) for token in _unglued(_number(word))]
    found: list[_Token] = []
    at = 0
    while at < len(raw):
        token, rest = raw[at], raw[at + 1 :]
        at += 1
        if token == "fel" and _unit(rest[0] if rest else None):
            token = _HALF
        if token == _HALF and rest and _unit(rest[0]):
            token = _Number(0.5)
        elif isinstance(token, _Number):
            joined = rest[:1] == ["es"]
            half = rest[joined] if len(rest) > joined else None
            after = rest[joined + 1] if len(rest) > joined + 1 else None
            if half in (_HALF, _HALF_TO, "felre") or (half == "fel" and _unit(after)):
                token = _Number(token.value + 0.5, half in (_HALF_TO, "felre"))
                at += joined + 1
            elif rest and isinstance(rest[0], str) and rest[0] in _CASES:
                token = _Number(token.value, True)
                at += 1
        found.append(token)
    return found


def _unglued(token: _Token) -> tuple[_Token, ...]:
    if isinstance(token, str):
        for particle in _PARTICLES:
            rest = token.removeprefix(particle)
            if rest != token and rest.startswith(_VERBS):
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
    marked = marked.replace("%", " százalék ").replace("°C", " fok ").replace("°", " fok ")
    return [_tokens(part) for part in marked.split("|")]


def _reasons_cut(part: list[_Token]) -> list[_Token]:
    """Without "mert nem látok ki" and "hogy ne legyen sötét"."""
    for at, token in enumerate(part):
        if token in ("mert", "nehogy") or (token == "hogy" and part[at + 1 : at + 2] == ["ne"]):
            return part[:at]
    return part


def _clauses(parts: list[list[_Token]]) -> list[list[_Token]]:
    found: list[list[_Token]] = []
    for part in parts:
        found.append([])
        for token in part:
            if token in _SPLIT:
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
            for word in folded(name).split()
        )
        self.thing = any(_general(word) for word in self.said) or bool(
            named(known, " ".join(self.said))
        )
        self.setting = self.has(_SETTING)

    def has(self, stems: tuple[str, ...]) -> bool:
        return any(word.startswith(stems) for word in self.said)

    @property
    def switching(self) -> bool:
        return any(
            w.startswith(_SWITCH) and not w.startswith(_NO_SWITCH) and w not in _TELLS
            for w in self.said
        )

    def _bare(self, after_switch: bool) -> bool:
        """ "lámpát le", or "vagyis le" after a request."""
        rest = [w for w in self.tokens if w not in _FILL | _UP | _DOWN]
        about = all(
            isinstance(w, str) and (_general(w) or any(inflects(w, n) for n in self.names))
            for w in rest
        )
        return about if rest else after_switch

    def power(self, after_switch: bool) -> set[Way]:
        weak = (*_PUT, *_TAKE) if self.kind is Kind.LIGHT else _PUT
        found = set()
        said = set(self.said)
        if self.switching or (self.thing and self.has(weak)) or self._bare(after_switch):
            found |= {Way.UP} if said & _UP else set()
            found |= {Way.DOWN} if said & _DOWN else set()
        if self.has(_KINDLE) or (self.thing and self.has(_START)):
            found.add(Way.UP)
        if self.has(_QUENCH) or (self.thing and self.has(_STOP)):
            found.add(Way.DOWN)
        if self.thing and "kapcsolj" in said and not said & (_UP | _DOWN):
            found.add(Way.UP)
        if self.kind is Kind.LIGHT and "legyen" in said:
            found |= {Way.UP} if said & {"vilagos", "vilagossag", "feny"} else set()
            found |= {Way.DOWN} if "sotet" in said else set()
        return found

    def move(self) -> set[Way]:
        about = self.thing or any(_unit(token) for token in self.tokens)
        found = set()
        for index, way in enumerate(Way):
            compared = (*_COMPARED[self.kind][index], *_EITHER[index])
            changed = _CHANGED[self.kind][index]
            if (
                (self.has(compared) and (self.setting or about))
                or (bool({"fel", "fol"} & {*self.said} if way is Way.UP else {"le"} & {*self.said})
                    and self.setting and about)
                or (self.has((_MORE, _LESS)[index]) and about)
                or (("tobb", "kevesebb")[index] in self.said and self.thing)
                or (bool(changed) and self.has(changed) and (self.thing or "melegits" in self.said))
                or (
                    self.kind is Kind.CLIMATE
                    and self.has(("futs",))
                    and ("jobban", "kevesbe")[index] in self.said
                )
            ):  # fmt: skip
                found.add(way)
        return found

    def levels(self) -> set[float]:
        """ "húsz percig" and "két lámpát" have none."""
        found = set()
        for at, token in enumerate(self.tokens):
            if not isinstance(token, _Number):
                continue
            following = self.tokens[at + 1] if at + 1 < len(self.tokens) else None
            unit = _unit(following)
            level = token.to or following is None
            if isinstance(following, str):
                level = level or following in _FILL or following.startswith(_SETTING)
            if token.value == 1 and not unit:
                continue  # An article.
            if unit is self.kind or (not unit and level and (self.thing or self.setting)):
                found.add(token.value)
        return found

    def limit(self) -> set[Way]:
        if not (self.thing or self.setting):
            return set()
        full = any(
            first == "teljes" and second.startswith("fenyer")
            for first, second in zip(self.said, self.said[1:], strict=False)
        )
        found = {Way.UP} if full or self.has(("maximum", "maximalis")) else set()
        return found | ({Way.DOWN} if self.has(("minimum", "minimalis")) else set())


def _general(word: str, kind: Kind | None = None) -> bool:
    return any(
        inflects(word, stem)
        for of, stems in _THINGS.items()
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
        if any(_general(word, other) or word.startswith(_OTHERS) for word in said):
            return True
    rooms = [room for room in _ROOMS if any(word.startswith(room) for word in said)]
    # One thermostat may well heat a room that its name does not tell.
    near = (device,) if device.kind is Kind.LIGHT else known
    return any(not any(_is_in(one, room) for one in near) for room in rooms)


def _is_in(device: Device, room: str) -> bool:
    names = (device.name, device.area, *device.aliases)
    return any(word.startswith(room) for name in names for word in folded(name).split())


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
        refused=bool(everything & _ALWAYS_NOT or set(said) & _NOT),
        astray=_astray(said, known, changeable, device),
        power=frozenset(power),
        move=frozenset(_all(clauses, _Clause.move)),
        levels=frozenset(levels),
        limit=limits.pop() if len(limits) == 1 and not levels else None,
    )


def _all[T](clauses: list[_Clause], of: Callable[[_Clause], set[T]]) -> set[T]:
    return {found for clause in clauses for found in of(clause)}


# A plain answer

_POLITE = _set(
    "köszi köszönöm kösz kérlek légyszi légyszíves légy szíves lécci hát na akkor mikrobi robi "
    "robika robot"
)
_YES = _set("igen ja aha ühüm persze jó oké ok rendben naná kérem hogyne szeretném")
_WITH_YES = _set("hogy legyen")
_NO = _set("nem ne mégse mégsem hagyd dehogy dehogyis")
_WITH_NO = _set("kell így inkább most persze hogy jó kérem szeretném")


def verdict(text: str) -> bool | None:
    """A plain yes or no to a question of ours. Anything else is a new request."""
    said = _set(text) - _POLITE
    if said & _NO:
        return False if said <= _NO | _WITH_NO else None
    return True if said & _YES and said <= _YES | _WITH_YES else None
