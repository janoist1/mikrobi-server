"""A child's sentence against a known answer. Every question here is made up for the test."""

import pytest

from mikrobi.language.hu.play import is_form, number
from mikrobi.play.answer import Answer, Verdict, check

# Three were offered.
OTTER = Answer(
    right=("a vidra",), wrong=("a borz", "a görény"), asked="Melyik állat úszik a patakban?"
)
# The same without any known other answer.
OPEN = Answer(right=("a vidra",), asked="Melyik állat úszik a patakban?")
WHEELS = Answer(right=("nyolc",), asked="Hány kereke van két kocsinak?")
LENGTH = Answer(right=("20 méter",), asked="Milyen hosszú a kerítés?")
TWO_WORDS = Answer(right=("csíkos vödör", "a csíkos vödröt"), wrong=("a sárga vödör",))


@pytest.mark.parametrize(
    "text",
    [
        "a vidra", "Vidra!", "szerintem a vidra az", "Hát, talán a vidra?", "a vidrát", "vidrák",
        "A vidrára gondolok.", "Könnyű, vidra!", "Igen, tudom, a vidra!", "A vidra, nem?",
        "A vidra úszik a patakban.", "a vidra, mert ügyes",
        "Nem a borz, a vidra!", "A borz, nem, a vidra!", "a borz... nem! a vidra",
        "borz, várj, a vidra", "a borz nem inkább a vidra", "A borz! Mégse! A vidra.",
        "Nem tudom, talán a vidra.", "Robi, szerintem az egy vidra.", "vidra vidra vidra",
        "Azt hiszem, hogy a vidra.", "A vidra, nem a borz.", "Jaj, hát a vidra, na!",
        "A vidra. Nem hallod?", "Na, akkor a vidrát választom.",
    ],
)  # fmt: skip
def test_right(text: str) -> None:
    assert check(text, OTTER) is Verdict.RIGHT


@pytest.mark.parametrize(
    "text",
    [
        "a borz", "Szerintem a borz az.", "a görényt", "A vidra, nem, a borz!",
        "nem a vidra, hanem a görény", "A vidra. Várj, inkább a borz!", "A borz, ugye?",
    ],
)  # fmt: skip
def test_wrong_is_only_what_was_known_to_be_wrong(text: str) -> None:
    assert check(text, OTTER) is Verdict.WRONG


@pytest.mark.parametrize(
    "text",
    [
        "nem a vidra", "Szerintem nem a vidra.", "Nem hiszem, hogy a vidra.", "Dehogy a vidra!",
        "a vidra vagy a borz", "Vidra, vagy borz?", "a vidra vagy inkább a borz", "vidra vagy",
        "a vidra, a borz", "a vidra meg a borz", "a vidra nem a borz", "A vidra, nem.",
        "A vidra! Mégse!", "A vidra, várj,", "a vidra…", "a vidrabébi", "az a barna, úszós",
        "Láttam egy vidrát tegnap.", "A nővérem szerint a vidra.", "a vidra helyett a borz",
        "a borz vagy valami", "a vidra, ja nem, a nyest", "a vidra nem ugat",
    ],
)  # fmt: skip
def test_not_clear_is_never_right_and_never_wrong(text: str) -> None:
    assert check(text, OTTER) is Verdict.UNSURE


@pytest.mark.parametrize("text", ["a borz", "a lutra", "úszó ragadozó", "borz? nyest?"])
def test_other_words_for_an_open_question_are_for_the_model(text: str) -> None:
    assert check(text, OPEN) is Verdict.UNSURE


@pytest.mark.parametrize(
    "text",
    [
        "", "...", "Hát, izé...", "igen", "Nem.", "Nem tudom.", "Mi az a vidra?", "Hol laknak?",
        "Kapcsold le a villanyt!", "Szeretnék inni.", "Nem akarok játszani.", "Hol vagy?",
        "Ma az oviban homokoztunk, aztán hazajöttünk ebédelni.", "vidra " * 60,
    ],
)  # fmt: skip
@pytest.mark.parametrize("answer", [OTTER, OPEN, WHEELS])
def test_other_talk_is_no_answer(text: str, answer: Answer) -> None:
    assert check(text, answer) is None


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("nyolc", Verdict.RIGHT), ("8", Verdict.RIGHT), ("Nyolcat!", Verdict.RIGHT),
        ("Szerintem 8.", Verdict.RIGHT), ("nyolc kereke van", Verdict.RIGHT),
        ("hat, nem, nyolc", Verdict.RIGHT), ("nem hat, nyolc", Verdict.RIGHT),
        ("hat", Verdict.WRONG), ("Hát, hat!", Verdict.WRONG), ("Hát, nyolc!", Verdict.RIGHT),
        ("tizennyolc", Verdict.WRONG), ("18", Verdict.WRONG), ("nyolc, nem, hat", Verdict.WRONG),
        ("hat vagy nyolc", Verdict.UNSURE), ("hat, nyolc", Verdict.UNSURE),
        ("nem nyolc", Verdict.UNSURE), ("kétszer négy", Verdict.UNSURE),
        ("nyolc perc", Verdict.UNSURE), ("ott", Verdict.UNSURE),
        ("Állíts be nyolc perces időzítőt!", None), ("egy", Verdict.WRONG),
    ],
)  # fmt: skip
def test_numbers(text: str, verdict: Verdict | None) -> None:
    assert check(text, WHEELS) is verdict


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("húsz méter", Verdict.RIGHT), ("20 méteres", Verdict.UNSURE), ("húsz", Verdict.UNSURE),
        ("harminc méter", Verdict.WRONG), ("2000 centi", Verdict.UNSURE),
        ("2000", Verdict.UNSURE), ("egy méter", Verdict.WRONG),
    ],
)  # fmt: skip
def test_a_number_with_a_unit(text: str, verdict: Verdict) -> None:
    """Another unit makes another number of the same length."""
    assert check(text, LENGTH) is verdict


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("a csíkos vödör", Verdict.RIGHT), ("Csíkos vödröt!", Verdict.RIGHT),
        ("a sárga vödör", Verdict.WRONG), ("a vödör", Verdict.UNSURE), ("a csíkos", Verdict.UNSURE),
        ("a vödör csíkos", Verdict.UNSURE), ("csíkos, nem, sárga vödör", Verdict.WRONG),
    ],
)  # fmt: skip
def test_all_words_of_an_answer_count(text: str, verdict: Verdict) -> None:
    assert check(text, TWO_WORDS) is verdict


@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("vidrával", "vidra"), ("vidráknak", "vidra"), ("vidrat", "vidra"), ("borzzal", "borz"),
        ("borzot", "borz"), ("bögréket", "bögre"), ("bogre", "bögre"), ("bokrot", "bokor"),
        ("bokrok", "bokor"), ("poharat", "pohár"), ("sátrat", "sátor"), ("halat", "hal"),
        ("hallal", "hal"), ("gerebje", "gereblye"), ("babot", "bab"),
    ],
)  # fmt: skip
def test_forms_of_a_word(word: str, name: str) -> None:
    assert is_form(word, name)


@pytest.mark.parametrize(
    ("word", "name"),
    [
        ("bábot", "bab"), ("halt", "hal"), ("halk", "hal"), ("várok", "vár"), ("hall", "hal"),
        ("vidrabébi", "vidra"), ("vid", "vidra"), ("vidr", "vidra"), ("borzas", "borz"),
        ("bögrém", "bögre"), ("kannibál", "kanna"), ("lót", "ló"), ("", "ló"), ("babot", "báb"),
    ],
)  # fmt: skip
def test_another_word_is_no_form(word: str, name: str) -> None:
    assert not is_form(word, name)


@pytest.mark.parametrize(
    ("word", "value"),
    [
        ("0", 0), ("nulla", 0), ("egyet", 1), ("ketten", 2), ("hármat", 3), ("négyen", 4),
        ("tízet", 10), ("húszat", 20), ("huszonötöt", 25), ("harminc", 30), ("kilencvenkilenc", 99),
        ("száz", 100), ("kétszázhat", 206), ("ezer", 1000), ("kétezertizenkettő", 2012),
        ("ott", None), ("egyen", None), ("hatalmas", None), ("százas", None), ("ezeregyéj", None),
        ("bolha", None), ("1234567890", None), ("²", None),
    ],
)  # fmt: skip
def test_number_words(word: str, value: int | None) -> None:
    assert number(word) == value


def test_an_answer_needs_a_word() -> None:
    for right in ((), ("",), ("vidra", "a")):
        with pytest.raises(ValueError, match="answer"):
            Answer(right=right)


@pytest.mark.parametrize("right", ["tizenkettő", "tíz", "huszonkettő", "száztizenegy"])
@pytest.mark.parametrize("text", ["tizen", "Huszon...", "szerintem huszon", "száztizen"])
def test_the_first_half_of_a_number_is_no_number(text: str, right: str) -> None:
    assert check(text, Answer(right=(right,))) is Verdict.UNSURE


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("Mi az a vidra?", Verdict.UNSURE), ("Mi az a borz?", Verdict.UNSURE),
        ("Robi, mi az a vidra?", Verdict.UNSURE), ("A vidra! Mi az a vidra?", Verdict.UNSURE),
        ("Melyik állat a vidra?", Verdict.UNSURE), ("Vidra?", Verdict.RIGHT),
        ("a vidra az, ugye?", Verdict.RIGHT), ("Mi az? A vidra!", Verdict.RIGHT),
        ("Mi az? Vidra?", Verdict.RIGHT),
    ],
)  # fmt: skip
def test_who_asks_about_the_answer_does_not_give_it(text: str, verdict: Verdict) -> None:
    """Also when the question has the same words."""
    asked = "Úszik a patakban. Mi az? Melyik állat?"
    assert check(text, Answer(right=OTTER.right, wrong=OTTER.wrong, asked=asked)) is verdict
