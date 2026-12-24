"""The spoken place: one cell, several that it may be, or nothing. Synthetic sentences."""

import pytest

from mikrobi.play.places import cells

NAMES = [f"{column}{row}" for row in "123" for column in "ABC"]


@pytest.mark.parametrize(
    ("text", "cell"),
    [
        ("B3", "B3"), ("b3.", "B3"), ("B 3", "B3"), ("bé három", "B3"), ("Bekettő!", "B2"),
        ("Pé kettő", "B2"), ("Szé három", "C3"), ("C egyre!", "C1"), ("b hármasra", "B3"),
        ("A C2-re rakom", "C2"), ("Tedd B1-be!", "B1"), ("A 2", "A2"), ("a kettőre", "A2"),
        ("középre", "B2"), ("Akkor most középre teszem!", "B2"), ("fent jobbra", "C1"),
        ("jobb felső", "C1"), ("a bal alsó sarok", "A3"), ("A bal alsó sarokba kérem", "A3"),
        ("bal oldalon középre", "A2"), ("felül középre", "B1"), ("lent középen", "B3"),
        ("a középső alá", "B3"), ("a közepe fölé", "B1"), ("Fent, jobbra!", "C1"),
        ("középső sor, jobb oldal", "C2"), ("tedd le középre", "B2"),
        ("Nem a B2, a B3!", "B3"), ("B2, nem, B3!", "B3"), ("B2! Mégse! C1.", "C1"),
        ("B2, vagyis inkább A1", "A1"), ("Hát, izé, legyen a C2", "C2"),
        ("Robi, a jobb alsó sarokba tedd, légyszi!", "C3"),
    ],
)  # fmt: skip
def test_exactly_one_cell(text: str, cell: str) -> None:
    assert cells(text) == (NAMES.index(cell),)


@pytest.mark.parametrize(
    ("text", "among"),
    [
        ("alulra", "A3 B3 C3"), ("a jobb oldalra", "C1 C2 C3"), ("a sarokba", "A1 C1 A3 C3"),
        ("a jobb sarokba", "C1 C3"), ("a középső sorba", "A2 B2 C2"),
        ("Tedd be egy sarokba!", "A1 C1 A3 C3"), ("fent jobbra, nem, lent", "A3 B3 C3"),
        ("B2 és C3", "B2 C3"), ("B2 vagy B3", "B2 B3"), ("fent jobbra vagy balra", ""),
        ("fent lent", ""), ("nem a sorba", ""), ("fent középen balra", ""), ("a középső sarokba", ""), ("ne a B2-re", ""),
        ("B2, nem", ""), ("B2! Mégse!", ""), ("B2 vagy", ""), ("B2...", ""),
    ],
)  # fmt: skip
def test_no_guess_when_it_is_not_clear(text: str, among: str) -> None:
    assert cells(text) == tuple(NAMES.index(name) for name in among.split())


@pytest.mark.parametrize(
    "text",
    [
        "", "Hány óra van?", "Bálint", "a kettesre", "a 3-as", "Kapcsold le a B2-t!", "Az jobb!",
        "Jobb lenne aludni.", "Mi van középen?", "Hol vagy?", "Nem tudom.", "igen",
        "Hozd ide a széket!", "Nem akarok játszani.", "A szélső legyen?", "a sorba",
        "középre " * 100,
    ],
)  # fmt: skip
def test_other_talk_names_no_place(text: str) -> None:
    assert cells(text) is None
