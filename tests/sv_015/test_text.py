"""Synthetic Hungarian text. A bar marks an expected cut, a tilde one inside a sentence."""

from xml.etree import ElementTree

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.providers.tts.text import (
    FIRST_FORCE,
    LIST_MAX,
    MAX_CHARS,
    QUOTE_MAX,
    Segment,
    Segmenter,
    Style,
    Voice,
    clean,
    pronounce,
    ssml,
)

VOICE = Voice("hu-HU-TesztNeural")


def split(*pieces: str) -> list[Segment]:
    segmenter = Segmenter()
    found = [segment for piece in pieces for segment in segmenter.feed(piece)]
    return found + segmenter.finish()


def texts(*pieces: str) -> list[str]:
    return [segment.text for segment in split(*pieces)]


@pytest.mark.parametrize(
    "marked",
    [
        "Szia! |Hogy vagy? |Jól… |Akkor jó.",
        # Decimal commas and points, thousands, times, addresses
        "Az ára 3,5 euró. |A másik 1 234 567,89 Ft. |Kész.",
        "Pi kb. 3.14, azaz 3,14 lesz. |Jó?",
        "Este 14:30-kor. |Vagy 8.30-kor. |Lásd robot.example oldal.",
        "A legkisebb prímek a 2, 3 és 5 számok. |Jó.",
        # Dates and ordinals
        "Ma 2026. december 22. van. |Jó.",
        "Ma 2026. 12. 22. van. |Jó.",
        "2026. Január 5. a nap. |Jó.",
        "Nyitva 2026. Január 5. óta. |Jó.",
        "Az 1. Magyar Kupa. |A 2. és 3. Nagy Kupa.",
        "Kr. e. 500. Körül. |Jó.",
        "XIV. Lajos király. |A XX. Század.",
        "1. Első pont. |2. Második pont.",
        "A válasz 42. |Örülök. |Karácsony december 24. |Holnap lesz.",
        # Abbreviations and initials
        "Itt dr. Kovács és pl. Nagy J. Péter. |Jó.",
        "Máj. 5. jó. |Finom a máj. |Ettél?",
        "A Fő u. 5. szám. |Jó.",
        "Alma, körte stb. |Utána jövök. |Alma stb. is jó.",
        "Ez ő. |Ő. |Igen.",
        "Igaz-e. |Majd kiderül.",
        "Jó. |5 perc múlva jövök.",
        "Kb. 5 perc. |Max. 5 perc. |Jó.",
        # Quotes and brackets stay whole, also in the mixtures that models write
        "„Jaj! De jó!” kiáltotta. |Vége.",
        "„Jaj! De jó!“ kiáltotta. |Vége.",
        '"Jaj! De jó!" kiáltotta. |Vége.',
        "“Jaj! De jó!” kiáltotta. |Vége.",
        "»Jaj! De jó!« kiáltotta. |Vége.",
        "Itt (na! Ez jó.) van. |Vége.",
        "„Gyere ide!” |Aztán elindult.",
        "Szia :). |Hogy vagy?",
        # A lone dash belongs to the word after it
        "„Gyere ide!” – mondta a róka. |Vége.",
        "– Gyere ide! – mondta a róka. |– Jó.",
        "- Gyere ide. - mondta a róka. |Vége.",
        "Jó! |– Szia! |Vége. |-5 fok lesz!",
        "Kell:\n|- alma\n|- két körte\n|- mák",
        # Marks that open nothing, company forms, larger Roman numerals
        "Jaj :( Nagyon sajnálom. |Holnap jobb.",
        'Ez 15" széles. |Jó. |Szép.',
        "A Teszt Nyrt. Budapesti. |A Próba Kft. Győri. |Jó.",
        "XL. Fejezet. |A XCIX. Rész.",
        # Pauses: 14 characters in the first segment, 50 later
        "Indulhat a nap,~aztán alszunk.",
        "Indul a nap, aztán alszunk.",
        "Szia! |Indulhat a nap, aztán alszunk.",
        "Szia! |Kint süt a nap, és a madarak vidáman énekelnek a magas fákon,~majd este lesz.",
        # Line breaks
        "Íme:\n|Alma\n|Körte\n|- Dió 15.\n|- Mák",
        "Ez egy tört\nsor. |Jó.",
        "Összeg 3500\n000 forint.",
    ],
)
def test_segments(marked: str) -> None:
    plain = marked.replace("|", "").replace("~", " ")
    found = split(plain)
    pieces = [part for sentence in marked.split("|") for part in sentence.split("~")]
    assert [s.text for s in found] == [clean(piece)[0] for piece in pieces]
    pauses = [part for s in marked.split("|") for part in (*[False] * s.count("~"), True)]
    assert [s.sentence_end for s in found[:-1]] == pauses[:-1]
    assert [s.index for s in found] == list(range(len(found)))
    for size in range(1, 8):
        again = split(*(plain[i : i + size] for i in range(0, len(plain), size)))
        assert again == found


WORDS = st.sampled_from(
    "a az és alma körte Béla dr. kb. 3 3,5 19. 2026. december XIV. J. ő. szia! mi? hm… na, „így” "
    '"úgy" (de jó!) igen: ősz nagyonhosszúösszetettszó 1 000 :) 🙂 - 50%'.split()
)


@given(st.lists(WORDS, max_size=120), st.integers(1, 9))
def test_any_split_is_lossless(words: list[str], size: int) -> None:
    text = " ".join(words)
    found = split(*(text[i : i + size] for i in range(0, len(text), size)))
    assert found == split(text)
    assert all(len(s.text) <= MAX_CHARS and len(s.text.encode()) <= 2048 for s in found)

    def spoken(value: str) -> str:
        return "".join(char for char in value if char.isalnum())

    assert "".join(spoken(s.text) for s in found) == spoken(text)
    # No number is divided, and none is parted from the word that it counts.
    for one, two in zip(found, found[1:], strict=False):
        assert not (one.text[-1].isdigit() and two.text[0].isdigit())


def test_segment_waits_for_the_next_word_only() -> None:
    segmenter = Segmenter()
    assert not segmenter.feed("Szia!") and not segmenter.feed(" ")
    assert [s.text for s in segmenter.feed("H")] == ["Szia!"]
    assert [s.text for s in segmenter.finish()] == ["H"]
    assert not segmenter.finish()
    with pytest.raises(RuntimeError):
        segmenter.feed("x")


def test_first_segment_starts_early_at_a_safe_word() -> None:
    prefix = "🙂 A kíváncsi kismackó lassan elindult hazafelé"
    segmenter = Segmenter()
    assert not segmenter.feed(prefix + " ")
    (first,) = segmenter.feed("v")
    assert first == Segment(0, prefix[2:], False, "🙂")
    # Only once. The rest waits for its own punctuation.
    rest = "acsorázni és közben sokat gondolkodott azon hogy mi legyen holnap"
    assert not segmenter.feed(rest)
    assert [s.text for s in segmenter.finish()] == ["v" + rest]


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("Ma reggel elindulunk a nagy erdőbe", "és hogy a kis mókus"),
        ("Holnap reggel indulunk pontosan", "3 500 000 forint árán"),
        ("Holnap reggel indulunk vissza ide", "december 19-én délután"),
        ("Holnap reggel végre meglátogatjuk", "Kovács Jánost délután"),
        ("Holnap reggel elmegyünk végre oda", "dr. Kovácshoz délután"),
        ("A kis mókus aznap így szólt", '"Induljunk! Menjünk tovább gyorsan'),
    ],
)
def test_forced_cut_backs_up_to_a_safe_word(head: str, tail: str) -> None:
    text = f"{head} {tail}"
    assert len(text) >= FIRST_FORCE
    assert texts(text)[0] == head


def test_unclosed_quote_cannot_block_speech() -> None:
    text = "„" + "Megy a mókus. " * 30
    found = texts(text)
    assert QUOTE_MAX - 1 <= len(found[0]) < QUOTE_MAX + 15
    assert set(found[2:]) == {"Megy a mókus."}


def test_unpunctuated_text_is_bounded_at_a_word() -> None:
    found = texts("Szia! A" + " mókus" * 200)
    assert [len(s) for s in found] == [5, 493, 497, 209]
    assert all(s.endswith("mókus") for s in found[1:])
    assert texts("x" * 1100) == ["x" * 500, "x" * 500, "x" * 100]


@pytest.mark.parametrize("lead", ["Számok: ", "Ez: ", "Itt van: ", ""])
@pytest.mark.parametrize("mark", [", ", " ", " és "])
def test_long_number_lists_are_cut_between_numbers(lead: str, mark: str) -> None:
    text = lead + mark.join(map(str, range(95, 400))) + "."
    found = split(text)
    assert " ".join(s.text for s in found).split() == text.split()
    assert len(found) > 1 and all(len(s.text) <= MAX_CHARS for s in found)
    if mark == ", ":  # 305 numbers take minutes to say. The provider cap is two.
        assert all(len(s.text) < LIST_MAX + 10 for s in found)


def test_forced_cut_keeps_grouped_numbers_whole() -> None:
    number = "1 234 567 "
    assert texts(number * 48 + "és " + number * 9)[0].endswith("567 és")
    assert texts("1 234; " + number * 50)[0] == "1 234;"


def test_first_segment_limits_are_parameters() -> None:
    def first(text: str, **limits: int) -> str:
        return Segmenter(**limits).feed(text)[0].text

    text = "Jó, most elindulunk a hosszú úton hazafelé, mert már este van. A"
    assert first(text) == "Jó, most elindulunk a hosszú úton hazafelé,"
    assert first(text, first_min=2) == "Jó,"
    assert first(text, first_force=30) == "Jó, most elindulunk a hosszú"
    assert first(text, first_min=60, first_force=500) == text[:-2]


@pytest.mark.parametrize(("low", "force"), [(0, 48), (-1, 48), (48, 48), (14, 501)])
def test_first_segment_limits_are_checked(low: int, force: int) -> None:
    with pytest.raises(ValueError, match="^invalid first segment limits$"):
        Segmenter(first_min=low, first_force=force)


def test_emoji_is_a_cue_and_never_spoken() -> None:
    found = split("🎉 Hurrá! 👨‍👩‍👧 Itt a 🇭🇺 csapat! 😀! Vége. 🌧️")
    assert [(s.text, s.emoji) for s in found] == [
        ("Hurrá!", "🎉"),
        ("Itt a csapat!", "👨"),
        ("Vége.", "😀"),
    ]
    assert not split("🎉 … !!! ***")


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("**Fontos**: a *Mikrobi*nak __jó__ `kód`", "Fontos: a Mikrobinak jó kód"),
        ("5 * 3 és 5*3", "5 * 3 és 5*3"),
        ("## Cím", "Cím"),
        ("- alma", "alma"),
        ("-5 fok, 21 °C", "-5 fok, 21 °C"),
        ("egy\u00a0szó\x00itt\ud800\u200d\ufffe", "egy szó itt"),
    ],
)
def test_clean(raw: str, text: str) -> None:
    assert clean(raw) == (text, None)


def test_pronunciation_keeps_suffixes_and_replaces_once() -> None:
    words = (("AI", "éj áj"), ("AI robot", "robot"), ("éj", "XX"), ("Joe", "Dzsó"))
    assert pronounce("AI-val, Joenak: AI robot, KAI", words) == "éj áj-val, Dzsónak: robot, KAI"


NAMESPACE = "{http://www.w3.org/2001/10/synthesis}"


def test_ssml_escapes_text_and_pronunciation() -> None:
    hostile = "</voice><break/> & 'x' \"y\" ]]>"
    voice = Voice(VOICE.name, words=(("szó", "<b>\x01&"),))
    root = ElementTree.fromstring(ssml(Segment(0, f"{hostile} szó", True), voice, Style()))
    (element,) = root
    assert element.attrib == {"name": VOICE.name} and not list(element)
    assert element.text == f"{hostile} <b>&"


def test_ssml_prosody_pause_and_language() -> None:
    said = Segment(0, "Szia.", True)
    start = (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='hu-HU'>"
        "<voice name='{}'>"
    )
    end = "</voice></speak>"
    assert ssml(said, VOICE, Style()) == start.format(VOICE.name) + "Szia." + end
    robot = Voice("de-DE-Teszt:Model-2.1", rate=8, pitch=-3)
    assert ssml(said, robot, Style(rate=-20, pause_ms=1500)) == (
        start.format(robot.name)
        + "<lang xml:lang='hu-HU'><prosody rate='-12%' pitch='-3%'>Szia.</prosody>"
        + "<break time='1500ms'/></lang>"
        + end
    )
    slow = Voice(VOICE.name, rate=-50)
    assert "rate='-50%'" in ssml(said, slow, Style(rate=-50))
    comma = Segment(0, "Szia,", False)
    assert "break" not in ssml(comma, VOICE, Style(pause_ms=1500))


@pytest.mark.parametrize("name", ["", "hu-HU", "hu-HU-a'/>", "hu-HU-é", "a-b-" + "c" * 128, "--."])
def test_voice_name_cannot_leave_its_attribute(name: str) -> None:
    with pytest.raises(ValueError):
        Voice(name)


@pytest.mark.parametrize("rate,pause", [(-51, 0), (51, 0), (0, -1), (0, 3001)])
def test_style_limits(rate: int, pause: int) -> None:
    with pytest.raises(ValueError):
        Style(rate, pause)
