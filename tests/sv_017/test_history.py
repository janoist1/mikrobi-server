"""Only sentences that the device really played, in a context that always fits."""

import json

import pytest

from mikrobi.dialogue.prompt import PERSONA_BYTES, Prompt, json_bytes
from mikrobi.dialogue.turn.history import MAX_EXCHANGES, History
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.language.hu.prompt import EARLIER, INTERRUPTED
from mikrobi.providers.gateway import client
from mikrobi.sessions.core.ports import Fence
from tests.sv_017.rig import MS, SCOPE, SECOND, conversation


def test_sentences_count_when_their_last_sample_was_played() -> None:
    history = History()
    spoken = history.open("Q")
    spoken.say(100, "Egy,", False)
    spoken.say(200, "kettő.", True)
    spoken.say(300, "Három,", False)
    spoken.say(400, "négy.", True)
    for played, text in ((0, ""), (100, ""), (199, ""), (200, "Egy, kettő."), (399, "Egy, kettő.")):
        spoken.progress(played)
        assert spoken.text == text and spoken.interrupted
    spoken.progress(100)
    assert spoken.text == "Egy, kettő.", "the position never goes back"
    spoken.progress(400)
    assert spoken.text == "Egy, kettő. Három, négy." and spoken.interrupted
    spoken.close()
    assert not spoken.interrupted


def test_complete_reply_counts_without_a_sentence_end() -> None:
    spoken = History().open("Q")
    spoken.say(100, "Három alma", False)
    spoken.progress(100)
    assert spoken.text == ""
    spoken.close()
    assert spoken.text == "Három alma"


def test_context_keeps_the_latest_exchanges_that_fit() -> None:
    history = History()
    for index in range(MAX_EXCHANGES + 3):
        spoken = history.open(f"Q{index}")
        spoken.say(1, f"A{index}.", True)
        spoken.progress(1)
        spoken.close()
    lines = history.context(10_000).split("\n")
    assert len(lines) == 2 * MAX_EXCHANGES and lines[-2:] == ["Kérdés: Q14", "Válasz: A14."]
    one = len(json.dumps("Kérdés: Q14\nVálasz: A14.", ensure_ascii=False).encode())
    assert history.context(one - 1) == ""
    assert history.context(one) == history.context(2 * one - 1) == "Kérdés: Q14\nVálasz: A14."
    assert history.context(2 * one).startswith("Kérdés: Q13")
    assert history.context(-1) == ""


def test_context_has_no_hole_in_the_middle() -> None:
    history = History()
    for question in ("a", "b" * 500, "c"):
        spoken = history.open(question)
        spoken.say(1, "Jó.", True)
        spoken.progress(1)
        spoken.close()
    assert history.context(200) == "Kérdés: c\nVálasz: Jó."


def test_silent_exchanges_never_push_out_a_spoken_one() -> None:
    history = History()
    spoken = history.open("Q")
    spoken.say(1, "Jó.", True)
    spoken.progress(1)
    spoken.close()
    for _ in range(MAX_EXCHANGES + 1):
        history.open("félbehagyva")
    assert history.context(200) == "Kérdés: Q\nVálasz: Jó."


def test_an_unheard_question_pushes_out_none_of_a_full_history() -> None:
    history = History()
    for index in range(MAX_EXCHANGES):
        spoken = history.open(f"Q{index}")
        spoken.say(1, "Jó.", True)
        spoken.progress(1)
    before = history.context(10_000)
    latest = history.open("félbehagyva")
    assert history.context(10_000) == before and "Q0" in before
    latest.say(1, "Jó.", True)
    latest.progress(1)
    assert "Q0" not in history.context(10_000)
    assert history.context(10_000).count("Kérdés") == MAX_EXCHANGES
    history.open("Q")
    history.open("Q")
    assert len(history._replies) == MAX_EXCHANGES + 1, "the memory is bounded"


def test_after_a_clear_the_next_context_recalls_what_was_said_until_then() -> None:
    said = [("Q0", "Jó.")]
    history = History(lambda: tuple(said))
    history.open("Q1")
    said.clear()
    history.clear()  # While the reply to Q1 plays.
    said.append(("Q1", "Jó."))
    assert history.context(200) == f"{EARLIER}\nKérdés: Q1\nVálasz: Jó."
    history.clear()
    history.open("Q2").say(0, "Jó.", True)  # Without a context() before it.
    said.append(("Q2", "Jó."))
    assert history.context(200).count("Q2") == 1


@pytest.mark.parametrize("char", ["a", '"', "\n", "ű"])
def test_full_context_fits_the_request_of_the_gateway(char: str) -> None:
    history = History()
    for _ in range(MAX_EXCHANGES):
        spoken = history.open(char * 150)
        spoken.say(1, char * 149 + "x", True)
        spoken.progress(1)
    question = char * 299 + "x"
    room = TEXT_BYTES - len(json.dumps(question, ensure_ascii=False).encode())
    context = history.context(room)
    assert context
    owned = "ű" * (PERSONA_BYTES // 2 - 1)
    assert json_bytes(owned) == PERSONA_BYTES
    prompt = Prompt(SCOPE, Fence(object(), 1), question, context, owned)
    client._request("m" * 100, prompt, ())  # Raises when it is too long.


@pytest.mark.asyncio
async def test_cancel_keeps_the_played_sentences_only() -> None:
    async with conversation() as rig:
        rig.brain.steps = ("Első. Második. Harmadik.",)
        await rig.ask("Mesélj!")
        # 5 letters of 50 ms, then a part of the second sentence.
        await rig.run(400 * MS)
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert rig.talk.history.context(1_000) == f"Kérdés: Mesélj!\nVálasz: Első. {INTERRUPTED}"


@pytest.mark.asyncio
async def test_position_in_a_late_acknowledgement_counts() -> None:
    """The server cancels while the robot plays from its buffer."""
    async with conversation() as rig:
        rig.brain.steps = ("Első. Másodika. ", 9 * SECOND)
        await rig.ask("Mi újság?")
        rig.robot.playing = False
        await rig.run(1 * SECOND)
        assert rig.talk.history.context(1_000) == ""
        rig.robot.render(report=False)  # It tells only in `cancelled`.
        rig.session.cancel(rig.fence, rig.wire.frame("cancel", reason="shutdown"))
        await rig.run(0)
        assert "Válasz: Első. Másodika. [" in rig.talk.history.context(1_000)


@pytest.mark.asyncio
async def test_unplayed_answers_and_our_own_phrases_leave_no_trace() -> None:
    async with conversation() as rig:
        rig.brain.steps = (3 * SECOND, "Sosem hallod.")
        await rig.ask("Mesélj!")
        await rig.run(3 * SECOND)
        assert rig.robot.played("filler")[0] > 0
        rig.robot.act("cancel", reason="button")
        await rig.run(0)
        assert rig.talk.history.context(1_000) == ""
        rig.brain.steps = ("Jó.",)
        await rig.ask("Mi az?")
        await rig.run()
        assert rig.talk.history.context(1_000) == "Kérdés: Mi az?\nVálasz: Jó."


@pytest.mark.asyncio
async def test_long_question_leaves_less_room_for_the_history() -> None:
    async with conversation() as rig:
        for text in ("Mi az " + "ű" * 900 + "?", "És az " + "ő" * 1_300 + "?"):
            rig.brain.steps = ("a" * 300 + ".",)
            await rig.ask(text)
            await rig.run(60 * SECOND)
            assert rig.brain.prompts[-1].text == text
        assert rig.brain.prompts[-1].context == ""
        await rig.ask("És ez?")
        await rig.run(60 * SECOND)
        assert rig.brain.prompts[-1].context.count("Kérdés") == 1
