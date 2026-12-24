"""Which words ask for a tale, for its next part or for another tempo, and which only look so."""

import pytest

from mikrobi.dialogue.story import tale
from mikrobi.dialogue.story.tale import HEAD, TAIL, asks_tale, excerpt, told
from mikrobi.dialogue.story.tempo import Tempo, only_tempo
from mikrobi.language.hu.tempo import FASTER, LIMIT, LONGER, NORMAL, SHORTER, SLOWER
from mikrobi.providers.tts.text import Style

TALE = [
    "Mesélj egy mesét!",
    "mesélj egy meset a rokarol",
    "Mesélj!",
    "Robi, mesélj Annának!",
    "Mondj egy mesét a rókáról!",
    "Mesélnél nekem?",
    "Kérek egy mesét.",
    "Szeretnék egy mesét hallani.",
    "Szeretném, ha mesélnél.",
    "Egy mesét kérlek!",
    "Mesélj a kismalacról!",
    "Mesélj nekem valami szépet!",
    "Mesélj egy történetet a sárkányról!",
    "Jöhet egy esti mese?",
    "Nem tudok aludni, mesélj egy mesét!",
    "Nem tudok aludni mondj egy mesét",
    "Mesélj még egyet!",
    "Mondd el a piros sapkás mesét!",
    "Tudsz mesélni?",
    "Tudnál mesét olvasni?",
    "Mondj egy tündérmesét!",
    "Mesélj egy mesét lassabban!",
]
NO_TALE = [
    "Mesélj a Holdról!",
    "Mesélj magadról!",
    "Mesélj valamit a dinoszauruszokról!",
    "Mesélj a kisfiamról!",
    "Mesélj, mi történt a Marson!",
    "Mi a kedvenc meséd?",
    "Milyen meséket tudsz?",
    "Ki írta ezt a mesét?",
    "Ne mesélj!",
    "Ne mesélj mesét!",
    "Most ne mondj mesét!",
    "Nem kérek mesét.",
    "Elég a meséből!",
    "Láttam egy mesét a tévében.",
    "Nézzünk mesét!",
    "Szeretnék mesét írni.",
    "Szeretnék mesét mondani neked.",
    "Tegnap apa mesélt egy mesét.",
    "Meséljek egy mesét?",
    "Kérem Emesét!",
    "Kérek egy viccet!",
    "Mesélj tovább!",
    "Folytasd a mesét!",
]


@pytest.mark.parametrize("text", TALE)
def test_a_request_for_a_tale(text: str) -> None:
    assert asks_tale(text)


@pytest.mark.parametrize("text", NO_TALE)
def test_other_words_about_tales_and_telling(text: str) -> None:
    assert not asks_tale(text)


FIRST = ("Mesélj egy mesét!", "Volt egy róka. Elindult.")
SECOND = ("Folytasd!", "Talált egy almát. Megette.")
FACT = ("Hány lába van a póknak?", "Nyolc.")
WHOLE = f"{FIRST[1]} {SECOND[1]}"


@pytest.mark.parametrize(
    "text",
    ["Folytasd!", "Tovább!", "Mesélj tovább!", "És aztán?", "Mi történt utána?", "Lassabban!",
     "Jöhet, folytasd!", "Aha, tovább!"],
)  # fmt: skip
def test_a_bare_go_on_continues_a_tale_that_was_just_told(text: str) -> None:
    assert told(text, [FACT, FIRST]) == FIRST[1]
    assert told(text, [FACT, FIRST, SECOND]) == WHOLE
    assert told(text, [FIRST, FACT]) == "", "something else came after it"
    assert told(text, [FACT]) == told(text, []) == ""


@pytest.mark.parametrize("text", ["Folytasd a mesét!", "Folytatnád a tegnapi mesét?"])
def test_the_tale_is_found_again_by_its_name(text: str) -> None:
    assert told(text, [FIRST, SECOND, FACT]) == WHOLE
    assert told(text, [FIRST, FACT, (text, "Hazament.")]) == f"{FIRST[1]} Hazament."
    assert told(text, [FACT]) == ""


@pytest.mark.parametrize(
    "text",
    ["Ne folytasd a mesét!", "Folytasd a rajzot!", "Mi történt a Marson?", "Még egy kérdésem van."],
)
def test_other_words_do_not_go_on(text: str) -> None:
    assert told(text, [FIRST]) == ""


def test_the_search_is_short_even_without_a_tale(monkeypatch: pytest.MonkeyPatch) -> None:
    """It runs on the event loop, so it looks at each exchange once."""
    looked: list[str] = []
    look = tale._goes_back

    def counted(text: str) -> bool:
        looked.append(text)
        return look(text)

    monkeypatch.setattr(tale, "_goes_back", counted)
    assert told("Folytasd a mesét!", [("Folytasd a mesét!", "Nincs mese.")] * 12) == ""
    assert len(looked) == 13


def test_a_go_on_about_something_else_is_no_part_of_the_tale() -> None:
    talk = [FIRST, FACT, ("Folytasd!", "A pók sző is.")]
    assert told("Folytasd a mesét!", talk) == FIRST[1]
    assert told("Folytasd!", talk) == ""


def test_a_new_tale_starts_a_new_chain() -> None:
    new = ("Mesélj még egyet!", "Volt egy medve.")
    assert told("Folytasd!", [FIRST, SECOND, new]) == "Volt egy medve."


def test_a_broken_sentence_is_told_again() -> None:
    cut = ("Mesélj!", "Volt egy róka. Elindult az erdőbe,")
    assert excerpt(told("Folytasd!", [cut])) == "Volt egy róka."
    again = ("Folytasd!", "Elindult az erdőbe, és talált valamit.")
    assert told("Folytasd!", [cut, again]) == f"Volt egy róka. {again[1]}"


def test_a_long_tale_keeps_its_beginning_and_its_end() -> None:
    long = "Volt egy róka. " + "Ment és mendegélt. " * 200 + "Hazaért."
    cut = excerpt(long)
    assert len(cut) <= HEAD + TAIL + 5
    assert cut.startswith("Volt egy róka.") and cut.endswith("Hazaért.") and " […] " in cut
    assert excerpt("Volt egy róka.") == "Volt egy róka."


@pytest.mark.parametrize(
    "text,said,rate",
    [
        ("Lassabban!", SLOWER, -10),
        ("Egy kicsit lassabban, kérlek!", SLOWER, -10),
        ("Beszélj lassabban!", SLOWER, -10),
        ("Sokkal lassabban!", SLOWER, -20),
        ("Mesélj gyorsabban!", FASTER, 10),
        ("Tudnál gyorsabban beszélni?", FASTER, 10),
    ],
)
def test_tempo_requests(text: str, said: tuple[str, ...], rate: int) -> None:
    tempo = Tempo()
    assert tempo.adjust(text) == said and only_tempo(text)
    assert tempo.style(tale=False) == Style(rate)
    assert tempo.style(tale=True) == Style(rate - 12, 1_500)


@pytest.mark.parametrize(
    "text",
    [
        "Melyik állat fut gyorsabban?",
        "A nyúl gyorsabban fut, mint a teknős.",
        "Beszélj arról, hogy ki fut gyorsabban!",
        "Miért megy lassabban az óra?",
        "Ne beszélj lassabban!",
        "Mondd, hogyan fussak gyorsabban?",
    ],
)
def test_other_words_about_speed(text: str) -> None:
    tempo = Tempo()
    assert tempo.adjust(text) == () and not only_tempo(text)
    assert tempo.style(tale=False) == Style()


def test_a_request_with_a_tempo_changes_it_and_is_still_answered() -> None:
    tempo = Tempo()
    assert tempo.adjust("Mesélj egy mesét lassabban!") == SLOWER
    assert not only_tempo("Mesélj egy mesét lassabban!")


def test_tempo_has_limits_and_a_way_back() -> None:
    tempo = Tempo()
    for _ in range(3):
        assert tempo.adjust("Lassabban!") == SLOWER
        assert tempo.adjust("Hosszabb szünetekkel!") == LONGER
    assert tempo.adjust("Lassabban!") == tempo.adjust("Hosszabb szünetekkel!") == LIMIT
    assert tempo.style(tale=True) == Style(-42, 3_000)
    assert tempo.adjust("Normál tempóban!") == NORMAL
    assert tempo.style(tale=True) == Style(-12, 1_500)
    for _ in range(4):
        tempo.adjust("Gyorsabban!")
        tempo.adjust("Rövidebb szünetekkel!")
    assert tempo.style(tale=True) == Style(18, 0)
    assert tempo.adjust("Rövidebb szünetekkel!") == LIMIT != SHORTER


def test_in_a_game_a_bare_word_is_an_answer() -> None:
    tempo = Tempo()
    assert tempo.adjust("Gyorsabban!", playing=True) == ()
    assert tempo.adjust("Beszélj gyorsabban!", playing=True) == FASTER
