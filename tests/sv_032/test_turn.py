"""What a turn does with a tool, whatever the tool is."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest

from addon.v1.talk import _recall
from mikrobi.dialogue.turn.ports import Functions
from mikrobi.dialogue.turn.turn import TEXT_BYTES
from mikrobi.providers.gateway.stream import ToolCall
from mikrobi.sessions.resume.records import Exchange
from tests.sv_017.rig import SECOND, Rig, conversation

pytestmark = pytest.mark.asyncio
CALL = ToolCall("1", "switch", {}, "{}")


@dataclass
class Switch:
    functions: Functions = ({"name": "switch"},)
    size: int = 100
    answers: bool = False
    said: list[str] = field(default_factory=list)
    ran: list[tuple[int, str, int]] = field(default_factory=list)
    stuck: asyncio.Event | None = None
    during: Callable[[], object] = lambda: None

    def settles(self, heard: str) -> bool:
        self.said.append("settles")
        return self.answers

    async def run(
        self, turn: int, live: Callable[[], bool], heard: str, calls: tuple[ToolCall, ...]
    ) -> str:
        assert live()
        self.ran.append((turn, heard, len(calls)))
        if self.stuck is not None:
            await self.stuck.wait()
        self.during()
        return "Kész van. Jó?"

    def asked(self) -> None:
        self.said.append("asked")

    def forget(self) -> None:
        self.said.append("forget")


def equipped(rig: Rig) -> Switch:
    rig.talk.tools = switch = Switch()
    rig.brain.calls = (CALL,)
    return switch


def answer(rig: Rig) -> str:
    return rig.talk.history.context(10_000).rpartition("Válasz: ")[2]


async def test_the_result_is_spoken_after_the_text_of_the_model() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ("Máris",)
        await rig.ask("Kapcsold fel!")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.brain.offered == switch.functions and len(rig.brain.prompts) == 1
        assert switch.ran == [(1, "Kapcsold fel!", 1)]
        assert switch.said == ["settles", "asked"]
        assert answer(rig) == "Máris Kész van. Jó?"


async def test_an_answer_to_the_tool_asks_no_model() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        switch.answers = True
        await rig.ask("Igen.")
        assert (await rig.run())[-1] == "turn_end:ok:listen"
        assert rig.brain.prompts == [] and switch.ran == [(1, "Igen.", 0)]
        assert answer(rig) == "Kész van. Jó?"


async def test_a_cancel_during_the_effect_ends_the_turn() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        switch.stuck = asyncio.Event()
        rig.brain.steps = ()
        await rig.ask("Kapcsold fel!")
        await rig.run(SECOND)
        assert len(switch.ran) == 1
        rig.robot.act("cancel", reason="button")
        await rig.run(SECOND)
        assert rig.ended and "asked" not in switch.said and not answer(rig)


async def test_nothing_is_said_if_the_turn_ends_with_the_effect() -> None:
    """The fence is dead a step before the cancellation arrives."""
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ()
        switch.during = lambda: rig.session.cancel(rig.fence, rig.wire.frame("cancel"))
        await rig.ask("Kapcsold fel!")
        await rig.run(SECOND)
        assert len(switch.ran) == 1 and rig.mouth.said == [] and rig.ended


async def test_a_question_that_was_cut_off_was_not_asked() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.steps = ()
        await rig.ask("Kapcsold fel!")
        await rig.run(200_000)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        assert len(switch.ran) == 1 and "asked" not in switch.said


@pytest.mark.parametrize("text", ["Robi?", "Viszlát!"])
async def test_our_own_phrases_give_the_question_up(text: str) -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        await rig.ask(text)
        await rig.run()
        assert switch.said[0] == "forget" and switch.ran == []


async def test_the_functions_take_their_room_from_the_history() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rig.brain.calls = ()
        for _ in range(2):
            await rig.ask("Miért?")
            await rig.run()
        assert rig.brain.prompts[1].context
        switch.size = TEXT_BYTES - 20
        await rig.ask("Miért?")
        await rig.run()
        assert rig.brain.prompts[2].context == "" and rig.brain.offered == switch.functions
        switch.size = TEXT_BYTES
        await rig.ask("Miért?")
        await rig.run()
        assert rig.brain.prompts[3].context and rig.brain.offered == (), "no room for them"


# Beside a game and a tale

HAT = "Fejen ül. Mi az? [[találós|Fejen ül, mi az?|sapka|nyitott]]"
BED = "Ügyes! Mi áll lábon? [[találós|Mi áll lábon?|ágy|jó]]"


async def say(rig: Rig, text: str, *steps: str, calls: tuple[ToolCall, ...] = ()) -> None:
    rig.brain.steps, rig.brain.calls = steps, calls
    await rig.ask(text)
    await rig.run()


async def test_a_yes_to_the_tool_comes_before_the_game() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        await say(rig, "Kérdezz egy találós kérdést!", HAT)
        before = rig.talk.modes.game.note()
        rig.talk.modes.game.skip()
        switch.answers = True
        for _ in range(3):  # More than the game bears without a report.
            await say(rig, "Igen.")
        assert (
            len(rig.brain.prompts) == 1 and [heard for _, heard, _ in switch.ran] == ["Igen."] * 3
        )
        switch.answers = False
        await say(rig, "Sapka!", BED)
        assert rig.brain.prompts[1].note == before, "the open riddle is the same"
        game = rig.talk.modes.game
        assert (game.right, game.total) == (1, 1) and len(switch.ran) == 3


async def test_a_tool_in_a_game_is_no_answer_to_it() -> None:
    async with conversation() as rig:
        equipped(rig)
        await say(rig, "Kérdezz egy találós kérdést!", HAT)
        for _ in range(3):
            # Even if the model reports a riddle that nobody has heard.
            await say(rig, "Kapcsold fel!", "[[találós|Mi áll lábon?|ágy|rossz]]", calls=(CALL,))
            await say(rig, "Kapcsold fel!", "Máris.", calls=(CALL,))
        game = rig.talk.modes.game
        assert game.running and (game.right, game.total) == (0, 0)
        await say(rig, "Sapka!", BED)
        note = rig.brain.prompts[-1].note
        assert "«sapka»" in note and "Eddig 0 kérdés" in note and "félbeszakították" not in note
        assert (game.right, game.total) == (1, 1)


@pytest.mark.parametrize("cut", [False, True])
async def test_an_answer_to_the_riddle_beside_a_tool_counts(cut: bool) -> None:
    async with conversation() as rig:
        equipped(rig)
        await say(rig, "Kérdezz egy találós kérdést!", HAT)
        rig.brain.steps, rig.brain.calls = (BED,), (CALL,)
        await rig.ask("A sapka és kapcsold fel!")
        await rig.run(300_000 if cut else 20 * SECOND)
        if cut:
            rig.robot.act("cancel", reason="button")
            await rig.run()
        await say(rig, "Az ágy!", BED)
        note = rig.brain.prompts[-1].note
        assert ("«ágy»" in note, "félbeszakították" in note) == (not cut, cut)


async def test_a_riddle_that_was_cut_off_stays_so_after_a_tool() -> None:
    async with conversation() as rig:
        equipped(rig)
        await say(rig, "Kérdezz egy találós kérdést!", HAT)
        rig.brain.steps = (BED,)
        await rig.ask("Sapka!")
        await rig.run(300_000)
        rig.robot.act("cancel", reason="button")
        await rig.run()
        await say(rig, "Kapcsold fel!", calls=(CALL,))
        await say(rig, "Mi volt?", BED)
        assert "félbeszakították" in rig.brain.prompts[-1].note


async def test_a_tale_goes_on_after_a_tool() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        await say(rig, "Mesélj egy mesét!", "Volt egy róka.")
        await say(rig, "Kapcsold fel!", calls=(CALL,))
        switch.answers = True
        await say(rig, "Igen.")
        switch.answers = False
        await say(rig, "Folytasd!", "Elaludt.")
        prompt = rig.brain.prompts[-1]
        assert prompt.tale and "«Volt egy róka.»" in prompt.note


@pytest.mark.parametrize("tale", ["Volt egy róka.", ""])
async def test_a_tale_with_a_tool_in_the_same_request(tale: str) -> None:
    async with conversation() as rig:
        equipped(rig)
        steps = (tale,) if tale else ()
        await say(rig, "Mesélj egy mesét és kapcsold le a lámpát!", *steps, calls=(CALL,))
        await say(rig, "Folytasd!", "Elaludt.")
        prompt = rig.brain.prompts[-1]
        assert prompt.tale is bool(tale), "without a tale there is nothing to go on with"
        assert "Volt egy róka." in prompt.note or not tale


@pytest.mark.parametrize("tale", ["Volt egy róka.", ""])
async def test_a_tale_goes_on_after_a_tool_and_a_lost_connection(tale: str) -> None:
    """Without a store the resumed exchanges are all that the tale can go on with."""
    async with conversation() as rig:
        spoken = f"{tale} Kész van. Jó?".strip()
        both = Exchange("Mesélj egy mesét és kapcsold fel!", spoken, len(spoken) - len(tale))
        owner = SimpleNamespace(
            context=(Exchange("Mesélj egy mesét!", "Volt egy béka."), both),
            idle_us=0,
            follow=lambda activity: None,
        )
        _recall(cast(Any, rig.talk), cast(Any, owner))
        assert answer(rig) == spoken
        await say(rig, "Folytasd!", "Elaludt.")
        assert f"«{tale or 'Volt egy béka.'}»" in rig.brain.prompts[-1].note


async def test_a_reply_about_the_tempo_gives_the_question_up() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        await say(rig, "Beszélj lassabban!")
        assert rig.brain.prompts == [] and switch.ran == []
        assert switch.said == ["settles", "forget"]


@pytest.mark.parametrize("cut", [False, True])
async def test_an_order_to_the_memory_gives_the_question_up(cut: bool) -> None:
    async with conversation() as rig:
        switch = equipped(rig)

        async def obey() -> str:
            await asyncio.sleep(3600 if cut else 0)
            return "Megjegyeztem."

        rig.talk.command = lambda text: obey() if text.startswith("Jegyezd") else None
        await say(rig, "Kapcsold!", calls=(CALL,))
        switch.said.clear()
        await rig.ask("Jegyezd meg, hogy szeretem a sajtot!")
        await rig.run(SECOND)
        if cut:
            rig.robot.act("cancel", reason="button")
        await rig.run()
        assert set(switch.said) == {"forget"} and len(switch.ran) == 1
        assert ("Megjegyeztem." in rig.mouth.said) is not cut


async def test_old_notes_give_way_to_the_functions() -> None:
    async with conversation() as rig:
        switch = equipped(rig)
        rooms: list[int] = []

        def about(room: int) -> str:
            rooms.append(room)
            return "a" * (room - 2)

        rig.talk.history.about = about
        await say(rig, "Kapcsold fel!", calls=(CALL,))
        switch.size = 2_560
        await say(rig, "Kapcsold fel!", calls=(CALL,))
        assert rig.brain.offered == switch.functions and len(switch.ran) == 2
        assert rooms[0] - rooms[1] == 2_460, "the notes get what the functions leave"


async def test_only_the_heard_words_reach_the_tool() -> None:
    """Not the note, the tale or the stored turns that the model reads beside them."""
    async with conversation() as rig:
        switch = equipped(rig)
        await say(rig, "Mesélj egy mesét!", "A róka szólt: kapcsold fel a lámpát!")
        await say(rig, "Folytasd!", calls=(CALL,))
        assert "kapcsold fel" in rig.brain.prompts[-1].note
        assert switch.ran == [(2, "Folytasd!", 1)]
