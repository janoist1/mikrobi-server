"""The devices that one household allows. Nothing outside this list has a name here."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from unicodedata import normalize

from mikrobi.identity.principals import Redacted
from mikrobi.media.endpoint.hungarian import words

MAX_DEVICES = 24
MAX_NAME = 40
_ACCENTS = str.maketrans("áéíóöőúüű", "aeiooouuu")
# What Hungarian adds to a noun, without accents: "lámpát", "lámpában", "lámpám", "lámpákat".
_ENDINGS = frozenset(
    " t et at ot ba be ban ben bol ra re on en n rol nal nel tol hoz hez val vel nak nek ig ert k ek "
    "ak ok ket kat m em am om met mat emet amat omat d det dat ja je jat jet nk nkat nket".split(
        " "
    )
)
_ENTITY = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def folded(text: str) -> str:
    """Words without case, accents and punctuation."""
    return " ".join(words(normalize("NFC", text).lower().translate(_ACCENTS)))


class Kind(StrEnum):
    """The domains of Home Assistant that exist here. A lock or a cover never does."""

    LIGHT = "light"
    CLIMATE = "climate"
    SENSOR = "sensor"

    @property
    def bounds(self) -> tuple[float, float]:
        """Percent, or degrees Celsius. A configuration can only narrow them."""
        return (10, 30) if self is Kind.CLIMATE else (1, 100)

    @property
    def tolerance(self) -> float:
        """A light stores 0 to 255 and not percent."""
        return 0.1 if self is Kind.CLIMATE else 1

    @property
    def move(self) -> float:
        """How far "a bit more" goes."""
        return 0.5 if self is Kind.CLIMATE else 20


@dataclass(frozen=True, slots=True, repr=False)
class Device(Redacted):
    name: str
    kind: Kind
    entity: str
    area: str
    aliases: tuple[str, ...]
    low: float
    high: float


class DevicesError(ValueError):
    """A fixed word. It never quotes."""


def is_entity(text: str, domain: str) -> bool:
    found, _, rest = text.partition(".")
    return found == domain and rest != "" and _ENTITY.issuperset(rest)


def _name(value: object) -> str:
    if type(value) is not str or not value.isprintable() or not folded(value):
        raise DevicesError("NAME")
    name = normalize("NFC", " ".join(value.split()))
    # It is spoken, and its last letter is inflected.
    if len(name) > MAX_NAME or not name[-1].isalnum():
        raise DevicesError("NAME")
    return name


def _limit(value: object) -> float:
    if type(value) not in (int, float) or not isinstance(value, int | float):
        raise DevicesError("LIMITS")
    return value


def _device(raw: object) -> Device:
    if not isinstance(raw, Mapping):
        raise DevicesError("DEVICES")
    if raw.keys() - {"name", "kind", "entity", "area", "aliases", "min", "max"}:
        raise DevicesError("FIELDS")
    kind, entity, aliases = raw.get("kind"), raw.get("entity"), raw.get("aliases", [])
    if type(kind) is not str or kind not in {*Kind}:
        raise DevicesError("KIND")
    if type(entity) is not str or not isinstance(aliases, list):
        raise DevicesError("ENTITY" if type(entity) is not str else "NAME")
    if not is_entity(entity, kind):
        raise DevicesError("ENTITY")
    found = Kind(kind)
    least, most = found.bounds
    low, high = _limit(raw.get("min", least)), _limit(raw.get("max", most))
    if not least <= low <= high <= most or (found is Kind.SENSOR and {"min", "max"} & raw.keys()):
        raise DevicesError("LIMITS")
    area = _name(raw["area"]) if "area" in raw else ""
    names = tuple(_name(alias) for alias in aliases)
    return Device(_name(raw.get("name")), found, entity, area, names, low, high)


def devices(raw: object) -> tuple[Device, ...]:
    """The `devices` of one household. One wrong entry refuses them all."""
    if not isinstance(raw, list) or not 0 < len(raw) <= MAX_DEVICES:
        raise DevicesError("DEVICES")
    found = tuple(_device(entry) for entry in raw)
    names = [folded(name) for device in found for name in (device.name, *device.aliases)]
    if len(set(names)) != len(names):
        raise DevicesError("AMBIGUOUS")
    return found


def find(known: tuple[Device, ...], name: str) -> Device | None:
    key = folded(name)
    for device in known:
        if key in map(folded, (device.name, *device.aliases)):
            return device
    return None


def inflects(word: str, stem: str) -> bool:
    return word.startswith(stem) and word[len(stem) :] in _ENDINGS


def named(known: tuple[Device, ...], heard: str) -> tuple[Device, ...]:
    """Every device that the words name. "konyhai lámpa" names no device "lámpa" beside it."""
    spoken = folded(heard).split()
    found: list[tuple[int, int, Device]] = []
    for device in known:
        for name in (device.name, *device.aliases):
            *before, last = folded(name).split()
            for start in range(len(spoken) - len(before)):
                end = start + len(before)
                if spoken[start:end] == before and inflects(spoken[end], last):
                    found.append((start, end, device))
    return tuple(
        device
        for device in known
        if any(
            of is device
            and not any(a <= start and end <= b and b - a > end - start for a, b, _ in found)
            for start, end, of in found
        )
    )
