"""The ported rules. All phrases are synthetic."""

from pathlib import Path

import pytest

from mikrobi.dialogue.turn import intent
from mikrobi.dialogue.turn.intent import Intent, classify
from mikrobi.dialogue.turn.turn import APOLOGIES, CALLED, FAREWELLS, FILLERS
from mikrobi.media.endpoint.hungarian import QUICK_PHRASES
from mikrobi.providers.tts.text import Segmenter


@pytest.mark.parametrize(
    "text",
    [
        "Szia!", "csá", "Viszlát, Robi!", "jo ejt", "Jó éjszakát, Mikrobi!", "Elég.", "elég lesz",
        "Ennyi volt, köszönöm.", "Na jó, ennyi.", "Most már elég!", "Most ne figyelj!",
        "ne figyelj rám légyszi", "Robi, kérlek, menj aludni!", "Kapcsold ki magad!",
        "Figyelj Robi, hagyj békén!", "Mondom, hogy ne zavarj!", "Mondom hogy elég",
        "lépjél ki", "Lépj ki figyelő üzemmódból, oké?".replace("?", "."), "Köszi, szia!",
        "Robika, pihenj le.", "Befejeztük.", "oké oké elég köszi köszi",
        "Jó éjszakát, szia!", "Szia, jó éjszakát!", "Köszönöm, ennyi volt, szia!", "Szia szia!",
        "Jól van, szia!", "Rendben, viszlát.", "Hé Robi, menj aludni!", "Te Robi, aludj!",
        "Figyelj, Mikrobi, menj aludni!", "Robi, figyelj, menj aludni!", "Viszlát, szia Robi!",
        "Állj, elég!", "Csend, aludj!", "Stop, szia!",
    ],
)  # fmt: skip
def test_farewells(text: str) -> None:
    assert classify(text, first=False) is Intent.FAREWELL


@pytest.mark.parametrize(
    "text",
    [
        "Csend!", "Stop!", "Robi, stop!", "stop stop", "Hagyd abba!", "Hagyd abba, légyszi!",
        "Elég volt!", "Jó, elég volt, köszönöm.", "Állj!", "allj", "Állj, csend!",
    ],
)  # fmt: skip
def test_stops(text: str) -> None:
    assert classify(text, first=False) is classify(text, first=True) is Intent.STOP


@pytest.mark.parametrize(
    "text",
    [
        "Kész!", "Elég jó.", "Ne figyelj oda!", "Szia, hogy vagy?", "Szia!?", "Elég?", "Aludj?",
        "Kapcsold ki a lámpát!", "Köszi, Robi!", "Jó.", "nefigyelj", "Mi az, hogy viszlát?",
        "Elég volt a rosszból, mesélj!", "Szia elég sokan vagyunk", "ennyi jó", "Figyelj!",
        "Figyelj Robi mesélj", "", "Na", "Robi mesélj", "Halló!", "A robot mit eszik?",
        "Jól van!", "Figyelj, menj aludni, mondta anya.", "Jó éjszakát, szia, holnap mesélsz?",
        "Hé, aludj!", "Szia, elég jó volt!",
        "Elég volt a meséből!", "Elég volt a mai nap.", "Állj fel!", "Állj meg a sarkon!",
        "Hagyd abba a rajzolást!", "Csend van.", "A csend.", "Stop?", "Mi az a stop?",
        "Stop, mesélj mást!", "Nem elég volt?", "Volt elég.",
    ],
)  # fmt: skip
def test_questions(text: str) -> None:
    assert classify(text, first=False) is Intent.QUESTION


@pytest.mark.parametrize("text", ["Robi!", "Hé, Robi!", "Figyelj, Mikrobi!", "robika?", "te robot"])
def test_calls(text: str) -> None:
    assert classify(text, first=True) is classify(text, first=False) is Intent.CALL


@pytest.mark.parametrize("text", ["Szia!", "Szia Robi!", "Oké, csá!", "Szia szia!"])
def test_hello_opens_a_conversation(text: str) -> None:
    assert classify(text, first=True) is Intent.QUESTION
    assert classify(text, first=False) is Intent.FAREWELL


def test_every_quick_phrase_ends_the_listening() -> None:
    """The endpoint rules give them the shortest wait, so no model may make them long."""
    for phrase in QUICK_PHRASES:
        found = classify(phrase, first=False)
        assert found is classify(phrase, first=True) and found in (Intent.FAREWELL, Intent.STOP)


def test_other_farewells_are_never_a_hello() -> None:
    assert classify("Jó éjt!", first=True) is Intent.FAREWELL


def test_long_input_is_judged_quickly() -> None:
    assert classify("jó köszi " * 400 + "alma", first=False) is Intent.QUESTION


def test_each_of_our_phrases_is_one_segment() -> None:
    """So a phrase is refused as a whole, before its stream opens."""
    for phrase in (*CALLED, *FAREWELLS, *FILLERS, *APOLOGIES):
        cutter = Segmenter()
        assert len([*cutter.feed(phrase), *cutter.finish()]) == 1, phrase


def test_port_carries_its_notice() -> None:
    text = Path(intent.__file__).read_text(encoding="utf-8")
    for part in ("Copyright (c) 2025 xinnan-tech", "Permission is hereby granted", "d1aba69b"):
        assert part in text
    assert 'PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND' in text
