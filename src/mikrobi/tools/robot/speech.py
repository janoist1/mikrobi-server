"""The spoken orders about the volume and the questions about the battery."""

from dataclasses import dataclass

from mikrobi.dialogue.phrases import (
    ADDRESSES,
    NOT,
    POLITE,
    Words,
    clauses,
    folded,
    phrases,
    without,
)
from mikrobi.dialogue.story.tale import only_telling
from mikrobi.dialogue.turn.again import AGAIN, ASKS, BESIDE, asks_again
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
    for number in (0, *range(2, 6), *range(7, 101)):
        (form,) = folded(numeral(number))
        for one in (form, f"{form}to") if form.endswith("ket") else (form,):
            levels |= {one + case: number for case in ("", "ra", "re", "on", "en", "os", "es")}
            if number:
                steps |= {_with(one) + case: number for case in ("al", "el")}
    return levels, steps


_LEVELS, _STEPS = _numbers()
_TO = _set("ra re on en os es as ös")  # "20%-ra" comes as "20 ra".
_BY = _set("kal szal zal zel tel nel nal cal val vel mal mel gyel tal")

# Taken out first.
_SAID = phrases(
    "nem hallom", "nem hallak", "nem hallunk", "nem hallani", "nem jól hallom", "alig hallom",
    "alig hallak", "nem értem", "meg tudod mondani", "meg tudnád mondani", "mondd meg",
    "mondd el", "megmondanád", "megmondod", "ha lehet", "légy szíves", "legyél szíves",
    "légyszíves", "jó lenne ha", "szeretném ha", "azt szeretném ha", "nem lehetne", "nem tudnál",
) | ASKS  # fmt: skip
_AROUND = frozenset(word for phrase in POLITE | ADDRESSES for word in phrase) | _set(
    "a az egy és de na jó jól most már hát csak szia sziasztok helló hallod szépen inkább még is "
    "megint újra ismét nekem nekünk hozzám azért azt így mert"
)
_SMALL = _set("kicsit kicsikét picit picikét valamivel kissé kicsivel")
_LARGE = _set("sokkal jóval nagyon")
_DO = _set(
    "beszélj beszéljél beszélnél beszélni mesélj meséljél meséld mesélnél mesélni mondd mondjad "
    "mondjál mondanád mondani ismételd egyszer mégegyszer szólj szóljál tudnál tudnád tudsz tudod "
    "lenni légy lehet lehetne lehetnél lennél lenne legyen legyél vedd vegyed vennéd venni vegyél tekerd "
    "állítsd állítsad állítanád állítani tedd tegyed rakd csináld húzd told kapcsold kapcsolj "
    "válts kérek kérem kérnék szeretnék adj magad magadat magadon"
)
_BE = _set("legyen legyél légy lenni lehetne lehetnél lennél lenne kérek kérnék szeretnék")
_CAN = _set("tudnál tudnád tudsz tudod lehet lehetne lehetnél")  # "Szeretnék" is about oneself.
# "Halkabban beszélni nehéz" asks for nothing, so these need one of the words above.
_INFINITIVES = _set("beszélni mesélni mondani venni állítani lenni hangosítani halkítani")
_GO_ON = _set("folytasd folytassad folytassuk folytathatod folytatnád tovább")
_TALE = _set("mesét meséd mesédet történetet sztorit")  # Only beside one of these.
# With these somebody asks for something else after a reason.
_ORDERS = _set(
    "kapcsold kapcsolj kapcsoljad oltsd gyújtsd állítsd állíts vedd vegyél tedd tegyél húzd nyisd "
    "zárd csukd indítsd tekerd fűts hűts mesélj meséld mondd mondj mondjad mondjál beszélj szólj "
    "folytasd folytassuk ismételd olvass olvasd énekelj játsszunk játssz játsszál kérdezz számolj "
    "csinálj csináld adj kérek kérünk keress mutass mutasd segíts hívd írd jegyezd felejtsd "
    "emlékeztess ébressz hallgass hagyd halkíts halkítsd hangosíts hangosítsd "
    "tudnál tudnád tudsz tudod hány mennyi milyen"
)
_FLY = phrases("a légy", "egy légy")  # No "légy halkabb".

_VOLUME = _set(
    "hangerő hangerőt hangerőd hangerődet hangereje hangerejét hangerőn hangerővel hangerőre "
    "hangerődön hangosság hangosságot hangosságod hangosságodat"
)
_VOICE = _set("hang hangot hangod hangodat")  # "Vedd fel a hangot" records it.
_LOUDER = _set("hangosabban hangosabbra hangosíts hangosítsd hangosítsál hangosítanál hangosítani")
_SOFTER = _set("halkabban halkabbra halkíts halkítsd halkítsál halkítanál halkítani")
_TURN = _set("hangosíts hangosítsd hangosítsál halkíts halkítsd halkítsál")
_TURN |= _set("hangosítanál hangosítani halkítanál halkítani")
# These two may also be an answer or a remark, so they need a verb or the volume.
_LOUD, _SOFT = _set("hangosabb"), _set("halkabb")
_ALOUD, _HUSHED = _set("hangosan"), _set("halkan")  # Only with one of these, or "tudnál".
_HOW_LOUD = _set("hangosabban halkabban hangosan halkan")
_JOINS = phrases("és", "de")
_SPEAK = _set("beszélj beszéljél beszélnél mesélj meséljél mesélnél") | _GO_ON
_UP = _set("feljebb följebb nagyobb nagyobbra több növeld növeljed emeld erősebb")
_DOWN = _set(
    "le lejjebb lejebb kisebb kisebbre kevesebb csökkentsd csökkentsed csökkents mérsékeld gyengébb"
)
_HIGHER, _LOWER = _set("magasabb magasabbra"), _set("alacsonyabb alacsonyabbra")  # Or the pitch.
_FULL = _set("fel föl")
_MOST = _set("leghangosabban leghangosabbra")
_LEAST = _set("leghalkabban leghalkabbra")
_TOP = _set("maximális maximum maximumra maximálisra maximumon max teljes leghangosabb legnagyobb")
_TOP |= _set("legnagyobbra")
_BOTTOM = _set("minimális minimum minimumra minimálisra minimumon leghalkabb legkisebb legkisebbre")
_MIDDLE = _set("közepes közepesre középre félig")
_HALF = _set("fele felére feleakkora feleakkorára felezd")
_PERCENT = _set("százalék százalékra százalékon százalékos százalékosra")
_PERCENTS = _set("százalékkal százalékot")
_OF_IT = phrases("hangerő", "hangerőre", "hangerőn", "hangerővel")
_UP_WITH_IT = phrases("a hangerőt", "a hangerőd", "a hangerődet", "a hangod", "a hangodat")
_AS = _set("lehető akkora be")

_COMPLAINTS = {
    **dict.fromkeys(phrases("ne kiabálj", "túl nagy a hangerő"), -STEP),
    **dict.fromkeys(phrases("túl kicsi a hangerő"), STEP),
}
for _loud, _loudly, _by in (("hangos", "hangosan", -1), ("halk", "halkan", 1)):
    for _how, _size in (("túl", STEP), ("nagyon", STEP), ("kicsit", SMALL)):
        _said = phrases(
            f"{_how} {_loud} vagy", f"{_how} {_loudly} beszélsz", f"{_how} {_loud} a hangod"
        )
        _COMPLAINTS |= dict.fromkeys(_said, _by * _size)
    for _how in ("", "ilyen", "olyan", "ennyire", "annyira", "túl", "nagyon"):
        _said = phrases(
            f"ne beszélj {_how} {_loudly}", f"ne mesélj {_how} {_loudly}",
            f"ne legyél {_how} {_loud}", f"ne légy {_how} {_loud}",
            f"folytasd de ne {_how} {_loudly}", f"folytasd a mesét de ne {_how} {_loudly}",
        )  # fmt: skip
        _COMPLAINTS |= dict.fromkeys(_said, _by * STEP)

_HOW_MUCH = _set("hány mennyi mekkora milyen százalék százalékon százalékban százalékos százaléka")
_ASK = _HOW_MUCH | _set("mennyire hogy hogyan áll állsz vagy van")
_LEVEL_ASK = _HOW_MUCH | _set("van most áll beszélsz")
_BATTERY = _set(
    "akku akkud akkut akkuja akkudon akkudban akkuban akkumulátor akkumulátorod akkumulátorodban "
    "akut akutt akud akuja aku "  # So the recognizer writes them now and then.
    "akkumulátorodon akksi akksid töltöttség töltöttséged töltöttségi szinted elemed"
)
_CELL = _set("elem")  # Of anything, unless one of these is said.
_YOURS = _set("benned nálad százalék százalékon százalékos")
_BATTERY_ASK = _ASK | _set("benned nálad sok tele fel fogy fogyóban merül lemerült lemerülőben")
# Without the battery itself.
_STATES = phrases(
    "fel vagy töltve", "fel vagy-e töltve", "mennyire vagy feltöltve", "mennyire vagy töltve",
    "mennyire vagy lemerülve", "le vagy merülve", "le vagy-e merülve", "merülsz", "lemerültél",
    "lemerülsz", "mennyi töltés van benned", "mennyi töltésed van", "hány százalékon vagy",
    "hány százalékon állsz", "hány százalékra vagy feltöltve", "töltődsz", "töltőn vagy",
    "kell tölteni", "kell téged tölteni", "fel kell tölteni", "fel kell téged tölteni",
)  # fmt: skip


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
            (steps if following in _BY else levels).append(min(int(word[:4]), LOUDEST))
            aimed = following in _BY or following in ("ra", "re")
        elif before.isdecimal() and word in _TO | _BY:
            pass
        elif word in _LEVELS:
            levels.append(_LEVELS[word])
            aimed = word.endswith(("ra", "re"))
        elif word in _STEPS:
            steps.append(_STEPS[word])
            aimed = True
        else:
            left.append(word)
    if len(levels) + len(steps) > 1:
        return None
    if levels and _PERCENTS & set(left):  # "húsz százalékkal"
        levels, steps = [], levels
    return tuple(left), next(iter(levels), None), next(iter(steps), None), aimed


def _volume(spoken: Words) -> Volume | None:
    if spoken in _COMPLAINTS:
        return Volume(by=_COMPLAINTS[spoken])
    if (measured := _measure(spoken)) is None:
        return None
    left, level, step, aimed = measured
    said = set(left) - _AROUND
    degrees, about, voice = said & (_SMALL | _LARGE), said & _VOLUME, said & _VOICE
    if said & _INFINITIVES and not said & _CAN:
        return None
    if any(pair in _FLY for pair in zip(spoken, spoken[1:], strict=False)):
        return None
    firm = bool(about or said & _BE)
    up, down = bool(said & _LOUDER), bool(said & _SOFTER)
    itself = up or down or bool(about)  # It is about the volume, whatever else is said.
    known = _DO | _GO_ON | _SMALL | _LARGE | _VOLUME | _VOICE | _LOUDER | _SOFTER
    if said & _GO_ON:
        known |= _TALE
    if said & _SPEAK or {"tudnal", "tudsz", "lehetne"} & said and {"beszelni", "meselni"} & said:
        up, down = up or bool(said & _ALOUD), down or bool(said & _HUSHED)
        known |= _ALOUD | _HUSHED
        itself = up or down or itself
    if firm or itself:
        up, down = up or bool(said & _LOUD), down or bool(said & _SOFT)
        known |= _LOUD | _SOFT
        itself = itself or up or down
    if about:
        up, down = up or bool(said & _HIGHER), down or bool(said & _LOWER)
        known |= _HIGHER | _LOWER
    if itself or (voice and said & _DO):
        up, down = up or bool(said & _UP), down or bool(said & _DOWN)
        known |= _UP | _DOWN | _PERCENT | _PERCENTS
    if itself:
        up = up or bool(about and said & _FULL)
        known |= _FULL | _TOP | _BOTTOM | _MIDDLE | _HALF | _AS
    known |= _MOST | _LEAST | _AS
    if not said <= known or up and down:
        return None
    if level is not None or step:
        # A bare "húsz" may answer anything, and "hangosabban négyen" tells how many they are.
        clear = about or voice and (up or down) or itself and said & (_PERCENT | _PERCENTS)
        if not clear and not (aimed and said & _TURN):
            return None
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
    if said & _YOURS:
        said = {"elemed" if word in _CELL else word for word in said}
    if "hogyan" in said and "all" not in said:
        return None  # "Hogyan fogy az akkumulátor?" is about all of them.
    if said & _BATTERY and said & _BATTERY_ASK and said <= _BATTERY | _BATTERY_ASK:
        return Battery()
    if said & _VOLUME and said & _HOW_MUCH and said <= _VOLUME | _LEVEL_ASK:
        return Level()
    return None


def find(text: str) -> Request | None:
    """The one thing that `text` asks of the robot itself. goes_on() has what stands beside it."""
    return _alone(text) or _beside(text)[0]


def _alone(text: str) -> Request | None:
    text = _halved(text)
    extra = _SAID | BESIDE if asks_again(text) else _SAID
    parts, whole = clauses(text), folded(text)
    plain = [_plain(part) for part in parts]
    sentences = text.replace("!", ".").replace("?", ".").replace("…", ".").split(".")
    # A comma may also stand inside of it, or inside of its reason, but no end of a sentence.
    ways = (parts, [whole], plain, [_plain(folded(sentence)) for sentence in sentences])
    return next((one for way in ways if (one := _only(way, extra)) is not None), None)


def _beside(text: str) -> tuple[Volume | None, str]:
    """The volume in a request for a tale or another tempo, and that request without it.

    "Mesélj egy mesét halkabban!" The rest has to be such a request with every word known, so
    "egy mesét a kutyáról, aki halkabban ugat" is no order.
    """
    tokens = text.split()
    keys = ["".join(folded(token)) for token in tokens]
    at = next((at for at, key in enumerate(keys) if key in _HOW_LOUD), None)
    if at is None:
        return None, ""
    start = at
    if keys[start - 1 : start] and keys[start - 1] in _SMALL | _LARGE:
        start -= 2 if keys[: start - 1][-1:] == ["egy"] else 1
    wish = "beszelj", *keys[start : at + 1]
    before, after = tokens[:start], tokens[at + 1 :]
    if before and keys[start - 1] in NOT:
        return None, ""
    if before and folded(before[-1]) in _JOINS:
        before.pop()
    elif after and folded(after[0]) in _JOINS:
        after.pop(0)
    rest = " ".join(before + after).rstrip(" .,;:!?…") + "!"
    return (_volume(wish), rest) if only_telling(rest) else (None, "")


def _halved(text: str) -> str:
    """ "Fél" as "félig", because without its accent it is "fel".

    A recognizer may write "fel hangerőre". "Vedd fél a hangerőt" can only mean "fel".
    """
    spoken = text.split()
    for at, word in enumerate(spoken):
        after = folded(" ".join(spoken[at + 1 : at + 3]))
        if folded(word)[:1] != ("fel",):
            if folded(word[:9]) == ("felhanger",):  # "félhangerőn"
                spoken[at] = f"félig {word[3:]}"
        elif after[:1] in _OF_IT or ("é" in word.lower() and after not in _UP_WITH_IT):
            spoken[at] = "félig" + "".join(mark for mark in word if not mark.isalnum())
    return " ".join(spoken)


def goes_on(text: str) -> str:
    """What stands beside an order: a tale, its next part, a tempo, the last answer or nothing."""
    if asks_again(text):
        return AGAIN
    if _alone(text) is None:
        return _beside(text)[1]
    said = {word for part in clauses(text) for word in _plain(part)}
    if not said & _GO_ON:
        return ""
    return "Folytasd a mesét!" if said & _TALE else "Folytasd!"


def _plain(spoken: Words) -> Words:
    """Without its reason: "mert alszik a baba" or "hogy ne ébredjen fel".

    A reason ends where something else is asked for, so that this is never lost.
    """
    left: list[str] = []
    reason = False
    for at, word in enumerate(spoken):
        if word == "mert" or spoken[at : at + 2] == ("hogy", "ne"):
            reason = True
        elif word in _ORDERS and reason:
            reason = False
            left += ["ne"] if spoken[at - 1] == "ne" else []
        if not reason:
            left.append(word)
    return tuple(left)


def _only(parts: list[Words], extra: frozenset[Words]) -> Request | None:
    asked: list[Request] = []
    for part in parts:
        spoken = without(part, extra)
        # The words of a state or a complaint are looked up as they are said.
        bare = _core(spoken)
        exact = next((s for s in (*_COMPLAINTS, *_STATES) if _core(s) == bare), spoken)
        if (one := _volume(exact) or _asks(exact)) is not None:
            asked.append(one)
        elif bare:
            return None
    return asked[0] if len(asked) == 1 else None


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
