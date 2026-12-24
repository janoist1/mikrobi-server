"""Quiz and riddles: what people say, the note to the model with its report, and the results."""

from collections.abc import Iterable, Sequence

from mikrobi.language.hu import words
from mikrobi.language.text import phrases

# The model writes them into its report. The first two are also stored with every solution that
# the household had, so they stay as they are.
QUIZ = "kvíz"
RIDDLE = "találós"
OVER = "vége"
RESULTS = {"jó": True, "rossz": False}
"""Any other, such as "nyitott", closes no question."""

# Whole words of the model's subject, with any ending: "kvízt", "találósat", "rejtvényes".
STEMS = ("kviz", "talalos", "rejtveny", "fejtoro")
YES = phrases(*words.YES, "kezdhetjük", "kezdjük", "kérek", "játsszunk", "akarok", "szeretnék")
STOPS = phrases(
    "elég", "elég volt", "elég lesz", "elég a játékból", "elég a kvízből", "ennyi", "ennyi volt",
    "ennyi elég", "befejeztük", "fejezzük be", "hagyjuk abba", "hagyd abba", "abbahagyom",
    "abbahagyjuk", "vége", "vége a játéknak", "nem játszom tovább", "nem játszunk tovább",
    "nem akarok tovább játszani", "nem akarok többet játszani", "ne játsszunk tovább",
    "nem kérek többet", "nem kérek több kérdést", "stop", "állj",
)  # fmt: skip
# "What breaks when you name it?" has this answer, so in a game the model decides what is meant.
ANSWERS = phrases("csend")
SIGNS = phrases("stop", "állj")  # As it is with these, if they are the solution or begin it.

_FORMAT = (
    "A válaszod legvégére ilyenkor írj egy jelentést, amelyet a program kivesz, így senki sem "
    "hallja: [[játék|kérdés|megfejtés|eredmény]]. A játék: kvíz vagy találós. A kérdés az, "
    "amelyre most választ vársz, egy rövid mondatban, a megfejtés pedig egy-két szó. Az eredmény: "
    "jó vagy rossz, ha az eddig nyitott kérdés most lezárult, különben nyitott. Ha a játéknak "
    "vége, vagy más témára tértek át: [[vége|||eredmény]]. A jelentésről ne beszélj."
)
_LEAD = (
    "Egyszerre egy kérdést tegyél fel, a megfejtés nélkül, és várd meg a választ. A rokon "
    "értelmű választ is fogadd el. Rossz válasznál adj egy kis segítséget, a másodiknál áruld "
    "el a megfejtést. Utána jöhet a következő kérdés."
)
MAYBE = (
    f"Ha most kvízt vagy találós kérdést kérnek tőled, te vezeted a játékot. {_LEAD} {_FORMAT} "
    "Ha nem játékot kérnek, vagy ők adnak fel neked fejtörőt, válaszolj a szokásos módon, "
    "jelentés nélkül."
)
"""For the model, while no game runs."""
QUIZ_GAME = "Kvízjáték"
RIDDLE_GAME = "Találós játék"
_CUT = "Az előző válaszodat félbeszakították, ezért a háttérből nézd meg, mi hangzott el. "


def running(game: str, total: int, right: int, question: str, solution: str, *, cut: bool) -> str:
    """For the model. `game` is one of the two above, and `cut` is about its latest reply."""
    return (
        f"{game} folyik, te vezeted. Eddig {total} kérdés zárult le, ebből "
        f"{right} jó. {_CUT if cut else ''}A nyitott kérdés: «{question}» A megfejtése: "
        f"«{solution}» {_LEAD} {_FORMAT}"
    )


def used(solutions: Iterable[tuple[str, Sequence[str]]]) -> str:
    """For the model: what was asked before, by the kind of the game."""
    return "Ezek a megfejtések már voltak, ilyet ne kérdezz újra. " + " ".join(
        f"{kind}: {', '.join(listed)}." for kind, listed in solutions
    )


NONE_RIGHT = "Rendben, itt a játék vége. Jó volt veled játszani!"
THE_ONLY_ONE_RIGHT = "Rendben, itt a játék vége. Ügyes voltál, eltaláltad!"


def all_right(total: int) -> str:
    return f"Rendben, itt a játék vége. Mind a {total} válaszod jó volt!"


def some_right(right: int, total: int) -> str:
    return f"Rendben, itt a játék vége. {total} kérdésből {right} válaszod volt jó!"
