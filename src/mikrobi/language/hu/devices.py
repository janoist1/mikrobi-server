"""The words of a request about a device. Without accents. A tuple holds how words begin."""

from mikrobi.language.hu.words import NOT, YES
from mikrobi.language.text import folded


def _set(text: str) -> frozenset[str]:
    return frozenset(folded(text))


NEVER_MIND = _set("mégse mégsem")
NOT_NOW = (
    NOT | NEVER_MIND | _set("nehogy volt ha amikor mikor múlva majd később holnap miután mielőtt")
)
SPLITS = _set("de és aztán utána hanem")
FILL = _set("a az vagyis inkább na jó kérlek légyszi lécci mikrobi robi robot most is")
REASONS = frozenset({"mert", "nehogy"})

ON, OFF = _set("fel föl be"), _set("le ki")
PARTICLES = ("fel", "fol", "le", "be", "ki", "el", "meg")
"""They may be one word with their verb: "felkapcsolnád"."""
KINDLE, QUENCH = ("gyujts", "gyujtan", "gyujthat"), ("olts", "oltan", "olthat")
SWITCH = ("kapcs", *KINDLE, *QUENCH)
# Told and not asked: "felkapcsolta", "le van kapcsolva", "a nyuszi felkapcsolja".
NO_SWITCH = ("kapcsolt", "kapcsolv", "kapcsolom", "kapcsolok", "kapcsolodn", "kapcsolodi")
TELLS = _set("kapcsolja kapcsolják kapcsoló")
SWITCH_ALONE = "kapcsolj"
"""Without a direction it means on: "kapcsolj villanyt"."""
START, STOP = ("indits", "inditan"), ("zard", "zarj", "zarn")
PUT = ("allits", "allitan", "allithat", "csinal", "nyomd", "nyomj")
TAKE = ("vedd", "venn", "vegyel", "veszed")
MORE = ("emeld", "emelj", "emeln", "novelj", "noveld", "noveln")
LESS = ("csokkents", "csokkenten")
SETTING = (
    *PUT, *TAKE, *MORE, *LESS, "teker", "csavar", "huzd", "tedd", "legyen", "lehetne", "kerek",
    "kernek", "szeretnek",
)  # fmt: skip
VERBS = (*SWITCH, *START, *STOP, *SETTING)

LET_THERE_BE = "legyen"
LIGHT = frozenset({"vilagos", "vilagossag", "feny"})
DARKNESS = "sotet"

THINGS = {
    "light": ("villany", "lampa", "feny", "fenyero", "vilagitas"),
    "climate": ("futes", "termosztat", "radiator", "homerseklet"),
}
"""By kind of device, as the next ones."""
UNITS = {"light": ("szazalek", "szazalekkal"), "climate": ("fok", "fokkal")}
"""Each with its "with" form, which grammar.ENDINGS does not have."""
# In pairs: up and down.
COMPARED = {
    "light": (("vilagosabb", "fenyesebb"), ("sotetebb", "halvanyabb")),
    "climate": (("melegebb",), ("hidegebb", "huvosebb")),
}
HIGHER_OR_LOWER = (
    ("feljebb", "foljebb", "magasabb", "erosebb"),
    ("lejjebb", "lejebb", "alacsonyabb", "gyengebb"),
)
CHANGED: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "light": (("erosits", "vilagosits"), ("tompits", "gyengits", "halvanyits")),
    "climate": (("melegits",), ()),
}
"""Verbs that are about one kind only."""
WARM_UP = "melegits"
"""It needs no thing beside it."""
UP_OR_DOWN = (frozenset({"fel", "fol"}), frozenset({"le"}))
MORE_OR_LESS = ("tobb", "kevesebb")
HEAT = ("futs",)
HEAT_MORE_OR_LESS = ("jobban", "kevesbe")

FULL, BRIGHTNESS = "teljes", "fenyer"
MOST, LEAST = ("maximum", "maximalis"), ("minimum", "minimalis")

# What people ask to be switched or turned as well. A device with such a name counts as named.
OTHERS = (
    "teve", "tv", "televizio", "radio", "hang", "zene", "ebreszto", "idozito", "telefon", "tablet",
    "szamitogep", "ventilator", "klima", "redony", "magad", "mese",
)  # fmt: skip
ROOMS = (
    "konyha", "nappali", "haloszoba", "gyerekszoba", "furdo", "eloszoba", "folyoso", "vece", "pince",
    "padlas", "garazs", "terasz", "erkely", "emelet", "foldszint", "kamra", "dolgozoszoba",
    "etkezo",
)  # fmt: skip

# A plain answer. The two last sets count only beside a yes and beside a no.

POLITE = _set(
    "köszi köszönöm kösz kérlek légyszi légyszíves légy szíves lécci hát na akkor mikrobi robi "
    "robika robot"
)
AGREED = YES | _set("szeretném")
DECLINED = NOT | _set("mégse mégsem hagyd dehogy dehogyis")
BESIDE_YES = _set("hogy legyen")
BESIDE_NO = _set("kell így inkább most persze hogy jó kérem szeretném")
