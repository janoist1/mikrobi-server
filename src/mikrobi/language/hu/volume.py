"""The words of an order about the volume and of a question about the battery, without accents."""

from mikrobi.language.hu.numbers import forms, with_stem
from mikrobi.language.hu.requests import SAY_AGAIN
from mikrobi.language.hu.words import ADDRESSES, POLITE
from mikrobi.language.text import Words, folded, phrases


def _set(text: str) -> frozenset[str]:
    return frozenset(folded(text))


def number_words() -> tuple[dict[str, int], dict[str, int]]:
    """ "húsz", "húszra" and "húszon" are levels, "hússzal" is a step.

    Not 1 and 6: without accents they are "egy kicsit" and "hát".
    """
    levels: dict[str, int] = {}
    steps: dict[str, int] = {}
    for number in (0, *range(2, 6), *range(7, 101)):
        for one in forms(number):
            levels |= {one + case: number for case in ("", "ra", "re", "on", "en", "os", "es")}
            if number:
                steps |= {with_stem(one) + case: number for case in ("al", "el")}
    return levels, steps


# After a number in digits: "20%-ra" comes as "20 ra", "20%-kal" as "20 kal".
UP_TO = ("ra", "re")
TO = _set("ra re on en os es as ös")
BY = _set("kal szal zal zel tel nel nal cal val vel mal mel gyel tal")

# Said beside an order. Taken out first.
BESIDE = phrases(
    "nem hallom", "nem hallak", "nem hallunk", "nem hallani", "nem jól hallom", "alig hallom",
    "alig hallak", "nem értem", "meg tudod mondani", "meg tudnád mondani", "mondd meg",
    "mondd el", "megmondanád", "megmondod", "ha lehet", "légy szíves", "legyél szíves",
    "légyszíves", "jó lenne ha", "szeretném ha", "azt szeretném ha", "nem lehetne", "nem tudnál",
) | SAY_AGAIN  # fmt: skip
AROUND = frozenset(word for phrase in POLITE | ADDRESSES for word in phrase) | _set(
    "a az egy és de na jó jól most már hát csak szia sziasztok helló hallod szépen inkább még is "
    "megint újra ismét nekem nekünk hozzám azért azt így mert"
)
A_LITTLE = _set("kicsit kicsikét picit picikét valamivel kissé kicsivel")
A_LOT = _set("sokkal jóval nagyon")
DO = _set(
    "beszélj beszéljél beszélnél beszélni mesélj meséljél meséld mesélnél mesélni mondd mondjad "
    "mondjál mondanád mondani ismételd egyszer mégegyszer szólj szóljál tudnál tudnád tudsz tudod "
    "lenni légy lehet lehetne lehetnél lennél lenne legyen legyél vedd vegyed vennéd venni vegyél tekerd "
    "állítsd állítsad állítanád állítani tedd tegyed rakd csináld húzd told kapcsold kapcsolj "
    "válts kérek kérem kérnék szeretnék adj magad magadat magadon"
)
BE = _set("legyen legyél légy lenni lehetne lehetnél lennél lenne kérek kérnék szeretnék")
CAN = _set("tudnál tudnád tudsz tudod lehet lehetne lehetnél")  # "Szeretnék" is about oneself.
# "Halkabban beszélni nehéz" asks for nothing, so these need one of the words above.
INFINITIVES = _set("beszélni mesélni mondani venni állítani lenni hangosítani halkítani")
GO_ON = _set("folytasd folytassad folytassuk folytathatod folytatnád tovább")
TALE = _set("mesét meséd mesédet történetet sztorit")  # Only beside one of these.
# With these somebody asks for something else after a reason.
ORDERS = _set(
    "kapcsold kapcsolj kapcsoljad oltsd gyújtsd állítsd állíts vedd vegyél tedd tegyél húzd nyisd "
    "zárd csukd indítsd tekerd fűts hűts mesélj meséld mondd mondj mondjad mondjál beszélj szólj "
    "folytasd folytassuk ismételd olvass olvasd énekelj játsszunk játssz játsszál kérdezz számolj "
    "csinálj csináld adj kérek kérünk keress mutass mutasd segíts hívd írd jegyezd felejtsd "
    "emlékeztess ébressz hallgass hagyd halkíts halkítsd hangosíts hangosítsd "
    "tudnál tudnád tudsz tudod hány mennyi milyen"
)
A_FLY = phrases("a légy", "egy légy")  # No "légy halkabb".

VOLUME = _set(
    "hangerő hangerőt hangerőd hangerődet hangereje hangerejét hangerőn hangerővel hangerőre "
    "hangerődön hangosság hangosságot hangosságod hangosságodat"
)
VOICE = _set("hang hangot hangod hangodat")  # "Vedd fel a hangot" records it.
LOUDER = _set("hangosabban hangosabbra hangosíts hangosítsd hangosítsál hangosítanál hangosítani")
SOFTER = _set("halkabban halkabbra halkíts halkítsd halkítsál halkítanál halkítani")
TURN = _set("hangosíts hangosítsd hangosítsál halkíts halkítsd halkítsál")
TURN |= _set("hangosítanál hangosítani halkítanál halkítani")
# These two may also be an answer or a remark, so they need a verb or the volume.
LOUD, SOFT = _set("hangosabb"), _set("halkabb")
ALOUD, HUSHED = _set("hangosan"), _set("halkan")  # Only with one of these, or "tudnál".
HOW_LOUD = _set("hangosabban halkabban hangosan halkan")
JOINS = phrases("és", "de")
SPEAK = _set("beszélj beszéljél beszélnél mesélj meséljél mesélnél") | GO_ON
UP = _set("feljebb följebb nagyobb nagyobbra több növeld növeljed emeld erősebb")
DOWN = _set(
    "le lejjebb lejebb kisebb kisebbre kevesebb csökkentsd csökkentsed csökkents mérsékeld gyengébb"
)
HIGHER, LOWER = _set("magasabb magasabbra"), _set("alacsonyabb alacsonyabbra")  # Or the pitch.
FULL = _set("fel föl")
MOST = _set("leghangosabban leghangosabbra")
LEAST = _set("leghalkabban leghalkabbra")
TOP = _set("maximális maximum maximumra maximálisra maximumon max teljes leghangosabb legnagyobb")
TOP |= _set("legnagyobbra")
BOTTOM = _set("minimális minimum minimumra minimálisra minimumon leghalkabb legkisebb legkisebbre")
MIDDLE = _set("közepes közepesre középre félig")
HALF = _set("fele felére feleakkora feleakkorára felezd")
PERCENT = _set("százalék százalékra százalékon százalékos százalékosra")
BY_PERCENT = _set("százalékkal százalékot")
A, DO_NOT = "egy", "ne"
TALK = "beszelj"
COULD_YOU, TO_SPEAK = _set("tudnál tudsz lehetne"), _set("beszélni mesélni")
# Requests for the story, as somebody would say them.
GO_ON_WITH_TALE, JUST_GO_ON = "Folytasd a mesét!", "Folytasd!"
_OF_IT = phrases("hangerő", "hangerőre", "hangerőn", "hangerővel")
_UP_WITH_IT = phrases("a hangerőt", "a hangerőd", "a hangerődet", "a hangod", "a hangodat")
AS = _set("lehető akkora be")


def _complaints(loud: str, loudly: str) -> frozenset[Words]:
    much = (
        text
        for how in ("túl", "nagyon")
        for text in (f"{how} {loud} vagy", f"{how} {loudly} beszélsz", f"{how} {loud} a hangod")
    )
    do_not = (
        text
        for how in ("", "ilyen", "olyan", "ennyire", "annyira", "túl", "nagyon")
        for text in (
            f"ne beszélj {how} {loudly}", f"ne mesélj {how} {loudly}",
            f"ne legyél {how} {loud}", f"ne légy {how} {loud}",
            f"folytasd de ne {how} {loudly}", f"folytasd a mesét de ne {how} {loudly}",
        )
    )  # fmt: skip
    return phrases(*much, *do_not)


TOO_LOUD = _complaints("hangos", "hangosan") | phrases("ne kiabálj", "túl nagy a hangerő")
TOO_SOFT = _complaints("halk", "halkan") | phrases("túl kicsi a hangerő")
A_LITTLE_TOO_LOUD = phrases(
    "kicsit hangos vagy", "kicsit hangosan beszélsz", "kicsit hangos a hangod"
)
A_LITTLE_TOO_SOFT = phrases("kicsit halk vagy", "kicsit halkan beszélsz", "kicsit halk a hangod")

HOW_MUCH = _set("hány mennyi mekkora milyen százalék százalékon százalékban százalékos százaléka")
_ASK = HOW_MUCH | _set("mennyire hogy hogyan áll állsz vagy van")
ASKS_LEVEL = HOW_MUCH | _set("van most áll beszélsz")
BATTERY = _set(
    "akku akkud akkut akkuja akkudon akkudban akkuban akkumulátor akkumulátorod akkumulátorodban "
    "akut akutt akud akuja aku "  # So the recognizer writes them now and then.
    "akkumulátorodon akksi akksid töltöttség töltöttséged töltöttségi szinted elemed"
)
CELL = _set("elem")  # Of anything, unless one of these is said.
YOUR_CELL = "elemed"
YOURS = _set("benned nálad százalék százalékon százalékos")
HOW, STANDS = "hogyan", "all"  # "Hogyan fogy az akkumulátor?" is about all of them.
ASKS_BATTERY = _ASK | _set("benned nálad sok tele fel fogy fogyóban merül lemerült lemerülőben")
# Without the battery itself.
STATES = phrases(
    "fel vagy töltve", "fel vagy-e töltve", "mennyire vagy feltöltve", "mennyire vagy töltve",
    "mennyire vagy lemerülve", "le vagy merülve", "le vagy-e merülve", "merülsz", "lemerültél",
    "lemerülsz", "mennyi töltés van benned", "mennyi töltésed van", "hány százalékon vagy",
    "hány százalékon állsz", "hány százalékra vagy feltöltve", "töltődsz", "töltőn vagy",
    "kell tölteni", "kell téged tölteni", "fel kell tölteni", "fel kell téged tölteni",
)  # fmt: skip


def halved(text: str) -> str:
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
