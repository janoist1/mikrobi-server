"""The small state of a game and the reports of the model. All riddles here are made up."""

import pytest

from mikrobi.dialogue.game.state import ASKED_BYTES, Game, about, stops
from mikrobi.dialogue.game.tags import MAX_FIELD, MAX_TAG, Kind, Tag, Tags, parse
from mikrobi.memory.asked.asked import KEEP, Asked

HAT = Tag(Kind.RIDDLE, "Fejen ül, de nem madár. Mi az?", "sapka", None)
BED = Tag(Kind.RIDDLE, "Négy lába van, mégsem jár. Mi az?", "ágy", True)


def riddle(solution: str, right: bool | None = None, kind: Kind = Kind.RIDDLE) -> Tag:
    return Tag(kind, f"Mi az, ami {solution}?", solution, right)


def said(tags: Tags, *pieces: str) -> str:
    words = [word for piece in pieces for word in tags.feed(piece)]
    return "".join(word or "|" for word in words) + tags.finish()


# Reports


def test_a_report_is_taken_out_however_it_is_split() -> None:
    text = "Fejen ül, de nem madár. [[találós|Mi az?|sapka|nyitott]] Na?"
    for size in range(1, len(text) + 1):
        tags = Tags()
        pieces = [text[at : at + size] for at in range(0, len(text), size)]
        assert said(tags, *pieces) == "Fejen ül, de nem madár. |Na?"
        assert tags.latest == Tag(Kind.RIDDLE, "Mi az?", "sapka", None)


def test_other_brackets_are_words() -> None:
    for size in (1, 2, 50):
        tags, text = Tags(), "Egy [kettő] három [ négy [1] öt [kv] hat [ta["
        pieces = [text[at : at + size] for at in range(0, len(text), size)]
        assert said(tags, *pieces) == text and tags.latest is None


@pytest.mark.parametrize(
    "text",
    [
        "Na? [találós|Mi az?|sapka|jó] Kész.",
        "Na? [[találós|Mi az?|sapka|jó] Kész.",
        "Na? [találós|Mi az?|sapka|jó]] Kész.",
        "Na? [ [találós|Mi az?|sapka|jó] ] Kész.",
        "Na? [[Találós kérdés|Mi az?|sapka|Jó.]] Kész.",
        "Na? [Talalos|Mi az?|sapka|jó] Kész.",
    ],
)
def test_a_careless_report_is_still_one(text: str) -> None:
    """The solution must not be heard, nor the next question be lost."""
    for size in (1, 3, len(text)):
        tags = Tags()
        assert said(tags, *(text[at : at + size] for at in range(0, len(text), size))) == (
            "Na? |Kész."
        )
        assert tags.latest == Tag(Kind.RIDDLE, "Mi az?", "sapka", True)


@pytest.mark.parametrize("text", ["Na? [[találós|Mi az?", "Na? [találós|Mi az?|sapka|jó"])
def test_an_open_report_is_never_said(text: str) -> None:
    tags = Tags()
    assert said(tags, text) == "Na? |" and tags.latest is None


def test_a_report_of_any_length_stays_silent() -> None:
    tags = Tags()
    assert said(tags, "[[" + "a" * 10 * MAX_TAG + "]]Jó.") == "|Jó." and tags.latest is None


@pytest.mark.parametrize(
    "text,right",
    [("jó", True), ("rossz", False), ("nyitott", None), ("", None), ("talán", None)],
)
def test_results(text: str, right: bool | None) -> None:
    assert parse(f"Kvíz | Mi  az? | sapka | {text}") == Tag(Kind.QUIZ, "Mi az?", "sapka", right)
    assert parse(f"vége|||{text}") == Tag(Kind.OVER, "", "", right)


@pytest.mark.parametrize(
    "text",
    ["", "kvíz", "kvíz|a|b", "kvíz|a|b|jó|c", "kvíz||b|jó", "kvíz|a||jó", "sakk|a|b|jó",
     "kvíz|a[[|b|jó", f"kvíz|{'a' * (MAX_FIELD + 1)}|b|jó"],
)  # fmt: skip
def test_malformed_reports(text: str) -> None:
    assert parse(text) is None


def test_the_short_end_is_enough() -> None:
    assert parse("vége") == Tag(Kind.OVER, "", "", None)


# Phrases


@pytest.mark.parametrize(
    "text",
    ["Játsszunk kvízt!", "Kérdezz egy találós kérdést!", "Van egy jó rejtvényed?",
     "Adj fel egy fejtörőt!", "Kvízezzünk!"],
)  # fmt: skip
def test_a_request_about_a_game(text: str) -> None:
    assert about(text, "")


def test_a_yes_counts_only_after_an_offer() -> None:
    assert about("Igen!", "Játsszunk egy kvízt?") and about("Jó, jöhet!", "Kérsz egy találóst?")
    assert not about("Igen!", "Szereted a hajókat?")
    assert not about("Hány óra van?", "Játsszunk egy kvízt?")
    assert not about("Találtam egy kavicsot.", "")


@pytest.mark.parametrize(
    "text",
    [
        "Elég!",
        "Elég volt, köszönöm!",
        "Ennyi.",
        "Hagyjuk abba!",
        "Vége.",
        "Mikrobi, elég!",
        "Stop!",
        "Állj!",
    ],
)
def test_the_end_of_a_game(text: str) -> None:
    assert stops(text)


@pytest.mark.parametrize(
    "text",
    [
        "Az elefánt elég nagy.",
        "Elég nagy?",
        "Elég?",
        "A mese vége.",
        "Ennyi alma van.",
        "Csend!",
        "A csend.",
        "Állj meg!",
    ],
)
def test_answers_that_only_look_like_the_end(text: str) -> None:
    assert not stops(text)


@pytest.mark.parametrize("text", ["Jöhet!", "Mehet!", "Aha!", "Hogyne!", "Ja, játsszunk!", "Ok."])
def test_a_plain_yes_to_the_offer_of_a_game(text: str) -> None:
    assert about(text, "Játsszunk egy kvízt?") and not about(text, "Süt a nap.")


# The state


def test_a_question_counts_once_when_it_closes() -> None:
    game = Game(Asked())
    assert not game.running and "jelentés" in game.note()
    game.commit(HAT)
    assert game.running and (game.right, game.total) == (0, 0)
    assert "«sapka»" in game.note() and HAT.question in game.note()
    game.commit(HAT)
    game.commit(Tag(HAT.kind, HAT.question, "Sapka", False))
    assert game.total == 0, "a hint is no end of the question"
    game.commit(BED)
    assert (game.right, game.total) == (1, 1)
    game.commit(riddle("óra", False))
    assert (game.right, game.total) == (1, 2)
    game.commit(Tag(Kind.OVER, "", "", True))
    assert not game.running and game.total == 0


def test_another_game_starts_with_its_own_score() -> None:
    game = Game(Asked())
    game.commit(HAT)
    game.commit(BED)
    game.commit(riddle("Párizs", True, Kind.QUIZ))
    assert game.running and (game.right, game.total) == (0, 0)


def test_two_replies_without_a_report_end_the_game() -> None:
    game = Game(Asked())
    game.commit(HAT)
    game.commit(None)
    game.commit(HAT)
    game.commit(None)
    assert game.running
    game.commit(None)
    assert not game.running


def test_a_reply_that_was_cut_off_is_told_to_the_model() -> None:
    game = Game(Asked())
    game.commit(HAT)
    assert "félbeszakították" not in game.note()
    assert "félbeszakították" in game.note()
    game.commit(BED)
    assert "félbeszakították" not in game.note()


@pytest.mark.parametrize(
    "right,total,words",
    [(0, 0, "Jó volt"), (0, 3, "Jó volt"), (1, 1, "eltaláltad"), (2, 2, "Mind a 2"),
     (2, 5, "5 kérdésből 2")],
)  # fmt: skip
def test_the_result_is_said_kindly(right: int, total: int, words: str) -> None:
    game = Game(Asked())
    game.commit(HAT)
    game.right, game.total = right, total
    (text,) = game.result()
    assert words in text and not game.running


def test_the_note_lists_the_newest_solutions_of_the_game() -> None:
    asked = Asked()
    for index in range(KEEP + 5):
        asked.add(Kind.RIDDLE, f"tárgy{index}")
    asked.add(Kind.QUIZ, "Párizs")
    assert len(asked.latest(Kind.RIDDLE)) == KEEP and "tárgy4" not in asked.latest(Kind.RIDDLE)
    game = Game(asked)
    assert "Párizs" in game.note() and f"tárgy{KEEP + 4}" in game.note()
    game.commit(HAT)
    note = game.note()
    assert "Párizs" not in note and "sapka, tárgy" in note
    listed = note.partition("találós: ")[2]
    assert ASKED_BYTES * 0.9 < len(listed.encode()) <= ASKED_BYTES + 2


def test_the_same_solution_again_becomes_the_newest() -> None:
    asked = Asked()
    for solution in ("sapka", "ágy", "Sapka"):
        asked.add(Kind.RIDDLE, solution)
    assert asked.latest(Kind.RIDDLE) == ("Sapka", "ágy")
