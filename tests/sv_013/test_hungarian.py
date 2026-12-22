"""Text heuristics on original phrases. The rule selection follows the MIT port."""

import pytest

from mikrobi.media.endpoint import hungarian
from mikrobi.media.endpoint.hungarian import Kind, classify

EXAMPLES = {
    Kind.EMPTY: ["", "  ", "...", "?!", "_"],
    Kind.VOCATIVE: [
        "Mikrobi", "Robi,", "szia Robi", "Hé, Mikrobi!", "mikro", "Jó estét, robot.", "Robi…",
    ],
    Kind.QUICK: [
        "mondd újra", "Mondd   ÚJRA!", "Csend.", "Robi, állj!", "állj meg, Mikrobi", "Jó éjt, rob",
        "Hány óra van?",
    ],
    Kind.INCOMPLETE: [
        "rajzolj egy", "Robi, rajzolj egy", "rajzolj egy, Robi", "Rajzolj egy.", "azt kérem, hogy",
        "szeretnék", "Csend,", "egy piros…", "hosszú-", "ööő", "hm", "mmm", "a sárkány meg", "meg",
        "Robi meg", "mikor", "igen vagy", "Robi, ki", "mondd el, miért", "nem tudom, hogy ki", "hát",
    ],
    Kind.COMPLETE: [
        "Rajzolj egy sárkányt.", "nézd meg", "Robi, keresd meg", "kapcsold ki", "Kapcsold ki, Robi",
        "Ez mi?", "igen", "Nem.", "jó", "Szia!", "köszi", "Mikor jön a villamos?", "Hogy vagy?", "hogy vagy",
        "Keresd meg Bodza Annát.", "m", "h", "te mondd újra most",
    ],
}  # fmt: skip


@pytest.mark.parametrize(("kind", "text"), [(k, t) for k, ts in EXAMPLES.items() for t in ts])
def test_kinds(kind: Kind, text: str) -> None:
    assert classify(text) is kind


def test_names_and_commands_are_supplied_per_scope() -> None:
    assert classify("Szia, Lili!", ["LILI"]) is Kind.VOCATIVE
    assert classify("Lili, mit", ["Lili"]) is Kind.INCOMPLETE
    assert classify("Bo", ["Bo"]) is Kind.VOCATIVE
    assert classify("Robi", ["Lili"]) is Kind.COMPLETE
    assert classify("IGEN!", quick_phrases=["igen."]) is Kind.QUICK
    assert classify("csend", quick_phrases=["igen"]) is Kind.COMPLETE


def test_port_keeps_its_notice() -> None:
    notice = hungarian.__doc__ or ""
    assert "Copyright (c) 2025 xinnan-tech" in notice
    assert "The above copyright notice and this permission notice shall be included" in notice
    assert 'THE SOFTWARE IS PROVIDED "AS IS"' in notice
