"""Text heuristics on original phrases. The rule selection follows the MIT port."""

from typing import Literal
from unicodedata import normalize

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.language.hu.endpoint import QUICK_PHRASES
from mikrobi.language.hu.words import ROBOT_NAMES as DEFAULT_NAMES
from mikrobi.language.text import folded, words
from mikrobi.media.endpoint import kind as ported
from mikrobi.media.endpoint.decide import Policy
from mikrobi.media.endpoint.kind import Kind, classify
from tests.sv_013.legacy import LEGACY, LEGACY_QUICK, legacy_classify

EXAMPLES = {
    Kind.EMPTY: ["", " . ", "!"],
    Kind.VOCATIVE: ["Robika!", "Mikrobi,", "helló Robika", "Hali, robot…", "Jó napot, mikrob"],
    Kind.QUICK: ["stop", "  CSEND!", "Viszlát."],
    Kind.INCOMPLETE: [
        "Jegyezd meg.", "Jegyezd meg, hogy a kutyám neve",
        "Robi, jegyezd meg, hogy a kutyám neve Bodri.",
        "rajzolj egy", "Mikrobi, rajzolj egy", "rajzolj egy, Robika", "Rajzolj egy.",
        "azt kérem, hogy", "holnap tudnál", "Csend,", "egy piros…", "hosszú-", "ő öö", "hát hm",
        "ez mmm", "a sárkány meg", "Robika meg", "holnap mikor", "Robika, ki", "Mi, Robika",
        "mondd el, miért", "_,",
        "nem tudom, hogy ki", "nézd Robika meg", "Szerinted ez a sok kis sárkány holnap mikor?",
    ],
    Kind.COMPLETE: [
        "Rajzolj egy sárkányt.", "hallgasd meg", "Mikrobi, rajzold meg", "húzd ki",
        "Húzd ki, Robika", "Ez mi?", "Oké", "Nem.", "elég", "Helló!", "Hol lakik a sárkány?",
        "Keresd meg Bodza Annát.", "terem m", "h", "akkor csend", "Mikrobi, stop", "Csend legyen",
        "_", "csend_",
    ],
}  # fmt: skip


@pytest.mark.parametrize(("kind", "text"), [(k, t) for k, ts in EXAMPLES.items() for t in ts])
def test_kinds(kind: Kind, text: str) -> None:
    assert classify(text) is kind


VOCABULARY = """
    stop csend jó éjt igen mondd újra nézd kapcsold állj meg ki mikor mit miért hogy vagy egy a
    lámpát Bodza Robika mikrob robot helló öö hmm m izé szeretném _ stop_
""".split()


@given(
    st.lists(st.sampled_from(VOCABULARY), max_size=8).map(" ".join),
    st.sampled_from(["", ".", "?", "!", ",", "…"]),
)
def test_no_hold_is_shorter_than_in_the_fork(text: str, ending: str) -> None:
    ours = classify(text + ending)
    legacy = legacy_classify(text + ending, DEFAULT_NAMES, LEGACY_QUICK)
    assert Policy().hold_ms(ours) >= LEGACY.hold_ms(legacy)


@pytest.mark.parametrize("form", ["NFC", "NFD", "NFKC", "NFKD"])
def test_the_form_of_an_accent_changes_no_word(form: Literal["NFC", "NFD", "NFKC", "NFKD"]) -> None:
    said = normalize(form, "Csönd, ŐRIZD a fűtőt: jó éjt!")
    assert words(said) == ("csönd", "őrizd", "a", "fűtőt", "jó", "éjt")
    assert folded(said) == ("csond", "orizd", "a", "futot", "jo", "ejt")
    assert classify(normalize(form, "Jó éjt!")) is Kind.QUICK


def test_default_commands_were_already_quick() -> None:
    assert QUICK_PHRASES <= LEGACY_QUICK
    assert {classify(phrase) for phrase in QUICK_PHRASES} == {Kind.QUICK}


def test_names_and_commands_are_supplied_per_scope() -> None:
    assert classify("Helló, Zsömi!", ["ZSÖMI"]) is Kind.VOCATIVE
    assert classify("Zsömi, melyik", ["Zsömi"]) is Kind.INCOMPLETE
    assert classify("Bo", ["Bo"]) is Kind.VOCATIVE
    assert classify("Mikrobi", ["Zsömi"]) is Kind.COMPLETE
    assert classify("RENDBEN!", quick_phrases=["rendben."]) is Kind.QUICK
    assert classify("csend", quick_phrases=["rendben"]) is Kind.COMPLETE


def test_port_keeps_its_notice() -> None:
    notice = ported.__doc__ or ""
    assert "Copyright (c) 2025 xinnan-tech" in notice
    assert "The above copyright notice and this permission notice shall be included" in notice
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in notice
