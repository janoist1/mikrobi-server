"""Ranking rules. Selected cases follow test_asr_phrases.py of the same MIT source as phrases.py
(provenance record asr-phrase-rules). All phrases here are synthetic."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mikrobi.identity.principals import Scope
from mikrobi.providers.asr.phrases import MAX_PHRASES, PhraseSet, Source, rank

HOME = Scope("p", "d", "s", 1)


def ranked(*sources: tuple[int, tuple[str, ...]], limit: int = MAX_PHRASES) -> tuple[str, ...]:
    return rank(None, [Source(*source, None) for source in sources], limit=limit).phrases


def test_priority_deduplication_and_limit() -> None:
    sources = (
        (10, ("mikrobi", "hej", "busz")),
        (30, ("  Mikrobi ", "Ke\u0301k   tábla", "r")),
        (20, ("KÉK tábla.", "metró", "HÉV")),
    )
    assert ranked(*sources) == ("Mikrobi", "Kék tábla", "metró", "HÉV", "hej", "busz")
    assert ranked(*sources, limit=3) == ("Mikrobi", "Kék tábla", "metró")
    assert ranked(*sources, limit=0) == ()


def test_equal_priorities_keep_input_order() -> None:
    assert ranked((1, ("metró",)), (0, ("busz",)), (1, ("HÉV",))) == ("metró", "HÉV", "busz")


@pytest.mark.parametrize(
    ("phrase", "kept"),
    [
        ("ab", True),
        ("a" * 50, True),
        ("egy kettő három négy öt hat", True),
        ("", False),
        ("ő", False),
        ("?!", False),
        ("a" * 51, False),
        ("egy kettő három négy öt hat hét", False),
        ("<valami> kell", False),
        ("mondd...", False),
        ("mondd…", False),
        ("nul\0la", False),
        ("fél\ud800", False),
    ],
)
def test_only_speakable_phrases(phrase: str, kept: bool) -> None:
    assert ranked((1, (phrase,))) == ((phrase,) if kept else ())


def test_misheard_forms_are_not_boosted() -> None:
    source = Source(1, ("Gond újra!", "Mondd újra"), None)
    assert rank(None, [source], misheard=(" gond  újra",)).phrases == ("Mondd újra",)


@pytest.mark.parametrize("limit", [-1, MAX_PHRASES + 1, True, 1.0])
def test_limit_is_bounded(limit: int) -> None:
    with pytest.raises(ValueError):
        ranked(limit=limit)


@pytest.mark.parametrize(
    "other", [Scope("p", "d", "other", 1), Scope("p", "x", "s", 1), Scope("p", "d", "s", 2)]
)
def test_sources_of_another_scope_are_refused(other: Scope) -> None:
    shared, own = Source(1, ("metró",), None), Source(2, ("Kék Hold",), HOME)
    assert rank(HOME, [shared, own]) == PhraseSet(HOME, ("Kék Hold", "metró"))
    for scope in (other, None):
        with pytest.raises(ValueError, match="another scope") as caught:
            rank(scope, [shared, own], limit=0)
        assert "Hold" not in str(caught.value)
    assert "Hold" not in repr((own, rank(HOME, [own])))


@given(st.lists(st.tuples(st.integers(0, 3), st.lists(st.text(max_size=60)))), st.integers(0, 20))
def test_ranking_invariants(sources: list[tuple[int, list[str]]], limit: int) -> None:
    phrases = ranked(*((p, tuple(values)) for p, values in sources), limit=limit)
    keys = [phrase.strip(" .,!?").casefold() for phrase in phrases]
    assert len(phrases) <= limit and len(set(keys)) == len(keys) and all(keys)
    assert all(2 <= len(p) <= 50 and p.encode() and p == " ".join(p.split()) for p in phrases)
    again = rank(None, [Source(1, phrases, None)])
    assert again.phrases == phrases
