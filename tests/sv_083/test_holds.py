"""Every row of the table at its border, and what the words mean in each situation."""

import pytest

from mikrobi.dialogue.turn.history import History
from mikrobi.dialogue.turn.moment import moment
from mikrobi.dialogue.turn.plan import Modes
from mikrobi.media.endpoint.decide import Endpointer, Heard, Reason
from mikrobi.media.endpoint.kind import Kind
from mikrobi.media.endpoint.policy import DEFAULT_POLICY, Moment, Policy, Situation
from tests.sv_013.speech import MS, WINDOW
from tests.sv_083.moments import MOMENTS, after, heard

TALK, YES_NO, QUIZ, RIDDLE, TOGETHER = Situation
SENTENCE = {TALK: 960, YES_NO: 960, QUIZ: 1800, RIDDLE: 2500, TOGETHER: 2000}


def hold(text: str, now: Moment, *, unheard_ms: int = 0) -> int:
    """Windows of silence until the end, for text that covers the speech but for its last part."""
    endpointer = Endpointer(moment=now)
    said = 20 * WINDOW
    for at in range(0, said, WINDOW):
        assert endpointer.vad(at, at + WINDOW, True) is None
    if text:
        assert endpointer.heard(Heard(text, said - unheard_ms * MS)) is None
    for count in range(1, 200):
        if end := endpointer.vad(said, said := said + WINDOW, False):
            assert end.reason is Reason.SILENCE
            return count
    raise AssertionError("no end")


def windows(ms: int) -> int:
    """One less is just under the hold, and the endpointer decides in whole windows."""
    return -(-ms * MS // WINDOW)


@pytest.mark.parametrize("situation", Situation)
def test_each_situation_has_its_holds(situation: Situation) -> None:
    now, sentence = MOMENTS[situation], SENTENCE[situation]
    assert now.situation is situation
    game = situation in (QUIZ, RIDDLE)
    for text, ms in {
        "Egy piros autó": sentence,
        "Egy piros autó és": max(1800, sentence),
        "Egy piros autó mert": max(1800, sentence),
        "Robi": max(2000, sentence),
        "": max(1200, sentence),
        "Stop": 450,
        "Csend.": 450,
        "Nem tudom": 600 if game else sentence,
        "Feladom!": 600 if game else sentence,
        "Segíts, kérlek!": 600 if game else sentence,
        "Állj!": 600 if game or situation is TOGETHER else 960,
        "Hangosabban!": 960,
        "Várj": 4500,
        "Gondolkodom...": 4500,
        "Ööö": 4500,
        "Hát, várj, Robi": 4500,
        "Talán egy, hm": 4500,
        "Ez ő": max(1800, sentence),
        "Huszon": max(1800, sentence),
        "Nem tudom, hogy": max(1800, sentence),
        "Nem tudom…": max(1800, sentence),
    }.items():
        assert hold(text, now) == windows(ms), text


@pytest.mark.parametrize("situation", Situation)
def test_a_yes_or_no_waits_only_as_long_as_its_question_needs(situation: Situation) -> None:
    asked = situation is YES_NO
    for text in ("Igen!", "Jó.", "Persze, köszi"):
        assert hold(text, MOMENTS[situation]) == windows(800 if asked else SENTENCE[situation])
    assert hold("Nem.", MOMENTS[situation]) == windows(1200 if asked else SENTENCE[situation])
    assert hold("Nem kérek", MOMENTS[situation]) == windows(SENTENCE[situation])


@pytest.mark.parametrize(
    ("solution", "right", "other"),
    [
        ("sapka", ["Sapka!", "a sapka", "Szerintem egy sapka", "Várj, ööö, a sapka", "Robi, sapka",
          "Nem... várj, a sapka!", "Kalap! Jaj, sapka", "A kutya, várj, ööö, a sapka"],
         ["kalap", "nem sapka", "sapka vagy kalap", "sapkás", "Sapka, várj, kalap"]),
        ("a medve", ["medve", "A medve."], ["a mackó"]),
        ("három", ["3", "Három.", "a három"], ["négy", "23"]),
        ("23", ["huszonhárom", "Szerintem 23!"], ["3", "huszonkettő"]),
        ("hat", ["Hat", "Hát, hat.", "6"], ["hét"]),
        ("százhuszonöt", ["125", "Százhuszonöt"], ["ötszáz"]),
    ],
)  # fmt: skip
def test_the_right_answer_is_quick(solution: str, right: list[str], other: list[str]) -> None:
    now = after(report=f"találós|Mi az?|{solution}|nyitott")
    for text in right:
        assert hold(text, now) == windows(600), text
    for text in other:
        assert hold(text, now) == windows(2500), text


@pytest.mark.parametrize(
    ("solution", "text"),
    [("húsz", "húsz"), ("20", "20"), ("száz", "Száz."), ("100", "100"), ("ezer", "ezer"),
     ("huszonhárom", "húsz"), ("harmincöt", "harminc")],
)  # fmt: skip
def test_a_number_that_may_go_on_is_not_final(solution: str, text: str) -> None:
    assert hold(text, after(report=f"kvíz|Mennyi?|{solution}|nyitott")) == windows(2500)


@pytest.mark.parametrize("situation", [QUIZ, RIDDLE])
def test_a_whole_move_gets_the_hold_of_talk(situation: Situation) -> None:
    now = MOMENTS[situation]
    for move in (
        "B3", "b 3.", "Bé három!", "fent jobbra", "Jobbra fent", "Robi, a bal alsó sarok",
        "középen lent", "a hármas és a hetes", "3 7", "három meg négy",
    ):  # fmt: skip
        assert hold(move, now) == windows(960), move
    for part in (
        "fent",
        "a három",
        "középen",
        "a hármas",
        "de három",
        "B",
        "a hármas és a húsz",
        "25",
        "középre",
    ):
        assert hold(part, now) == windows(SENTENCE[situation]), part
    assert hold("a hármas és a", now) == windows(SENTENCE[situation])


@pytest.mark.parametrize(
    ("reply", "situation"),
    [
        ("Négy lába van, mégsem jár. Mi az?", RIDDLE),
        ("Kint is van, bent is van. Tudod, mi lehet az?", RIDDLE),
        ("Mennyi három meg négy?", RIDDLE),
        ("Mennyi háromszor négy?", RIDDLE),
        ("Kérsz még egyet?", YES_NO),
        ("Jó! „Mesélhetek róla?”", YES_NO),
        ("Mit kérsz?", TALK),
        ("Mesét vagy verset?", TALK),
        ("Hány éves vagy?", TALK),
        ("Igen?", TALK),
        ("Hallgatlak!", TALK),
        ("Kérsz még? Szólj, ha igen.", TALK),
        ("", TALK),
    ],
)
def test_what_the_latest_reply_asks(reply: str, situation: Situation) -> None:
    assert after(reply).situation is situation


def test_a_tale_is_told_together_only_if_it_ends_with_a_question() -> None:
    assert after("A sárkány felszállt.", tale=True).situation is TALK
    assert after("A sárkány felszállt. Hová repült?", tale=True).situation is TOGETHER
    assert after("A sárkány felszállt. Folytassam?", tale=True).situation is YES_NO


def test_a_running_game_wins_over_what_was_said_last() -> None:
    now = after("Kapcsoljam fel?", report="kvíz|Mi a főváros?|Budapest|nyitott")
    assert now.situation is QUIZ
    assert after("Szép volt. Kérsz még?", report="vége|||jó").situation is YES_NO


def test_a_yes_to_an_offer_in_a_game_is_quick_and_a_no_is_not() -> None:
    report = "találós|Fején ül, mi az?|sapka|nyitott"
    offer = after("Majdnem! Adjak tippet?", report=report)
    assert offer.situation is RIDDLE
    assert hold("Igen!", offer) == windows(800)
    assert hold("Nem", offer) == hold("Nem, várj, a kutya", offer) == windows(2500)
    assert hold("Igen", after("Fején ül. Mi az?", report=report)) == windows(2500)
    # Here the yes is an answer, and a wrong one.
    asked = after("A pók rovar?", report="kvíz|A pók rovar?|nem|nyitott")
    assert hold("Igen", asked) == windows(1800)
    assert hold("Nem", asked) == windows(600)


def test_a_long_hold_leaves_a_late_word_its_time() -> None:
    """The text changes all the time and never reaches the end of the voice."""
    for now, ms in ((MOMENTS[TALK], 2500), (MOMENTS[RIDDLE], 3000)):
        endpointer, said = Endpointer(moment=now), 20 * WINDOW
        for at in range(0, said, WINDOW):
            endpointer.vad(at, at + WINDOW, True)
        end, count = None, 0
        while end is None:
            endpointer.heard(Heard(f"alma {count}", 10 * WINDOW))
            at, count = said + count * WINDOW, count + 1
            end = endpointer.vad(at, at + WINDOW, False)
        assert count == windows(ms)


def test_a_quiz_that_asks_for_a_number_is_a_sum() -> None:
    assert after(report="kvíz|Hány lába van a póknak?|nyolc|nyitott").situation is RIDDLE


def test_pretending_ends_by_itself() -> None:
    history = History()

    def talked(question: str) -> Situation:
        spoken = history.open(question)
        spoken.say(1, "Jó.", True)
        spoken.progress(1)
        return moment(Modes(), history).situation

    assert talked("Legyél te a doktor!") is TOGETHER
    assert [talked("Fáj a lábam.") for _ in range(6)] == [TOGETHER] * 5 + [TALK]
    talked("Legyél te a doktor!")
    history.clear()
    assert moment(Modes(), history).situation is TALK


def test_a_question_that_nobody_heard_to_its_end_counts_for_nothing() -> None:
    modes = Modes()
    modes.latest.last = heard("Kapcsoljam fel?")
    modes.latest.last.say(960, "Vagy inkább", False)
    assert moment(modes, History()).situation is TALK
    modes.latest.last = heard("Kapcsoljam fel?")
    assert moment(modes, History()).situation is YES_NO
    modes.latest.clear()
    assert moment(modes, History()).situation is TALK


def test_an_unheard_word_takes_the_short_hold_back() -> None:
    riddle = MOMENTS[RIDDLE]
    assert hold("Sapka", riddle, unheard_ms=32) == windows(600)
    assert hold("Sapka", riddle, unheard_ms=33) == windows(960)
    assert hold("Sapka", riddle, unheard_ms=150) == windows(960)
    assert hold("Sapka", riddle, unheard_ms=151) == windows(2500)
    assert hold("Igen", MOMENTS[YES_NO], unheard_ms=33) == windows(960)


def test_words_after_the_thinking_get_their_own_hold() -> None:
    """The hold starts again, with a second pause, and a late partial decides nothing early."""
    endpointer = Endpointer(moment=MOMENTS[RIDDLE])
    at = 0

    def run(count: int, voiced: bool) -> bool:
        nonlocal at
        for _ in range(count):
            if endpointer.vad(at, at := at + WINDOW, voiced):
                return True
        return False

    assert not run(20, True)
    endpointer.heard(Heard("Várj", at))
    assert not run(windows(4500) - 1, False)
    assert not run(10, True)
    endpointer.heard(Heard("Várj, ööö", at))
    assert not run(windows(4500) - 1, False)
    assert not run(10, True)
    assert not run(windows(600) - 1, False)
    assert endpointer.heard(Heard("Várj, ööö, a", at - 18 * WINDOW)) is None
    assert endpointer.heard(Heard("Várj, ööö, a sapka", at - 18 * WINDOW)) is None
    assert run(1, False)


def test_manual_capture_never_ends_by_itself() -> None:
    endpointer = Endpointer(manual=True, moment=MOMENTS[RIDDLE])
    endpointer.vad(0, WINDOW, True)
    endpointer.heard(Heard("Sapka", WINDOW))
    assert all(
        endpointer.vad(at, at + WINDOW, False) is None for at in range(WINDOW, 300 * WINDOW, WINDOW)
    )


def test_every_hold_fits_its_limits() -> None:
    for situation in Situation:
        for kind in Kind:
            ms = DEFAULT_POLICY.hold_ms(kind, situation)
            assert ms <= DEFAULT_POLICY.stale_ms or kind is Kind.THINKING
            assert ms < MOMENTS[situation].first_word_ms < DEFAULT_POLICY.capture_ms
    for change in ({"thinking_ms": 30_000}, {"thinking_ms": 1000}, {"sure_ms": 0}, {"no_ms": 2501}):
        with pytest.raises(ValueError, match="invalid endpoint policy"):
            Policy(**change)  # type: ignore[arg-type]


def test_no_word_of_the_talk_shows() -> None:
    assert "sapka" not in repr(MOMENTS[RIDDLE])
