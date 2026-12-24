"""How a Hungarian sentence shows that it goes on or is over. With accents, in small letters."""

# The fork's quick phrases that no request naturally continues. "állj", "halkabban" or "mondd
# újra" can go on after a pause ("... mert alszik a baba"), so they get the complete hold.
QUICK_PHRASES = frozenset({"stop", "csend", "viszlát", "jó éjt"})

# Words that cannot end a sentence: articles, conjunctions, relative pronouns, quantifiers.
OPEN_WORDS = frozenset(
    {
        "a", "az", "egy",
        "és", "s", "vagy", "hogy", "mert", "de", "ha", "mint", "hanem", "illetve", "sőt", "pedig",
        "majd", "ezért", "amikor", "ami", "amit", "amiről", "aki", "akit", "akinek", "ahol",
        "ahova", "ahonnan", "amelyik", "amíg", "valamint", "továbbá", "mégis", "bár",
        "nagyon", "olyan", "ilyen", "minden", "néhány", "pár", "sok", "kevés", "több", "legalább",
    }
)  # fmt: skip
FILLERS = frozenset({"izé", "szóval", "tehát", "például", "na", "nos", "hát"})
# Requests that need an object or a clause after them.
OPEN_VERBS = frozenset(
    {
        "szeretnék", "szeretném", "szeretnéd", "akarok", "akarom", "akarod", "tudnál", "tudnád",
        "tudod", "kérnék", "kérném", "mondd", "mondjad", "mutass", "keress", "kérdezd", "tegyél",
        "rakj", "játszd", "játssz", "kapcsold",
    }
)  # fmt: skip
QUESTION_WORDS = frozenset(
    {
        "mi", "mit", "mikor", "hol", "hová", "hova", "honnan", "hogyan", "miért", "ki", "kit",
        "kinek", "hány", "mennyi", "melyik", "milyen", "merre", "mire", "miről", "mivel",
    }
)  # fmt: skip
# "meg" ends a command after these verbs. After a noun it means "and".
PARTICLE_VERBS = frozenset(
    {
        "ismételd", "ismételjed", "nézd", "nézz", "nézzed", "mutasd", "mutass", "mondd", "mondjad",
        "csináld", "csinálj", "keresd", "keress", "kérdezd", "kérdezz", "hallgasd", "hallgass",
        "várd", "várj", "állj", "állítsd", "próbáld", "jegyezd", "értsd", "számold", "old", "add",
        "írd", "rajzold", "nyisd", "fogd", "tanuld", "tanítsd", "mentsd", "vedd", "tedd",
        "magyarázd",
    }
)  # fmt: skip
GREETINGS = frozenset(
    {
        "szia", "szió", "helló", "hello", "hali", "halló", "hé", "hej", "figyelj", "figyi", "jó",
        "napot", "reggelt", "estét", "kedves", "te",
    }
)  # fmt: skip
OPEN_NUMBERS = ("tizen", "huszon")  # "huszon ... három"
# People think in the middle: "..., hogy a kutyám neve ... Bodri".
REMEMBER = "jegyezd meg"


def is_hesitation(word: str) -> bool:
    """ "ö", "őő", "hm", "hmm" and "mm", but no single consonant."""
    return not word.strip("öő") or (len(word) >= 2 and not word.removeprefix("h").strip("m"))


def leaves_open(last: str, before: str) -> bool:
    """Whether a sentence with this last word goes on. `before` is the word before it, or empty."""
    if last in OPEN_WORDS or last in FILLERS or last in OPEN_VERBS or is_hesitation(last):
        return True
    if last.endswith(OPEN_NUMBERS):
        return True
    if last == "meg":
        return before not in PARTICLE_VERBS
    if last == "ki":  # "kapcsold ki" ends in a detached preverb, "hogy ki" in a question word.
        return not before or before in OPEN_WORDS
    return last in QUESTION_WORDS  # "mondd meg, mikor" goes on.
