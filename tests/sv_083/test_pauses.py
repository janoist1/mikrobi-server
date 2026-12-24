"""Simulated pauses in each situation, old against new. docs/HOLDS.md shows the result."""

import pytest

from mikrobi.media.endpoint.policy import Moment, Situation
from tests.sv_013.speech import WINDOW, Case, play
from tests.sv_083.moments import MOMENTS, after
from tools.gates.inventory import ROOT

TALK, YES_NO, QUIZ, RIDDLE, TOGETHER = Situation
STEP_MS = 20
LAG_MS = 300
PHASES = range(0, WINDOW, 64)
OLD = Moment()
SUM = after(report="kvíz|Mennyi?|huszonhárom|nyitott")

SENTENCE = ("Egy piros", "kalap")
ROWS: list[tuple[str, Moment, tuple[str, str]]] = [
    ("talk, a sentence", MOMENTS[TALK], SENTENCE),
    ("yes/no question, a sentence", MOMENTS[YES_NO], SENTENCE),
    ("yes/no question, \"igen\"", MOMENTS[YES_NO], ("Igen", "kérek")),
    ("yes/no question, \"nem\"", MOMENTS[YES_NO], ("Nem", "kérek")),
    ("quiz, a sentence", MOMENTS[QUIZ], SENTENCE),
    ("riddle or sum, a sentence", MOMENTS[RIDDLE], SENTENCE),
    ("pretend or tale together, a sentence", MOMENTS[TOGETHER], SENTENCE),
    ("talk, \"... és\"", MOMENTS[TALK], ("Egy piros és", "kék kalap")),
    ("riddle, \"... és\"", MOMENTS[RIDDLE], ("Egy piros és", "kék kalap")),
    ("anywhere, \"várj\"", MOMENTS[TALK], ("Várj", "egy piros kalap")),
    ("riddle, \"gondolkodom\"", MOMENTS[RIDDLE], ("Gondolkodom", "egy kalap")),
    ("riddle, \"ööö\"", MOMENTS[RIDDLE], ("Ööö", "egy kalap")),
    ("sum, \"húsz\"", SUM, ("Húsz", "három")),
    ("talk, \"nem tudom\"", MOMENTS[TALK], ("Nem tudom", "a nevét")),
    ("riddle, \"nem tudom\"", MOMENTS[RIDDLE], ("Nem tudom", "talán")),
    ("riddle, the right answer", MOMENTS[RIDDLE], ("Sapka", "talán")),
    ("riddle, \"fent jobbra\"", MOMENTS[RIDDLE], ("Fent jobbra", "talán")),
    ("anywhere, \"stop\"", MOMENTS[RIDDLE], ("Stop", "most")),
]  # fmt: skip


def survives(parts: tuple[str, str], now: Moment) -> int:
    """The longest pause between the parts that never ends the turn."""
    pause = STEP_MS
    while not any(
        play(Case("", parts, (pause,)), phase=phase, lag_ms=LAG_MS, moment=now).split
        for phase in PHASES
    ):
        pause += STEP_MS
    return pause - STEP_MS


def waits(words: str, now: Moment) -> int:
    """The longest wait after the last word."""
    case = Case("", (words,))
    return round(max(play(case, phase=p, lag_ms=LAG_MS, moment=now).wait_ms for p in PHASES))


@pytest.mark.parametrize("name,now,parts", ROWS, ids=[row[0] for row in ROWS])
def test_the_page_shows_what_the_simulation_gives(
    name: str, now: Moment, parts: tuple[str, str]
) -> None:
    line = (
        f"| {name} | {survives(parts, OLD)} | {survives(parts, now)} "
        f"| {waits(parts[0], OLD)} | {waits(parts[0], now)} |"
    )
    assert line in (ROOT / "docs/HOLDS.md").read_text(encoding="utf-8").splitlines(), line
