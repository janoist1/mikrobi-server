"""The spoken orders about the volume and the questions about the battery."""

from dataclasses import dataclass

from mikrobi.dialogue.phrases import (
    ADDRESSES,
    POLITE,
    Words,
    clauses,
    folded,
    phrases,
    without,
)
from mikrobi.tools.home.speech import numeral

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


def _set(text: str) -> frozenset[str]:
    return frozenset(folded(text))


def _with(form: str) -> str:
    """The stem of "with it": "hússz(al)", "néggy(el)", "ötvenn(el)", "kettőv(el)"."""
    if form[-1] in "aeiou":
        return form + "v"
    return form[:-1] + form[-2:] if form.endswith(("sz", "gy")) else form + form[-1]


def _numbers() -> tuple[dict[str, int], dict[str, int]]:
    """ "húsz", "húszra" and "húszon" are levels, "hússzal" is a step.

    Not 1 and 6: without accents they are "egy kicsit" and "hát".
    """
    levels: dict[str, int] = {}
    steps: dict[str, int] = {}
    for number in (*range(2, 6), *range(7, 101)):
        (form,) = folded(numeral(number))
        for one in (form, f"{form}to") if form.endswith("ket") else (form,):
            levels |= {one + case: number for case in ("", "ra", "re", "on", "en", "os", "es")}
            steps |= {_with(one) + case: number for case in ("al", "el")}
    return levels, steps


_LEVELS, _STEPS = _numbers()
_TO = _set("ra re on en os es as ös")  # "20%-ra" comes as "20 ra".
_BY = _set("szal zal zel tel nel nal cal val vel mal mel gyel tal")

# Taken out first.
_SAID = phrases(
    "nem hallom", "nem hallak", "nem hallunk", "nem hallani", "nem jól hallom", "alig hallom",
    "alig hallak", "nem értem", "meg tudod mondani", "meg tudnád mondani", "mondd meg",
    "mondd el", "megmondanád", "megmondod", "ha lehet", "légy szíves", "legyél szíves",
    "légyszíves", "jó lenne ha", "szeretném ha", "azt szeretném ha", "nem lehetne", "nem tudnál",
)  # fmt: skip
_AROUND = frozenset(word for phrase in POLITE | ADDRESSES for word in phrase) | _set(
    "a az egy és de na jó jól most már hát csak szia sziasztok helló hallod szépen inkább még is "
    "megint újra ismét nekem nekünk hozzám azért azt így mert"
)
_SMALL = _set("kicsit kicsikét picit picikét valamivel kissé kicsivel")
_LARGE = _set("sokkal jóval nagyon")
_DO = _set(
    "beszélj beszéljél beszélnél beszélni mesélj meséljél meséld mesélnél mesélni mondd mondjad "
    "mondjál mondanád mondani folytasd folytathatod tovább szólj szóljál tudnál tudsz tudod "
    "lehet lehetne lehetnél lennél lenne legyen legyél vedd vegyed vennéd venni vegyél tekerd "
    "állítsd állítsad állítanád állítani tedd tegyed rakd csináld húzd told kapcsold kapcsolj "
    "válts kérek kérem kérnék szeretnék adj magad magadat magadon"
)
_BE = _set("legyen legyél lehetne lehetnél lennél lenne kérek kérnék szeretnék")

_VOLUME = _set(
    "hangerő hangerőt hangerőd hangerődet hangereje hangerejét hangerőn hangerővel hangerőre "
    "hangerődön hangosság hangosságot hangosságod hangosságodat"
)
_VOICE = _set("hang hangot hangod hangodat")  # "Vedd fel a hangot" records it.
_LOUDER = _set("hangosabban hangosabbra hangosíts hangosítsd hangosítsál hangosítanál hangosítani")
_SOFTER = _set("halkabban halkabbra halkíts halkítsd halkítsál halkítanál halkítani")
# These two may also be an answer or a remark, so they need a verb, a degree or the volume.
_LOUD, _SOFT = _set("hangosabb"), _set("halkabb")
_UP = _set(
    "feljebb följebb nagyobb nagyobbra magasabb magasabbra több növeld növeljed emeld erősebb"
)
_DOWN = _set(
    "le lejjebb lejebb kisebb kisebbre alacsonyabb alacsonyabbra kevesebb csökkentsd csökkentsed "
    "csökkents mérsékeld gyengébb"
)
_FULL = _set("fel föl")
_MOST = _set("leghangosabban leghangosabbra")
_LEAST = _set("leghalkabban leghalkabbra")
_TOP = _set("maximális maximum maximumra maximálisra maximumon max teljes leghangosabb legnagyobb")
_TOP |= _set("legnagyobbra")
_BOTTOM = _set("minimális minimum minimumra minimálisra minimumon leghalkabb legkisebb legkisebbre")
_MIDDLE = _set("közepes közepesre középre")
_HALF = _set("fele felére feleakkora feleakkorára felezd")
_PERCENT = _set("százalék százalékra százalékon százalékos százalékosra")
_PERCENTS = _set("százalékkal százalékot")
_AS = _set("lehető akkora")

_COMPLAINTS = {
    **dict.fromkeys(phrases("túl hangos vagy", "túl hangosan beszélsz", "ne kiabálj"), -STEP),
    **dict.fromkeys(phrases("túl halk vagy", "túl halkan beszélsz"), STEP),
}

_HOW_MUCH = _set("hány mennyi mekkora milyen százalék százalékon százalékos százaléka")
_ASK = _HOW_MUCH | _set("mennyire hogy hogyan áll állsz vagy van")
_LEVEL_ASK = _HOW_MUCH | _set("van most áll beszélsz")
_BATTERY = _set(
    "akku akkud akkuja akkudon akkudban akkuban akkumulátor akkumulátorod akkumulátorodban "
    "akkumulátorodon akksi akksid töltöttség töltöttséged töltöttségi szinted elem elemed"
)
_BATTERY_ASK = _ASK | _set("benned nálad sok tele fel fogy fogyóban merül lemerült lemerülőben")
# Without the battery itself.
_STATES = phrases(
    "fel vagy töltve", "fel vagy-e töltve", "mennyire vagy feltöltve", "mennyire vagy töltve",
    "mennyire vagy lemerülve", "le vagy merülve", "le vagy-e merülve", "merülsz", "lemerültél",
    "lemerülsz", "mennyi töltés van benned", "mennyi töltésed van", "hány százalékon vagy",
    "hány százalékon állsz", "hány százalékra vagy feltöltve", "töltődsz", "töltőn vagy",
    "kell tölteni", "kell téged tölteni", "fel kell tölteni", "fel kell téged tölteni",
)  # fmt: skip


def _measure(spoken: Words) -> tuple[Words, int | None, int | None] | None:
    """The other words, a level, and a step. None if there is more than one number."""
    left: list[str] = []
    levels: list[int] = []
    steps: list[int] = []
    for at, word in enumerate(spoken):
        before = spoken[at - 1] if at else ""
        if word.isdecimal():
            following = spoken[at + 1] if at + 1 < len(spoken) else ""
            (steps if following in _BY else levels).append(min(int(word[:4]), LOUDEST))
        elif before.isdecimal() and word in _TO | _BY:
            pass
        elif word in _LEVELS:
            levels.append(_LEVELS[word])
        elif word in _STEPS:
            steps.append(_STEPS[word])
        else:
            left.append(word)
    if len(levels) + len(steps) > 1:
        return None
    if levels and _PERCENTS & set(left):  # "húsz százalékkal"
        levels, steps = [], levels
    return tuple(left), next(iter(levels), None), next(iter(steps), None)


def _volume(spoken: Words) -> Volume | None:
    if spoken in _COMPLAINTS:
        return Volume(by=_COMPLAINTS[spoken])
    if (measured := _measure(spoken)) is None:
        return None
    left, level, step = measured
    said = set(left) - _AROUND
    degrees, about, voice = said & (_SMALL | _LARGE), said & _VOLUME, said & _VOICE
    firm = bool(about or degrees or said & _BE)
    up, down = bool(said & _LOUDER), bool(said & _SOFTER)
    itself = up or down or bool(about)  # It is about the volume, whatever else is said.
    known = _DO | _SMALL | _LARGE | _VOLUME | _VOICE | _LOUDER | _SOFTER
    if firm or itself:
        up, down = up or bool(said & _LOUD), down or bool(said & _SOFT)
        known |= _LOUD | _SOFT
        itself = itself or up or down
    if itself or voice:
        up, down = up or bool(said & _UP), down or bool(said & _DOWN)
        known |= _UP | _DOWN | _PERCENT | _PERCENTS
    if itself:
        up = up or bool(about and said & _FULL)
        known |= _FULL | _TOP | _BOTTOM | _MIDDLE | _HALF | _AS
    known |= _MOST | _LEAST | _AS
    if not said <= known or up and down:
        return None
    if not (itself or up or down) and (level is not None or step):
        return None  # A bare "húsz" may answer anything.
    ends = [
        to
        for words, to in (
            (_MOST | _TOP, LOUDEST), (_LEAST | _BOTTOM, SOFTEST), (_MIDDLE, 50),
        )
        if said & words
    ]  # fmt: skip
    if level is not None:
        ends.append(level)
    if said & _HALF:
        return None if ends or up or step else Volume(half=True)
    if ends:
        return Volume(to=ends[0]) if len(ends) == 1 and step is None else None
    if not (up or down):
        return None
    size = step or (SMALL if degrees & _SMALL else LARGE if degrees else STEP)
    return Volume(by=size if up else -size)


def _asks(spoken: Words) -> Request | None:
    if spoken in _STATES:
        return Battery()
    said = set(spoken) - _AROUND
    if said & _BATTERY and said & _BATTERY_ASK and said <= _BATTERY | _BATTERY_ASK:
        return Battery()
    if said & _VOLUME and said & _HOW_MUCH and said <= _VOLUME | _LEVEL_ASK:
        return Level()
    return None


def find(text: str) -> Request | None:
    """The one thing that `text` asks of the robot itself, with nothing else beside it."""
    parts = clauses(text)
    for whole in (parts, [folded(text)]):  # A comma may also stand inside of it.
        asked: list[Request] = []
        for part in whole:
            spoken = without(part, _SAID)
            # The words of a state or a complaint are looked up as they are said.
            bare = tuple(word for word in spoken if word not in _AROUND)
            exact = next((s for s in (*_COMPLAINTS, *_STATES) if _core(s) == bare), spoken)
            if (one := _volume(exact) or _asks(exact)) is not None:
                asked.append(one)
            elif bare:
                break
        else:
            if len(asked) == 1:
                return asked[0]
    return None


def _core(phrase: Words) -> Words:
    return tuple(word for word in phrase if word not in _AROUND)


HAND_VOLUME = "Ezt a gombbal tudod. Tartsd nyomva, és változik a hangerőm."
HAND_BATTERY = "Ezt a képernyőn látod. Nyomd meg a gombot, és fent megjelenik az akkum."
FAILED = "Most nem sikerült átállítanom a hangerőmet."
SILENT = "Most nem tudom megnézni."
UNMEASURED = "Ezt még nem mértem meg. Kérdezd meg egy kicsit később!"
TOP, BOTTOM = "Ennél hangosabb nem tudok lenni.", "Ennél halkabb nem tudok lenni."


def _percent(level: int) -> str:
    words = numeral(level)
    return ("nulla" if level == 0 else words) + " százalék"


def changed(level: int) -> str:
    return f"Rendben, {_percent(level)}."


def same(level: int) -> str:
    """Nothing was left to change."""
    if level >= LOUDEST:
        return TOP
    return BOTTOM if level <= SOFTEST else f"Már most is {_percent(level)}."


def loudness(level: int) -> str:
    return f"A hangerőm {_percent(level)}."


def charge(percent: int, charging: bool) -> str:
    cable = ", és a töltőn vagyok" if charging else ""
    return f"Az akkum {_percent(percent)}on áll{cable}."
