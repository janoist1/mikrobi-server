"""What the notes of a day may cost in a live run."""

import pytest

from addon.speech.trial import Trial
from mikrobi.identity.admission import Admission
from mikrobi.identity.principals import DemoPrincipal
from mikrobi.providers.gateway.stream import ATTEMPT_UNITS, MAX_TOKENS, TALE_TOKENS, TALE_UNITS
from tests.harness.clock import Clock
from tools.talk import live as talk

WHO = Admission(DemoPrincipal())


def purse(*, unmetered: bool = False) -> tuple[talk.Purse, talk.Aside, Trial]:
    clock = Clock()
    trial = Trial(
        clock,
        turns=talk.TURNS,
        length_us=talk.LENGTH_US,
        recognized_us=talk.RECOGNIZED_US,
        synthesized_chars=talk.SYNTHESIZED_CHARS,
    )
    made = talk.Purse(clock, trial, unmetered=unmetered)
    return made, talk.Aside(made), trial


def test_a_turn_does_not_wait_for_notes() -> None:
    turns, notes, _ = purse()
    noting = notes.reserve_usage(WHO, ATTEMPT_UNITS)
    assert noting is not None and notes.reserve_usage(WHO, ATTEMPT_UNITS) is None
    asked = turns.reserve_usage(WHO, TALE_UNITS)
    assert asked is not None
    assert turns.reserve_usage(WHO, ATTEMPT_UNITS) is None, "two requests of turns at once"
    assert notes.settle_usage(noting, 49) and turns.settle_usage(asked, 49)
    noting = notes.reserve_usage(WHO, ATTEMPT_UNITS)
    assert noting is not None and notes.settle_usage(noting, 49)
    assert notes.reserve_usage(WHO, ATTEMPT_UNITS) is None, "enough for this run"


def test_after_notes_the_turns_that_are_left_can_all_be_tales() -> None:
    """At the least money and the fewest turns with which notes are still made."""
    turns, notes, trial = purse()
    asked = turns.reserve_usage(WHO, TALE_UNITS)
    assert asked is not None and turns.settle_usage(asked, TALE_UNITS - 1)
    while trial.turns_left > talk.KEPT + 1:
        trial.start_turn()
    noting = notes.reserve_usage(WHO, ATTEMPT_UNITS)
    assert noting is not None and notes.settle_usage(noting, ATTEMPT_UNITS - 1)
    assert notes.reserve_usage(WHO, ATTEMPT_UNITS) is None
    for _ in range(talk.KEPT):
        assert not trial.over
        trial.start_turn()
        asked = turns.reserve_usage(WHO, TALE_UNITS)
        assert asked is not None and turns.settle_usage(asked, TALE_UNITS - 1)


@pytest.mark.parametrize("last,allowed", [(1, True), (2, False)])
def test_notes_need_the_units_of_the_tales_after_them(last: int, allowed: bool) -> None:
    assert talk.MODEL_UNITS == ATTEMPT_UNITS + (talk.KEPT + 1) * TALE_UNITS
    turns, notes, _ = purse()
    for used in (TALE_UNITS - 1, last):
        asked = turns.reserve_usage(WHO, TALE_UNITS)
        assert asked is not None and turns.settle_usage(asked, used)
    assert (notes.reserve_usage(WHO, ATTEMPT_UNITS) is not None) is allowed


@pytest.mark.parametrize("unmetered", [False, True])
def test_notes_take_the_place_of_turns(unmetered: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """So the table of the package text, of ten requests, stays the worst case."""
    lines: list[dict[str, object]] = []
    monkeypatch.setattr(talk, "report", lambda event, **fields: lines.append(fields))
    turns, notes, trial = purse(unmetered=unmetered)
    requests = started = 0
    while (noting := notes.reserve_usage(WHO, ATTEMPT_UNITS)) is not None:
        requests += notes.settle_usage(noting, 100)
    while not trial.over:
        trial.start_turn()
        started += 1
        asked = turns.reserve_usage(WHO, TALE_UNITS)
        assert asked is not None
        requests += turns.settle_usage(asked, 5_000)
    assert requests == talk.TURNS and started == talk.TURNS - talk.DIGESTS
    turns.report("trial_closed")
    assert lines[0]["turns"] == started
    written = requests * max(TALE_TOKENS, MAX_TOKENS)
    model = ((talk.MODEL_UNITS - written) * 5 + written * 25) / 1e6
    heard, spoken = talk.RECOGNIZED_US / 3_600e6, talk.SYNTHESIZED_CHARS * 16 / 1e6
    assert model + heard + spoken < 1


def test_notes_that_were_never_sent_cost_no_turn() -> None:
    _, notes, trial = purse()
    noting = notes.reserve_usage(WHO, ATTEMPT_UNITS)
    assert noting is not None and trial.turns_left == talk.TURNS - 1
    assert notes.settle_usage(noting, 0) and trial.turns_left == talk.TURNS


def test_notes_without_a_report_end_only_the_notes() -> None:
    turns, notes, trial = purse()
    noting = notes.reserve_usage(WHO, ATTEMPT_UNITS)
    assert noting is not None and notes.settle_usage(noting, ATTEMPT_UNITS)
    assert notes.reserve_usage(WHO, ATTEMPT_UNITS) is None, "no further notes"
    assert not turns.stopped and trial.turns_left == talk.TURNS - 1
    asked = 0
    while (asking := turns.reserve_usage(WHO, TALE_UNITS)) is not None:
        turns.settle_usage(asking, TALE_UNITS - 1)
        asked += 1
    assert asked == (talk.MODEL_UNITS - ATTEMPT_UNITS) // TALE_UNITS >= talk.KEPT, (
        "its whole reserve"
    )
    assert turns.stopped and trial.over and turns.reason == "limit"
